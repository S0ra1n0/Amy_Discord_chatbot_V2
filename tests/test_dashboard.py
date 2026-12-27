import asyncio
import io
import json
import logging
import os
import re
import sys
from contextlib import redirect_stdout
from types import SimpleNamespace

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import aiohttp

import dashboard
import music
from _check import check, finish
from _fakes import (Guild, Interaction, Member, VoiceChannel, VoiceClient, load_bot, seed_queue,
                    text_of)

os.environ.pop("DASHBOARD_PORT", None)
amy = load_bot()
OWNER, LISTENER, GUILD = 42, 99, 500
HOSTILE = "<img src=x onerror=alert(1)></script>"
CONTROLS = {"chat": {"value": True}, "music": {"value": True}, "model": {"value": "m"},
            **{name: {"guild": str(GUILD)} for name in ("pause", "resume", "skip", "stop", "previous", "shuffle")},
            **{name: {"guild": str(GUILD), "value": value, "title": "next"} for name, value in (
                ("volume", 50), ("play", "song"), ("filter", "slowed"), ("autoplay", True), ("loop", "queue"),
                ("seek", 1), ("remove", 1), ("skipto", 1))}}


class Page:
    async def __aenter__(self):
        console = io.StringIO()
        with redirect_stdout(console):
            self.runner = await dashboard.start(
                0, amy.dashboard_state, amy.DASHBOARD_READS, amy.DASHBOARD_ACTIONS)
        self.console = console.getvalue()
        self.base, self.key = re.search(r"(http://\S+)/#(\S+)", self.console).groups()
        self.http = aiohttp.ClientSession()
        return self

    async def __aexit__(self, *_):
        await self.http.close()
        await self.runner.cleanup()

    async def ask(self, method, path, body=None, raw=None, **headers):
        sent = {"Authorization": "Bearer " + self.key, "Origin": self.base,
                **{name.replace("_", "-"): value for name, value in headers.items()}}
        sent = {name: value for name, value in sent.items() if value is not None}
        data = raw if raw is not None else None if body is None else json.dumps(body)
        async with self.http.request(method, self.base + path, data=data, headers=sent) as answer:
            text = await answer.text()
            return SimpleNamespace(status=answer.status, text=text, headers=answer.headers,
                                   json=json.loads(text) if text[:1] == "{" else None)

    async def do(self, name, **data):
        return (await self.ask("POST", "/api/" + name, data)).json


def in_call(titles=("next",)):
    room = VoiceChannel(1, "Room")
    member = Member(LISTENER, room)
    room.members.append(member)
    client = VoiceClient(room)
    guild = Guild(OWNER, member, client)
    guild.name = "Server"
    amy.bot._connection._guilds = {GUILD: guild}
    player = seed_queue(amy, GUILD, titles)
    player.mark_started()
    return guild, client, player


async def only_with_the_key():
    async with Page() as page:
        right = await page.ask("GET", "/api/state")
        check("the link's key opens the state", right.status == 200, right.text)
        for label, header in (("no key", None), ("a wrong key", "Bearer " + "x" * len(page.key)),
                              ("the start of the key", "Bearer " + page.key[:-1]),
                              ("an empty key", "Bearer "), ("bytes that aren't text", "Bearer \udcff")):
            answers = [await page.ask("GET", path, Authorization=header)
                       for path in ("/api/state", "/api/models", "/api/none")]
            answers += [await page.ask("POST", "/api/" + name, body, Authorization=header)
                        for name, body in CONTROLS.items()]
            check("%s is refused everywhere" % label, {a.status for a in answers} == {403},
                  [a.status for a in answers])
        check("the key in a query string doesn't count",
              (await page.ask("GET", "/api/state?key=" + page.key, Authorization=None)).status == 403)
        shown = await page.ask("GET", "/", Authorization=None)
        check("the page itself holds no key", shown.status == 200 and page.key not in shown.text)
        first = page.key
    async with Page() as page:
        check("every start makes a new, long key", page.key != first and len(page.key) >= 40)


async def compares_in_constant_time():
    calls, real = [], dashboard.hmac.compare_digest
    dashboard.hmac.compare_digest = lambda a, b: calls.append(1) or real(a, b)
    try:
        async with Page() as page:
            await page.ask("GET", "/api/state", Authorization="Bearer x")
    finally:
        dashboard.hmac.compare_digest = real
    check("the key is compared with hmac.compare_digest", len(calls) == 1, calls)


async def only_this_address():
    async with Page() as page:
        port = page.base.rsplit(":", 1)[1]
        check("it listens on 127.0.0.1 only",
              [address[0] for address in page.runner.addresses] == ["127.0.0.1"], page.runner.addresses)
        for host in ("evil.example", "evil.example:" + port, "localhost:" + port, "127.0.0.1",
                     "127.0.0.1:1", "127.0.0.1:%s.evil.example" % port):
            answers = [await page.ask("GET", "/", Host=host), await page.ask("GET", "/api/state", Host=host),
                       await page.ask("POST", "/api/stop", {}, Host=host, Origin="http://" + host)]
            check("Host %s is refused" % host.replace(port, "<port>"),
                  {a.status for a in answers} == {403}, [a.status for a in answers])


async def changes_only_from_the_page():
    in_call()
    async with Page() as page:
        before = amy.bot_enabled
        for origin in (None, "null", "https://evil.example", "http://127.0.0.1:1", page.base + ".evil.example"):
            answer = await page.ask("POST", "/api/chat", {"value": not before}, Origin=origin)
            check("a change from origin %s is refused" % (origin or "nowhere").replace(page.base, "<page>"),
                  answer.status == 403 and amy.bot_enabled == before, answer.text)
        statuses = {name: (await page.ask("GET", "/api/" + name)).status for name in CONTROLS}
        check("GET changes nothing", set(statuses.values()) == {405}, statuses)
        check("every control is covered here", set(CONTROLS) == set(amy.DASHBOARD_ACTIONS))
        preflight = await page.ask("OPTIONS", "/api/chat", Origin="https://evil.example")
        check("no answer invites another origin",
              not [name for name in preflight.headers if name.lower().startswith("access-control")])


async def refuses_bad_bodies():
    in_call()
    async with Page() as page:
        big = await page.ask("POST", "/api/model", {"value": "m" * dashboard.MAX_BODY})
        check("an oversized body is refused", big.status == 413, big.status)
        for body in (b"", b"[]", b"nonsense", b"\xff"):
            answer = await page.ask("POST", "/api/chat", raw=body)
            check("body %r is refused" % body, answer.status == 400, answer.status)
        for name, data in (("chat", {"value": "false"}), ("music", {"value": 0}), ("model", {"value": None}),
                           ("volume", {"guild": str(GUILD), "value": True}),
                           ("volume", {"guild": str(GUILD), "value": 101}),
                           ("volume", {"guild": str(GUILD), "value": -1}), ("skip", {"guild": "7"}),
                           ("play", {"guild": "7", "value": "song"}), ("play", {"guild": str(GUILD), "value": 1}),
                           ("loop", {"guild": str(GUILD), "value": "forever"}),
                           ("autoplay", {"guild": str(GUILD), "value": "on"}),
                           ("filter", {"guild": str(GUILD)}), ("remove", {"guild": str(GUILD), "value": 1}),
                           ("skipto", {"guild": str(GUILD), "value": "1", "title": "next"}),
                           ("seek", {"guild": str(GUILD), "value": 1.5, "title": "playing"})):
            answer = await page.ask("POST", "/api/" + name, data)
            check("%s refuses %s" % (name, data), answer.status == 400, answer.text)


async def shows_text_as_text():
    guild, _, player = in_call([HOSTILE])
    player.current.title = guild.name = HOSTILE
    async with Page() as page:
        logging.getLogger("amy").warning("Trouble with %s", HOSTILE)
        answer = await page.ask("GET", "/api/state")
        state = answer.json["guilds"][0]
        check("titles and log lines arrive unchanged, as JSON",
              state["current"]["title"] == state["queue"][0]["title"] == HOSTILE
              and HOSTILE in answer.json["problems"][-1]["text"]
              and answer.headers["Content-Type"].startswith("application/json"), answer.text)
        shown = await page.ask("GET", "/")
        policy = shown.headers.get("Content-Security-Policy", "")
        check("the policy allows only the page's own script and style",
              "default-src 'none'" in policy and "unsafe" not in policy and "*" not in policy
              and dashboard.inline_hash("script", shown.text) in policy
              and dashboard.inline_hash("style", shown.text) in policy
              and "http" not in policy and "frame-ancestors 'none'" in policy, policy)
        check("...and is on every answer", "Content-Security-Policy" in answer.headers
              and answer.headers.get("X-Content-Type-Options") == "nosniff")
        makes_html = re.findall(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function"
                                r"|createContextualFragment|parseFromString|srcdoc|setHTML|\son\w+=", shown.text)
        check("the page never turns text into HTML", not makes_html, makes_html)
        outside = re.findall(r"(?:https?:)?//[a-z][\w.]+|@import|url\(", shown.text)
        check("the page asks nothing of another site", not outside, outside)


def speaks_both_languages():
    page = dashboard.PAGE.read_text(encoding="utf-8")
    labels, rest = re.search(r"const WORDS = (\{.*?\n\});\n(.*)", page, re.S).groups()
    words, markup = json.loads(labels), page.split("<script>")[0]
    english, vietnamese = words["en"], words["vi"]
    check("English and Vietnamese have the same labels", list(words) == ["en", "vi"]
          and english.keys() == vietnamese.keys(), english.keys() ^ vietnamese.keys())
    check("...none of them empty", all(text.strip() for table in words.values() for text in table.values()))
    fills = [name for name in english if name in vietnamese and sorted(re.findall(r"\{\w+\}", english[name]))
             != sorted(re.findall(r"\{\w+\}", vietnamese[name]))]
    check("...with the same values to fill in", not fills, fills)
    named = set(re.findall(r'data-(?:t|name|hint)="(\w+)"', markup))
    calls = re.findall(r"\b(?:t|notice)\(([^()]*)", rest) + re.findall(r'trouble = ("\w+")', rest)
    asked = named.union(*(re.findall(r'"(\w+)"', call) for call in calls))
    check("every label the page asks for exists", len(named) > 20 and asked <= english.keys(), asked - english.keys())
    unused = sorted(english.keys() - asked)
    check("no label is left over", not unused, unused)
    for menu, values in (("loop", [mode.value for mode in music.LoopMode]), ("filter", list(music.FILTER_PRESETS))):
        options = re.search(r'<select id="%s">(.*?)</select>' % menu, page).group(1)
        check("the page offers every %s setting" % menu, re.findall(r'value="([^"]*)"', options) == values, options)
    check("the page starts in English", '<html lang="en">' in page and 'language = "en"' in rest)


async def shows_no_secrets():
    in_call()
    chat = "a private chat message"
    amy.db.store_message(GUILD, 77, "user", chat)
    async with Page() as page:
        logging.getLogger("amy").debug("Message received: %s", chat)
        answer = await page.ask("GET", "/api/state")
        check("the state holds no key, token or chat text", not [
            hidden for hidden in (page.key, amy.discord_token, chat) if hidden in answer.text], answer.text)
        for handler in logging.getLogger().handlers:
            handler.flush()
        with open(os.environ["AMY_LOG_FILE"], encoding="utf-8") as file:
            logged = file.read()
        check("the link is on the console and its key never in amy.log",
              page.key in page.console and "Dashboard started" in logged and page.key not in logged)


async def use(command, *args):
    guild = amy.bot.guilds[0]
    interaction = Interaction(SimpleNamespace(id=OWNER), guild)
    await command.callback(interaction, *args)
    return text_of(None, interaction)


async def both_ways(name, slash, args, look, prepare=lambda player, client: None, **data):
    seen = []
    for from_page in (True, False):
        guild, client, player = in_call()
        prepare(player, client)
        if from_page:
            async with Page() as page:
                text = (await page.do(name, guild=str(GUILD), **data))["text"]
        else:
            text = await use(slash, *args)
        seen.append((look(player, client), text))
    (page_state, page_text), (slash_state, slash_text) = seen
    check("%s does what /%s does" % (name, slash.name),
          page_state == slash_state and page_text and page_text in slash_text, seen)


def titles(player):
    return [track.title for track in player.queue]


async def music_controls_match_the_commands():
    def played_before(player, client):
        player.history.append(music.Track(title="before", query="before", duration=60, requested_by="x"))

    def two_more(player, client):
        player.queue.extend(music.Track(title=t, query=t, duration=60, requested_by="x") for t in ("b", "c"))

    def from_youtube(player, client):
        player.current.query = "https://youtu.be/x"

    def choice(value):
        return amy.app_commands.Choice(name=value, value=value)

    restarted, real = [], music.restart_at

    async def restart_at(_vc, player, track, _after, place, **_):
        restarted.append((track.title, round(place)))
        return True

    await both_ways("previous", amy.slash_previous, (), lambda p, c: (c.stopped, titles(p)), played_before)
    await both_ways("shuffle", amy.slash_shuffle, (), lambda p, c: sorted(titles(p)), two_more)
    await both_ways("loop", amy.slash_loop, (choice("queue"),), lambda p, c: p.loop_mode, value="queue")
    await both_ways("remove", amy.slash_remove, (2,), lambda p, c: (c.stopped, titles(p)), two_more,
                    value=2, title="b")
    await both_ways("skipto", amy.slash_skipto, (2,), lambda p, c: (c.stopped, p.skip_requested, titles(p)), two_more,
                    value=2, title="b")
    await both_ways("autoplay", amy.slash_autoplay, (choice("off"),), lambda p, c: amy.autoplay_on(GUILD), value=False)
    check("...and autoplay is really off", not amy.autoplay_on(GUILD))
    amy.db.set_guild_bool(GUILD, amy.config.AUTOPLAY_KEY, True)
    music.restart_at = restart_at
    try:
        await both_ways("seek", amy.slash_seek, ("40",), lambda p, c: restarted.pop(), from_youtube,
                        value=40, title="playing")
        await both_ways("filter", amy.slash_filter, (choice("slowed"),),
                        lambda p, c: (p.filter_name, restarted.pop()), from_youtube, value="slowed")
    finally:
        music.restart_at = real

    _, client, player = in_call(["next", "b"])
    played_before(player, client)
    player.loop_mode, player.filter_name = music.LoopMode.TRACK, "slowed"
    async with Page() as page:
        shown = (await page.ask("GET", "/api/state")).json["guilds"][0]
        check("the page shows loop, filter, autoplay and whether there is a song to go back to",
              [shown[name] for name in ("loop", "filter", "autoplay", "previous")] == ["track", "slowed", True, True], shown)
        for name, value, title in (("remove", 1, "b"), ("skipto", 1, "b"), ("remove", 3, "b"), ("remove", 0, "b"),
                                   ("remove", -1, "b"), ("seek", 5, "the song before")):
            answer = await page.do(name, guild=str(GUILD), value=value, title=title)
            check("%s %d leaves a song alone that isn't %r" % (name, value, title),
                  answer == {"ok": False, "text": amy.SONG_MOVED} and titles(player) == ["next", "b"]
                  and not client.stopped, answer)


async def adds_songs():
    real = (music.resolve_metadata, music.find_ffmpeg, amy.advance_playback, amy.voice.connect_unless_connected,
            music.resolve_playlist)
    started, meanwhile = [], []

    async def found(query, requested_by, requester_id=None):
        while meanwhile:
            meanwhile.pop()()
        if query == "nothing":
            raise ValueError("no result")
        return music.Track(title="Found " + query, query="https://youtu.be/f", duration=60,
                           requested_by=requested_by, requester_id=requester_id)

    async def advance(guild):
        player = amy.music_manager.player_for(guild.id)
        track = player.queue.popleft()
        if "offline" in track.title:
            player.queue.appendleft(track)
            player.waiting_for_network = True
        elif "broken" not in track.title:
            player.current = track
        started.append((track.title, player.text_channel_id))

    async def playlist(url, requested_by, limit=0, requester_id=None):
        return "Mix", [music.Track(title=t, query=t, duration=60, requested_by=requested_by) for t in "ab"], 0

    async def connect(guild, channel):
        guild.voice_client = VoiceClient(channel)
        guild.voice_client.guild, guild.voice_client.stopped = guild, True
        return True

    music.resolve_metadata, music.find_ffmpeg, amy.advance_playback = found, lambda: "ffmpeg", advance
    music.resolve_playlist = playlist
    amy.voice.connect_unless_connected = connect
    try:
        guild, client, player = in_call()
        guild._member = Member(OWNER, name="owner")
        player.text_channel_id = 77
        async with Page() as page:
            async def play(query):
                return await page.do("play", guild=str(GUILD), value=query)

            answer = await play("a private song")
            added = player.queue[-1]
            check("a song from the page is queued in the owner's name", titles(player) == ["next", "Found a private song"]
                  and (added.requested_by, added.requester_id) == ("owner", OWNER), (titles(player), added))
            check("...the page says so", answer == {"ok": True, "text": "Added to queue: Found a private song"}, answer)
            check("...and cards still go to the channel they were in", player.text_channel_id == 77)
            answer = await play("nothing")
            check("a song that isn't found is an error on the page", answer["ok"] is False
                  and "couldn't find anything for `nothing`" in answer["text"] and len(player.queue) == 2, answer)

            answer = await play("https://www.youtube.com/playlist?list=PL1")
            check("a playlist is queued whole", answer == {"ok": True, "text": "Playlist added: Mix"}
                  and titles(player)[-2:] == ["a", "b"], answer)
            meanwhile.append(lambda: player.drop_waiting_songs("cleared"))
            meanwhile.append(lambda: amy.set_music_enabled(False))
            answer = await play("late")
            amy.set_music_enabled(True)
            check("a song refused after its lookup is an error on the page", answer["ok"] is False
                  and amy.MUSIC_OFF in answer["text"], answer)

            guild, client, player = in_call([])
            guild._member, player.current, client.stopped = Member(OWNER, name="owner"), None, True
            answer = await play("broken")
            check("a song that doesn't start is an error on the page",
                  answer == {"ok": False, "text": "That song didn't start."}, answer)
            answer = await play("offline")
            check("...but one kept until the network is back is not", answer["ok"] is True
                  and "waiting for the network" in answer["text"] and titles(player) == ["Found offline"], answer)
            player.queue.clear()
            player.waiting_for_network = False
            player.text_channel_id = None
            meanwhile.append(lambda: setattr(player, "text_channel_id", 88))
            started.clear()
            await play("song")
            check("a /play in Discord during the lookup keeps its channel for the cards",
                  player.text_channel_id == 88 and started == [("Found song", 88)], (player.text_channel_id, started))

            started.clear()
            guild.voice_client = None
            amy.music_manager.cleanup(GUILD)
            answer = await play("song")
            check("with nobody in a call she says to join one", answer["ok"] is False
                  and "not in a voice channel" in answer["text"] and guild.voice_client is None, answer)
            room = VoiceChannel(2, "Owner's room")
            room.permissions_for = lambda _: SimpleNamespace(connect=True, speak=True)
            guild._member = Member(OWNER, room, name="owner")
            answer = await play("song")
            check("she joins the owner's channel and plays", guild.voice_client.channel is room
                  and started == [("Found song", None)] and answer == {"ok": True, "text": ""}, (started, answer))

        for handler in logging.getLogger().handlers:
            handler.flush()
        with open(os.environ["AMY_LOG_FILE"], encoding="utf-8") as file:
            noted = file.readlines()
        check("the log names each page action, never its text", any(line.endswith("Page action: play\n") for line in noted)
              and not [line for line in noted if "a private song" in line], [line for line in noted if "private" in line])
    finally:
        (music.resolve_metadata, music.find_ffmpeg, amy.advance_playback, amy.voice.connect_unless_connected,
         music.resolve_playlist) = real


async def controls_match_the_commands():
    def paused(player, client):
        client.pause()
        player.mark_paused()

    def stopped(player, client):
        return client.stopped, player.current is None, len(player.queue)

    await both_ways("pause", amy.slash_pause, (), lambda p, c: (c.is_paused(), p.paused_at is not None))
    await both_ways("resume", amy.slash_resume, (), lambda p, c: (c.is_paused(), p.paused_at), paused)
    await both_ways("skip", amy.slash_skip, (), lambda p, c: (c.stopped, p.skip_requested))
    await both_ways("stop", amy.slash_stop, (), stopped)
    await both_ways("volume", amy.slash_volume, (35,), lambda p, c: p.volume, value=35)
    del amy.music_manager.players[GUILD]
    async with Page() as page:
        shown = (await page.ask("GET", "/api/state")).json["guilds"][0]["volume"]
        check("the page shows the saved volume while she is in no channel",
              shown == 35 and GUILD not in amy.music_manager.players, shown)

    async with Page() as page:
        await page.do("chat", value=False)
        check("chat off is what /toggle stores", not amy.bot_enabled
              and amy.db.get_bool_setting("bot_enabled", True) is False)
        reply = await use(amy.slash_toggle)
        state = (await page.ask("GET", "/api/state")).json
        check("/toggle turns it on again and the page shows it",
              amy.bot_enabled and state["chat"] is True and "enabled" in reply, reply)

    asked, real = [], amy.model_manager.switch

    async def switch(name, progress=None):
        asked.append(name)
        amy.model_manager.current = name
        return "switched"

    before, amy.model_manager.switch = amy.model_manager.current, switch
    try:
        async with Page() as page:
            answer = await page.do("model", value="other:1b")
            state = (await page.ask("GET", "/api/state")).json
    finally:
        amy.model_manager.current, amy.model_manager.switch = before, real
    check("the model is switched by /model's own function",
          asked == ["other:1b"] and answer == {"ok": True, "text": "switched"} and state["model"] == "other:1b",
          (asked, answer))


async def music_can_be_off():
    guild, client, player = in_call()
    async with Page() as page:
        answer = await page.do("music", value=False)
        check("music off stops the song, clears the queue and is remembered",
              client.stopped and player.current is None and not player.queue
              and amy.db.get_bool_setting("music_enabled", True) is False, answer)
        check("...without leaving the call", not client.disconnected)
        refused = await page.do("pause", guild=str(GUILD))
        check("...and the page's own buttons say so", refused == {"ok": False, "text": amy.MUSIC_OFF}, refused)

        handlers = {name: getattr(amy, name) for name in dir(amy) if name.startswith("music_")
                    and asyncio.iscoroutinefunction(getattr(amy, name))}
        ctx = amy.owner_context(amy.PageInteraction(guild))
        silent = [name for name, handler in handlers.items() if name != "music_shush"
                  and getattr(await handler(ctx, *(["x"] if name in ("music_play", "music_search", "music_seek")
                                                   else [1] if name in ("music_remove", "music_skipto")
                                                   else [music.LoopMode.OFF] if name == "music_loop" else [])),
                              "embed", None) is None]
        said = [name for name, handler in handlers.items() if name != "music_shush"]
        check("every music command answers that it is off (%d)" % len(said), len(said) >= 20 and not silent, silent)
        for command, args in ((amy.slash_play, ("song",)), (amy.slash_queue, ()), (amy.slash_volume, (50,))):
            check("/%s says music is off" % command.name, amy.MUSIC_OFF in await use(command, *args))
        check("a song looked up meanwhile isn't queued",
              await amy.queue_after_lookup(ctx, [music.Track(title="late", query="late", duration=1,
                                                             requested_by="x")],
                                           lambda: asyncio.sleep(0)) == ([], amy.MUSIC_OFF))
        await page.do("music", value=True)
        in_call()
        check("music on again: the commands work", "next" in await use(amy.slash_queue)
              and amy.db.get_bool_setting("music_enabled", False) is True)


def save_queue(guild_id):
    amy.db.save_player_state(guild_id, [music.track_to_dict(music.Track(
        title="saved", query="saved", duration=1, requested_by="x"))], loop_mode="off", volume=1.0,
        voice_channel_id=1, text_channel_id=77, resume_position=0.0)


async def nothing_starts_while_music_is_off():
    guild, client, player = in_call(["loading"])
    player.current, player.queue[0].resume_at = None, 30.0
    client.stop()
    tried, real = [], music.play_track

    async def fails_after_voice_dropped(vc, on, track, *_args, **_kwargs):
        tried.append(track.title)
        if len(tried) == 1:
            client.disconnected = True
            amy.set_music_enabled(False)
            asyncio.get_running_loop().call_soon(setattr, client, "disconnected", False)
        raise RuntimeError("the stream was refused")

    music.play_track = fails_after_voice_dropped
    try:
        await amy.advance_playback(guild)
        for _ in range(10):
            await asyncio.sleep(0)
    finally:
        music.play_track = real
    check("a song whose loading fails as music goes off isn't tried again", tried == ["loading"], tried)
    check("...and leaves no queue behind", not client.disconnected and not player.queue
          and player.current is None, player.queue)
    player.cancel_idle()

    amy.set_music_enabled(True)
    other = Guild(OWNER, None, None, guild_id=501)
    guild.voice_client = None
    amy.music_manager.cleanup(GUILD)
    amy.bot._connection._guilds = {GUILD: guild, 501: other}
    save_queue(GUILD)
    save_queue(501)
    amy.queues_to_restore.update((GUILD, 501))
    restored, restore = [], amy.restore_player

    async def then_music_goes_off(server):
        restored.append(await restore(server))
        amy.set_music_enabled(False)
        return restored[-1]

    amy.restore_player = then_music_goes_off
    try:
        await amy.restore_saved_queues()
    finally:
        amy.restore_player = restore
    check("switching off while saved queues are restored stops the rest", restored == [True, False]
          and not any(p.queue for p in amy.music_manager.players.values()), restored)
    save_queue(502)
    amy.set_music_enabled(False)
    check("music off forgets the saved queues too", amy.db.saved_guild_ids() == [], amy.db.saved_guild_ids())
    amy.set_music_enabled(True)
    in_call()


async def unreadable_requests_leave_no_trace():
    records, handler = [], logging.Handler()
    handler.emit = records.append
    async with Page() as page:
        port = int(page.base.rsplit(":", 1)[1])
        logging.getLogger().addHandler(handler)
        try:
            for label, request in (
                    ("an overlong address", "GET /%s HTTP/1.1\r\nHost: x\r\n\r\n" % ("a" * 20000)),
                    ("a malformed key header",
                     "GET /api/state HTTP/1.1\r\nAuthorization: Bearer %s\x01\r\n\r\n" % page.key)):
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(request.encode())
                answer = await asyncio.wait_for(reader.read(), 10)
                writer.close()
                noted = [r.getMessage() for r in records if r.levelno >= logging.INFO]
                check("%s is refused and nothing is logged" % label,
                      b" 400 " in answer.split(b"\r\n")[0] and not noted, (answer[:60], noted))
        finally:
            logging.getLogger().removeHandler(handler)


async def start_quietly(port):
    try:
        return await dashboard.start(port, amy.dashboard_state, {}, {})
    except (OSError, OverflowError) as e:
        return e


async def never_stops_amy():
    async with Page() as page:
        port, records = int(page.base.rsplit(":", 1)[1]), []
        handler = logging.Handler()
        handler.emit = records.append
        logging.getLogger().addHandler(handler)
        try:
            second = await start_quietly(port)
            check("a busy port gives one warning and no error", second is None
                  and [r.levelname for r in records if r.levelno >= logging.WARNING] == ["WARNING"],
                  [r.getMessage() for r in records])
            check("an impossible port does too", await start_quietly(99999) is None)
            records.clear()
            real, amy.bot._connection._guilds = amy.bot._connection._guilds, None
            answer = await page.ask("GET", "/api/state")
            amy.bot._connection._guilds = real
            check("a bug behind the page is a 500 and one logged error", answer.status == 500
                  and answer.json is not None and answer.json["ok"] is False
                  and [r.levelname for r in records if r.levelno >= logging.WARNING] == ["ERROR"], answer.text)
            check("...and the page still works", (await page.ask("GET", "/api/state")).status == 200)
        finally:
            logging.getLogger().removeHandler(handler)


async def off_by_default():
    started, real = [], dashboard.start

    async def start(port, *_):
        started.append(port)

    dashboard.start = start
    try:
        check("no setting, no port", amy.DASHBOARD_PORT == 0)
        await amy.bot.setup_hook()
        check("...and nothing is started", not started)
        amy.DASHBOARD_PORT = 8765
        await amy.bot.setup_hook()
        check("a port in DASHBOARD_PORT starts it there", started == [8765], started)
    finally:
        dashboard.start, amy.DASHBOARD_PORT = real, 0


async def main():
    print("=== speaks both languages ===")
    speaks_both_languages()
    for part in (off_by_default, only_with_the_key, compares_in_constant_time, only_this_address,
                 changes_only_from_the_page, refuses_bad_bodies, shows_text_as_text, shows_no_secrets,
                 controls_match_the_commands, music_controls_match_the_commands, adds_songs, music_can_be_off, nothing_starts_while_music_is_off,
                 unreadable_requests_leave_no_trace, never_stops_amy):
        print("=== %s ===" % part.__name__.replace("_", " "))
        await part()


asyncio.run(main())
finish("ALL DASHBOARD TESTS PASSED")
