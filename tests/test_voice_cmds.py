import asyncio
import threading
import io
import os
import sys
from types import SimpleNamespace

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
# Resolve the project root from this file, so the suite runs from any checkout
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _check import record
import discord

from _fakes import (HANGS, Guild, Interaction, Member, NoDelay, Perms, VoiceChannel, VoiceClient,
                    VoiceGateway, fake_voice_socket, gateway_bot, load_bot, make_track, real_guild, run_music,
                    run_voice, socket_problems, text_of)

amy = load_bot()

OWNER, USER = 42, 99
results = []


def check(label, got, expect):
    ok = expect.lower() in got.lower()
    results.append(record(label, ok))
    print(("PASS" if ok else "FAIL"), "|", label)
    if not ok:
        print("      expected:", expect)
        print("      got     :", got[:160])


def verify(label, ok, got=""):
    results.append(record(label, ok))
    print(("PASS" if ok else "FAIL"), "|", label)
    if not ok:
        print("      got     :", str(got)[:300])


def scene(author_id, in_channel=None, amy_in=None, me_perms=None):
    amy.voice_cmd_store.clear()
    member = Member(author_id, in_channel)
    guild = Guild(OWNER, member, VoiceClient(amy_in) if amy_in else None, me_perms)
    return Interaction(member, guild)


# 1. Not in any voice channel
check("not in a VC", run_voice(amy, "join", interaction=scene(USER)), "not in a voice channel")

# 2. Bot lacks Connect
target = VoiceChannel(10, "General", perms=Perms(connect=False))
check("no Connect perm", run_voice(amy, "join", interaction=scene(USER, target)),
      "permission to connect")

# 3. Bot lacks Speak
target = VoiceChannel(10, "General", perms=Perms(connect=True, speak=False))
check("no Speak perm", run_voice(amy, "join", interaction=scene(USER, target)),
      "not allowed to speak")

# 4. Already in the target channel
target = VoiceChannel(10, "General")
check("already there", run_voice(amy, "join", interaction=scene(USER, target, target)),
      "already in")

# 5. Elsewhere + occupied + non-admin -> blocked
occupied = VoiceChannel(99, "Busy Room", members=[Member(1), Member(2)])
target = VoiceChannel(10, "General")
check("blocked: occupied, non-admin",
      run_voice(amy, "join", interaction=scene(USER, target, occupied)), "with other people")

# 6. Same, but the requester owns the server -> moves
occupied = VoiceChannel(99, "Busy Room", members=[Member(1), Member(2)])
target = VoiceChannel(10, "General")
check("admin overrides occupied",
      run_voice(amy, "join", interaction=scene(OWNER, target, occupied)), "moved to")

# 7. Elsewhere + empty -> anyone may move her
empty = VoiceChannel(99, "Empty Room", members=[Member(7, is_bot=True)])
target = VoiceChannel(10, "General")
check("move when old channel empty",
      run_voice(amy, "join", interaction=scene(USER, target, empty)), "moved to")

# 7b. /join from nowhere: actually connects to the caller's channel
_joined = []


async def _join_connect(channel):
    _joined.append(channel)


target = VoiceChannel(12, "Fresh")
_orig_connect, _orig_announce = amy.voice.connect_to, amy.announce
amy.voice.connect_to = _join_connect
amy.announce = lambda g, kind, *a, **k: None
amy.music_manager.cleanup(500)
out = run_voice(amy, "join", interaction=scene(USER, target))
amy.voice.connect_to, amy.announce = _orig_connect, _orig_announce
check("/join success says joined", out, "joined")
results.append(record("/join connects to the caller's channel", _joined == [target]))
print(("PASS" if results[-1] else "FAIL"), "| /join connects to the caller's channel")

# 8. /create without Manage Channels
check("/create no Manage Channels",
      run_voice(amy, "create", ["Music"],
                interaction=scene(OWNER, me_perms=Perms(manage_channels=False))),
      "manage channels")

# 8b. /create success: whitespace in the name collapsed, channel made, joined, remembered
class _Made:
    def __init__(self, name):
        self.id, self.name, self.mention = 777, name, "#" + name


_made = {}
_connected = []
_announced = []
sc = scene(OWNER)


async def _create_voice_channel(name, category=None, reason=None):
    _made["name"] = name
    return _Made(name)


async def _connect_to(channel):
    _connected.append(channel)


sc.guild.create_voice_channel = _create_voice_channel
_orig_connect, _orig_announce = amy.voice.connect_to, amy.announce
amy.voice.connect_to = _connect_to
amy.announce = lambda g, kind, *a, **k: _announced.append(kind)
out = run_voice(amy, "create", ["  Chill", "  room "], interaction=sc)
amy.voice.connect_to, amy.announce = _orig_connect, _orig_announce
check("/create success says created", out, "created")
results.append(record("/create joins the new channel", len(_connected) == 1))
print(("PASS" if results[-1] else "FAIL"), "| /create joins the new channel")
results.append(record("/create collapses whitespace in the name",
                      _made.get("name") == amy.voice.sanitize_channel_name("Chill room")))
print(("PASS" if results[-1] else "FAIL"), "| /create collapses whitespace in the name", _made)
results.append(record("/create remembers the channel as Amy-made",
                      amy.voice_manager.is_bot_created(777)))
print(("PASS" if results[-1] else "FAIL"), "| /create remembers the channel")

# 9. /leave when not connected
check("/leave not connected", run_voice(amy, "leave", interaction=scene(OWNER)),
      "not in a voice channel")

# 10. /leave by someone not in the channel and not an admin
ch = VoiceChannel(10, "General")
check("/leave outsider blocked", run_voice(amy, "leave", interaction=scene(USER, None, ch)),
      "need to be in my voice channel")

# 11-12. The cooldown lives in the slash layer now, so exercise it there
amy.voice_cmd_store.clear()
outs = [amy.check_voice_cooldown(USER)[0] for _ in range(amy.VOICE_CMD_MAX + 1)]
results.append(record("cooldown blocks", outs[:-1] == [True] * amy.VOICE_CMD_MAX and outs[-1] is False))
print(("PASS" if results[-1] else "FAIL"), "| cooldown blocks after %d uses" % amy.VOICE_CMD_MAX)

results.append(record("owner is admin", amy.is_admin_member(Guild(OWNER, Member(OWNER)), OWNER) is True))
print(("PASS" if results[-1] else "FAIL"), "| server owner counts as admin (cooldown exempt)")

_orig_announce = amy.announce
amy.announce = lambda *a, **k: None
old, new = VoiceChannel(99, "Old"), VoiceChannel(10, "New")
sc = scene(USER, new, old)
out = run_voice(amy, "join", interaction=sc)
check("/join moves her", out, "moved to")
verify("/join leaves her self-deafened in the new channel",
       sc.guild.voice_client.channel is new and sc.guild.voice_states[-1] == (new, True),
       sc.guild.voice_states)

sc = scene(OWNER, amy_in=old)
sc.guild.create_voice_channel = _create_voice_channel
out = run_voice(amy, "create", ["Deaf room"], interaction=sc)
check("/create moves her", out, "created")
made = sc.guild.voice_client.channel
verify("/create leaves her self-deafened in the new channel",
       made.id == 777 and sc.guild.voice_states[-1] == (made, True), sc.guild.voice_states)


class _StuckClient(VoiceClient):
    async def move_to(self, ch):
        await self.guild.change_voice_state(channel=ch)


class _KickedClient(VoiceClient):
    async def move_to(self, ch):
        await super().move_to(ch)
        self.disconnected = True


for label, client in (("a move that timed out", _StuckClient), ("a kick during the move", _KickedClient)):
    vc = client(old)
    guild = Guild(OWNER, None, vc)
    asyncio.run(amy.voice.move_to(vc, guild, new))
    verify(label + " sends no further voice state", guild.voice_states == [(new, False)],
           guild.voice_states)


class _GatewayLost(Guild):
    async def change_voice_state(self, *, channel, self_mute=False, self_deaf=False):
        if self_deaf:
            raise ConnectionResetError("gateway closing")
        await super().change_voice_state(channel=channel)


vc = VoiceClient(old)
try:
    asyncio.run(amy.voice.move_to(vc, _GatewayLost(OWNER, None, vc), new))
    raised = None
except ConnectionResetError as e:
    raised = e
verify("failing to deafen does not fail the move", raised is None and vc.channel is new, raised)
amy.announce = _orig_announce


class _Crowd(Guild):
    def __init__(self, *members):
        super().__init__(OWNER, None)
        self._everyone = {m.id: m for m in members}

    def get_member(self, uid):
        return self._everyone.get(uid)


class _SlowLeaver(VoiceClient):
    def __init__(self, channel):
        super().__init__(channel)
        self.stopped = True
        self.gate = asyncio.Event()

    async def disconnect(self, force=False):
        self.disconnected = True
        await self.gate.wait()
        self.guild.voice_client = None


class _Meanwhile:
    def __init__(self, happen):
        self.happen = happen

    async def __aenter__(self):
        self.happen()

    async def __aexit__(self, *exc):
        return False


class _LostRace:
    def __init__(self, guild, channel):
        self.guild, self.channel = guild, channel

    async def __aenter__(self):
        self.guild.voice_client = VoiceClient(self.channel)
        self.guild.voice_client.stopped = True

    async def __aexit__(self, *exc):
        return False


_connects = []


async def _strict_connect(channel):
    if _strict_connect.guild.voice_client is not None:
        raise discord.ClientException("Already connected to a voice channel.")
    _connects.append(channel)
    await asyncio.sleep(0)
    _strict_connect.guild.voice_client = VoiceClient(channel)
    _strict_connect.guild.voice_client.stopped = True


async def _resolve(query, requested_by="?", requester_id=None):
    return make_track(amy, query)


async def _no_advance(guild):
    return None


def crowd(*members):
    _connects.clear()
    amy.music_manager.cleanup(500)
    amy.voice_manager._locks.pop(500, None)
    _strict_connect.guild = _Crowd(*members)
    return _strict_connect.guild


def queued():
    return [t.title for t in amy.music_manager.player_for(500).queue]


def play(member, guild):
    return run_music(amy, "play", ["song"], user=member, guild=guild)


def pick(member, guild):
    view = amy.SearchResults([make_track(amy, "song")], member.id, guild, query="q")
    view.picker._values = ["0"]
    it = Interaction(member, guild)
    asyncio.run(view.picker.callback(it))
    pick.sent = it.sent
    return text_of(None, it)


_race_real = (amy.voice.connect_to, amy.announce, amy.advance_playback, amy.music.find_ffmpeg,
              amy.music.resolve_metadata)
amy.voice.connect_to, amy.announce = _strict_connect, lambda *a, **k: None
amy.advance_playback, amy.music.find_ffmpeg = _no_advance, lambda: "ffmpeg"
amy.music.resolve_metadata = _resolve
try:
    here, there = VoiceChannel(10, "Here"), VoiceChannel(11, "There")
    first, second = Member(USER, here), Member(98, here)
    guild = crowd(first, second)
    its = [Interaction(m, guild) for m in (first, second)]

    async def _both():
        return await asyncio.gather(*(
            amy.music_play(amy.MusicContext.build(it, guild), "song %d" % n)
            for n, it in enumerate(its)))

    outs = [text_of(r, it) for r, it in zip(asyncio.run(_both()), its)]
    verify("two /play at once connect once", _connects == [here], _connects)
    verify("...and both songs are queued", sorted(queued()) == ["song 0", "song 1"], outs)
    amy.voice_manager._locks.pop(500, None)

    for name, request in (("/play", play), ("/search pick", pick)):
        guild = crowd(second)
        amy.voice_manager._locks[500] = _LostRace(guild, here)
        out = request(second, guild)
        verify(name + " reuses a connection made while it waited",
               _connects == [] and queued() == ["song"], out)

        guild = crowd(second)
        amy.voice_manager._locks[500] = _LostRace(guild, there)
        out = request(second, guild)
        verify(name + " is refused when she went to another channel meanwhile",
               amy.PLAY_OUTSIDER in out and queued() == [] and _connects == [], out)
        if request is pick:
            verify("...privately, leaving the shared results alone",
                   [(m.kind, m.ephemeral) for m in pick.sent] == [("followup", True)], pick.sent)

        boss = Member(OWNER, here)
        guild = crowd(boss)
        amy.voice_manager._locks[500] = _LostRace(guild, there)
        out = request(boss, guild)
        verify(name + " by an admin still queues there", queued() == ["song"], out)

        guild = crowd(second)
        out = request(second, guild)
        verify(name + " still connects when nobody else did",
               _connects == [here] and queued() == ["song"], out)

        hopper = Member(97, here)
        guild = crowd(hopper)

        async def _connect_as_they_leave(channel):
            await _strict_connect(channel)
            hopper.voice = None

        amy.voice.connect_to = _connect_as_they_leave
        out = request(hopper, guild)
        amy.voice.connect_to = _strict_connect
        verify(name + " still queues for a user who left while she joined them",
               queued() == ["song"], out)

    def play_request(member, guild):
        ctx = amy.MusicContext.build(Interaction(member, guild), guild)
        return ctx, amy.music_play(ctx, "song")

    def pick_request(member, guild):
        view = amy.SearchResults([make_track(amy, "song")], member.id, guild, query="q")
        view.picker._values = ["0"]
        return None, view.picker.callback(Interaction(member, guild))

    async def _request_while_leaving(build, guild):
        vc = guild.voice_client = _SlowLeaver(here)
        vc.guild = guild
        old = amy.music_manager.player_for(500)

        async def _leave():
            async with amy.voice_manager.lock_for(500):
                await amy.voice.leave_voice(guild, amy.voice_manager,
                                            on_cleanup=amy.cleanup_guild_music)

        leaving = asyncio.create_task(_leave())
        await asyncio.sleep(0)
        ctx, coro = build(second, guild)
        asked = asyncio.create_task(coro)
        await asyncio.sleep(0)
        waited = not asked.done() and _connects == []
        vc.gate.set()
        await asyncio.gather(leaving, asked)
        return ctx, waited and amy.music_manager.player_for(500) is not old

    for name, build in (("/play", play_request), ("/search pick", pick_request)):
        guild = crowd(second)
        ctx, raced = asyncio.run(_request_while_leaving(build, guild))
        verify(name + " waits for a leave in progress, then connects", raced and _connects == [here],
               (raced, _connects))
        verify(name + " during a leave queues on the player she will use", queued() == ["song"],
               queued())
        if ctx is not None:
            verify("...and the command's context follows it",
                   ctx.player is amy.music_manager.player_for(500))
finally:
    (amy.voice.connect_to, amy.announce, amy.advance_playback, amy.music.find_ffmpeg,
     amy.music.resolve_metadata) = _race_real
    amy.voice_manager._locks.pop(500, None)

def stays_after(timer, happen):
    here.members = []
    guild = crowd()
    vc = guild.voice_client = VoiceClient(here)
    vc.guild, vc.stopped = guild, True
    amy.voice_manager._locks[500] = _Meanwhile(lambda: happen(vc, amy.music_manager.player_for(500)))
    asyncio.run(timer(guild))
    return not vc.disconnected


def empty_channel_timer(guild):
    gone = Member(USER)
    gone.guild = guild
    state = lambda ch: type("VS", (), {"channel": ch})()
    return amy.on_voice_state_update(gone, state(here), state(None))


_delays = amy.music.IDLE_DISCONNECT_DELAY, amy.voice.EMPTY_DISCONNECT_DELAY
amy.music.IDLE_DISCONNECT_DELAY = amy.voice.EMPTY_DISCONNECT_DELAY = 0
try:
    for label, timer, happen, stays in (
            ("idle timer leaves when nothing changed", amy.idle_disconnect,
             lambda vc, p: None, False),
            ("idle timer stays for a song queued while it waited", amy.idle_disconnect,
             lambda vc, p: p.queue.append(make_track(amy, "song")), True),
            ("idle timer stays for a song started while it waited", amy.idle_disconnect,
             lambda vc, p: setattr(p, "current", make_track(amy, "song")), True),
            ("idle timer stays while she speaks", amy.idle_disconnect,
             lambda vc, p: setattr(vc, "stopped", False), True),
            ("empty-channel timer leaves when nobody came back", empty_channel_timer,
             lambda vc, p: None, False),
            ("empty-channel timer stays for someone who came back while it waited",
             empty_channel_timer, lambda vc, p: here.members.append(Member(USER)), True),
            ("empty-channel timer stays when she was moved while it waited",
             empty_channel_timer, lambda vc, p: setattr(vc, "channel", there), True)):
        verify(label, stays_after(timer, happen) is stays)
finally:
    amy.music.IDLE_DISCONNECT_DELAY, amy.voice.EMPTY_DISCONNECT_DELAY = _delays
    amy.voice_manager._locks.pop(500, None)
    amy.music_manager.cleanup(500)


class _LingeringLeaver(_SlowLeaver):
    async def disconnect(self, force=False):
        await self.gate.wait()
        self.disconnected = True
        self.guild.voice_client = None


class _StuckLeaver(VoiceClient):
    async def disconnect(self, force=False):
        raise discord.ClientException("no")


class _Gate:
    def __init__(self):
        self.reached, self.open = asyncio.Event(), asyncio.Event()

    async def wait(self):
        self.reached.set()
        await self.open.wait()


def connected_crowd(client, *members):
    guild = crowd(*members)
    vc = guild.voice_client = client(here)
    vc.guild, vc.stopped = guild, True
    return guild


async def _tick():
    for _ in range(20):
        await asyncio.sleep(0)


async def _leave_now(guild):
    async with amy.voice_manager.lock_for(500):
        await amy.voice.leave_voice(guild, amy.voice_manager, on_cleanup=amy.cleanup_guild_music)
    guild.voice_client = None


async def _come_back(guild, channel):
    await _leave_now(guild)
    guild.voice_client = VoiceClient(channel)
    guild.voice_client.stopped = True


async def _play_during(guild, query, during, lookup_fails=False):
    lookup = _Gate()

    async def _track(query, requested_by="?", requester_id=None):
        await lookup.wait()
        if lookup_fails:
            raise ValueError("nothing")
        return make_track(amy, "song")

    async def _playlist(query, author, requester_id=None):
        await lookup.wait()
        if lookup_fails:
            raise ValueError("nothing")
        return "Mix", [make_track(amy, "song"), make_track(amy, "song 2")], 0

    amy.music.resolve_metadata, amy.music.resolve_playlist = _track, _playlist
    it = Interaction(second, guild)
    ctx = amy.MusicContext.build(it, guild)
    asked = asyncio.create_task(amy.music_play(ctx, query))
    await lookup.reached.wait()
    finish = await during(guild)
    lookup.open.set()
    await _tick()
    if finish is not None:
        await finish()
    return ctx, text_of(await asked, it)


async def _idle_fires(guild):
    timer = asyncio.create_task(amy.idle_disconnect(guild))
    amy.music_manager.player_for(500).idle_task = timer
    await asyncio.wait({timer})


async def _goodbye_begins(guild):
    goodbye = _Gate()

    async def _say(guild):
        await goodbye.wait()

    amy.say_goodbye = _say
    leaving = asyncio.create_task(amy.voice_leave(Interaction(second, guild), guild))
    await goodbye.reached.wait()

    async def _finish():
        goodbye.open.set()
        await asyncio.gather(leaving, return_exceptions=True)
    return _finish


async def _whole_leave(guild):
    await (await _goodbye_begins(guild))()
    guild.voice_client = None


async def _disconnecting(guild):
    leaving = asyncio.create_task(_leave_now(guild))
    await _tick()

    async def _finish():
        guild.voice_client.gate.set()
        await leaving
    return _finish


async def _failed_lookup_then_idle(guild):
    vc, stayed = guild.voice_client, []

    async def _fires(guild):
        await _idle_fires(guild)
        stayed.append(not vc.disconnected)

    await _play_during(guild, "song", _fires, lookup_fails=True)
    await _tick()
    return stayed, vc.disconnected


async def _pick_during(guild, during):
    finish = await during(guild)
    view = amy.SearchResults([make_track(amy, "song")], second.id, guild, query="q")
    view.picker._values = ["0"]
    it = Interaction(second, guild)
    asked = asyncio.create_task(view.picker.callback(it))
    await _tick()
    answered = it.response.is_done()
    await finish()
    await asked
    return it, view.is_finished(), answered


_lookup_real = (amy.voice.connect_to, amy.announce, amy.advance_playback, amy.music.find_ffmpeg,
                amy.music.resolve_metadata, amy.music.resolve_playlist, amy.say_goodbye,
                amy.music.IDLE_DISCONNECT_DELAY)
amy.voice.connect_to, amy.announce = _strict_connect, lambda *a, **k: None
amy.advance_playback, amy.music.find_ffmpeg = _no_advance, lambda: "ffmpeg"
amy.music.IDLE_DISCONNECT_DELAY = 0
here.members = [second]
try:
    for name, query, songs in (
            ("/play", "song", ["song"]),
            ("/play playlist", "https://www.youtube.com/playlist?list=PL1", ["song", "song 2"])):
        guild = connected_crowd(VoiceClient, second)
        _, out = asyncio.run(_play_during(guild, query, _idle_fires))
        verify(name + ": the idle timer does not leave during the lookup",
               not guild.voice_client.disconnected and queued() == songs, (queued(), out))
        verify("...and it is not left running once the song is queued",
               amy.music_manager.player_for(500).idle_task is None)

        for label, client, during in (
                ("/leave finished during the lookup", VoiceClient, _whole_leave),
                ("the lookup ended during /leave's goodbye", VoiceClient, _goodbye_begins),
                ("the lookup ended while she was disconnecting", _LingeringLeaver, _disconnecting)):
            guild = connected_crowd(client, second)
            _, out = asyncio.run(_play_during(guild, query, during))
            verify(name + ": " + label + ", and the reply says so",
                   amy.LEFT_BEFORE_QUEUEING in out and "Loading **" not in out, out)
            verify("...without queueing or rejoining", queued() == [] and _connects == [],
                   (queued(), _connects))

        guild = connected_crowd(VoiceClient, second)
        ctx, out = asyncio.run(_play_during(guild, query, lambda g: _come_back(g, here)))
        now = amy.music_manager.player_for(500)
        verify(name + ": she left and came back, so it plays there",
               queued() == songs and ctx.player is now and ctx.vc is guild.voice_client
               and now.text_channel_id == 77, (queued(), out))

        guild = connected_crowd(VoiceClient, second)
        _, out = asyncio.run(_play_during(guild, query, lambda g: _come_back(g, there)))
        verify(name + ": she came back to another channel, so it is refused",
               queued() == [] and amy.PLAY_OUTSIDER in out, (queued(), out))

        async def _queue_fills(guild):
            amy.music_manager.player_for(500).queue.extend(
                [make_track(amy, "x")] * amy.music.MAX_QUEUE_SIZE)

        guild = connected_crowd(VoiceClient, second)
        _, out = asyncio.run(_play_during(guild, query, _queue_fills))
        verify(name + ": the queue filled up during the lookup, and the reply says so",
               len(queued()) == amy.music.MAX_QUEUE_SIZE and amy.QUEUE_FULL in out, out)

    async def _one_place_left(guild):
        amy.music_manager.player_for(500).queue.extend(
            [make_track(amy, "x")] * (amy.music.MAX_QUEUE_SIZE - 1))

    guild = connected_crowd(VoiceClient, second)
    _, out = asyncio.run(_play_during(guild, query, _one_place_left))
    verify("a playlist only fills the places left after the lookup",
           len(queued()) == amy.music.MAX_QUEUE_SIZE and queued()[-1] == "song"
           and "1 track(s)" in out, (len(queued()), out))

    guild = connected_crowd(VoiceClient, second)
    verify("a failed lookup leaves the idle timer running",
           asyncio.run(_failed_lookup_then_idle(guild)) == ([True], True))

    for label, client, during in (
            ("during /leave's goodbye", VoiceClient, _goodbye_begins),
            ("while she is disconnecting", _LingeringLeaver, _disconnecting)):
        guild = connected_crowd(client, second)
        it, closed, answered = asyncio.run(_pick_during(guild, during))
        verify("/search pick " + label + " acknowledges the click before waiting", answered)
        verify("/search pick " + label + " says she is leaving, privately, and keeps the menu",
               [(m.kind, m.ephemeral) for m in it.sent] == [("followup", True)]
               and amy.LEFT_BEFORE_QUEUEING in text_of(None, it) and not closed, text_of(None, it))
        verify("...without queueing or rejoining", queued() == [] and _connects == [], queued())

    async def _pick_as_the_queue_fills(guild):
        lock = amy.voice_manager.lock_for(500)
        await lock.acquire()

        async def _finish():
            amy.music_manager.player_for(500).queue.extend(
                [make_track(amy, "x")] * amy.music.MAX_QUEUE_SIZE)
            lock.release()
        return _finish

    guild = connected_crowd(VoiceClient, second)
    it, _, _ = asyncio.run(_pick_during(guild, _pick_as_the_queue_fills))
    verify("/search pick: the queue filled up while it waited, and the reply says so",
           len(queued()) == amy.music.MAX_QUEUE_SIZE and amy.QUEUE_FULL in text_of(None, it),
           len(queued()))

    async def _second_leave_after_a_return(guild):
        late = await _goodbye_begins(guild)
        await _come_back(guild, here)

        async def _nothing(guild):
            return None
        await _play_during(guild, "song", _nothing)
        await late()

    guild = connected_crowd(VoiceClient, second)
    asyncio.run(_second_leave_after_a_return(guild))
    verify("a /leave overtaken by another one does not end the session started since",
           queued() == ["song"] and not guild.voice_client.disconnected, queued())

    guild = connected_crowd(_StuckLeaver, second)

    async def _leave_fails_then_play():
        await (await _goodbye_begins(guild))()

        async def _nothing(guild):
            return None
        return await _play_during(guild, "song", _nothing)

    _, out = asyncio.run(_leave_fails_then_play())
    verify("a /leave that failed does not block later songs", queued() == ["song"], out)
finally:
    (amy.voice.connect_to, amy.announce, amy.advance_playback, amy.music.find_ffmpeg,
     amy.music.resolve_metadata, amy.music.resolve_playlist, amy.say_goodbye,
     amy.music.IDLE_DISCONNECT_DELAY) = _lookup_real
    amy.voice_manager._locks.pop(500, None)
    amy.music_manager.cleanup(500)


class _MadeRoom(VoiceChannel):
    def __init__(self, unreachable=False):
        super().__init__(778, "Made")
        self.deleted, self.unreachable = False, unreachable

    async def delete(self, reason=None):
        await asyncio.sleep(0)
        if self.unreachable:
            raise OSError("connection reset")
        self.deleted = True


class _ConfirmedLeaver(VoiceClient):
    def __init__(self, channel, guild, confirmed=True):
        super().__init__(channel)
        self.guild, self.stopped, self.confirmed = guild, True, confirmed

    async def disconnect(self, force=False):
        self.disconnected = True
        if self.confirmed:
            herself = Member(amy.bot.user.id, is_bot=True)
            herself.guild = self.guild
            state = lambda ch: type("VS", (), {"channel": ch})()
            await amy.on_voice_state_update(herself, state(self.channel), state(None))
        self.guild.voice_client = None


async def _leave_command(guild):
    await amy.voice_leave(Interaction(guild.get_member(OWNER), guild), guild)


async def _leave_idle(guild):
    player = amy.music_manager.player_for(500)
    player.idle_task = asyncio.create_task(amy.idle_disconnect(guild))
    await asyncio.wait([player.idle_task])


def room_after(leave, made=True, confirmed=True, unreachable=False):
    room = _MadeRoom(unreachable)
    guild = crowd(Member(OWNER, room))
    guild.voice_client = _ConfirmedLeaver(room, guild, confirmed)
    if made:
        amy.voice_manager.mark_created(room.id, 500)
    try:
        asyncio.run(leave(guild))
    except OSError as e:
        return e
    remembered = (amy.voice_manager.is_bot_created(room.id)
                  or (room.id, 500) in amy.db.get_bot_voice_channels())
    amy.voice_manager.unmark_created(room.id)
    return guild.voice_client is None, room.deleted, remembered


async def _silent_goodbye(guild):
    return None


_leave_real = (amy.bot._connection.user, amy.say_goodbye, amy.music.IDLE_DISCONNECT_DELAY,
               amy.voice.EMPTY_DISCONNECT_DELAY)
amy.bot._connection.user = Member(1, is_bot=True)
amy.say_goodbye = _silent_goodbye
amy.music.IDLE_DISCONNECT_DELAY = amy.voice.EMPTY_DISCONNECT_DELAY = 0
try:
    for name, leave in (("/leave", _leave_command), ("the idle timer", _leave_idle),
                        ("the empty-channel timer", empty_channel_timer)):
        got = room_after(leave)
        verify(name + " deletes and forgets a channel Amy made", got == (True, True, False), got)
        got = room_after(leave, made=False)
        verify(name + " keeps a channel Amy did not make", got == (True, False, False), got)
    got = room_after(_leave_command, confirmed=False)
    verify("/leave deletes it even if Discord never confirms that she left", got == (True, True, False), got)
    got = room_after(_leave_command, unreachable=True)
    verify("/leave still succeeds when the delete cannot reach Discord", got == (True, False, False), got)
finally:
    (amy.bot._connection.user, amy.say_goodbye, amy.music.IDLE_DISCONNECT_DELAY,
     amy.voice.EMPTY_DISCONNECT_DELAY) = _leave_real
    amy.voice_manager._locks.pop(500, None)
    amy.music_manager.cleanup(500)


async def _until(happened):
    async def spin():
        while not happened():
            await asyncio.sleep(0)
    await asyncio.wait_for(spin(), 10)
    for _ in range(50):
        await asyncio.sleep(0)


async def _made_room_after(happen):
    bot, deleted = amy.bot, []

    async def delete_channel(channel_id, reason=None):
        deleted.append(channel_id)

    real, bot.http.delete_channel = bot.http.delete_channel, delete_channel
    try:
        with gateway_bot(amy) as (guild, gateway):
            room = guild.get_channel(779)
            try:
                vc = await amy.voice.connect_to(room)
                amy.voice_manager.mark_created(room.id, guild.id)
                await happen(guild, vc, gateway)
                remembered = (amy.voice_manager.is_bot_created(room.id),
                              (room.id, guild.id) in amy.db.get_bot_voice_channels())
                await amy.voice.leave_voice(guild, amy.voice_manager)
                return gateway.seen, remembered, deleted
            finally:
                amy.voice_manager.unmark_created(room.id)
                if guild.voice_client is not None:
                    await guild.voice_client.disconnect(force=True)
    finally:
        bot.http.delete_channel = real


async def _drops_and_reconnects(guild, vc, gateway):
    vc.ws.drop(4006)
    await _until(lambda: gateway.seen == [779, None, 779] and vc.is_connected())


async def _is_kicked(guild, vc, gateway):
    gateway.tell(None)
    await _until(lambda: guild.voice_client is None)


async def _reconnects_then_is_kicked(guild, vc, gateway):
    await _drops_and_reconnects(guild, vc, gateway)
    await _is_kicked(guild, vc, gateway)


async def _reconnects_then_socket_closes_before_the_kick_arrives(guild, vc, gateway):
    await _drops_and_reconnects(guild, vc, gateway)
    vc.ws.drop(4014)
    for _ in range(50):
        await asyncio.sleep(0)
    await _is_kicked(guild, vc, gateway)


_timers_waiting = []


def _empty_channel_timers():
    return sum(task.get_name() == "discord.py: on_voice_state_update" for task in asyncio.all_tasks())


def leaves_during_a_reconnect(start_timer, meanwhile=lambda gateway: None):
    async def happen(guild, vc, gateway):
        lock = amy.voice_manager.lock_for(500)
        gateway.moves(USER, 779)
        await _tick()
        async with lock:
            start_timer(guild, gateway)
            await _tick()
            gateway.answering.clear()
            vc.ws.drop(4006)
            await _until(lambda: gateway.seen == [779, None])
        await _tick()
        meanwhile(gateway)
        await _tick()
        _timers_waiting.append(_empty_channel_timers())
        async with lock:
            gateway.answering.set()
            await _until(vc.is_connected)
        await _until(lambda: True)
    return happen


def _listener_leaves(guild, gateway):
    gateway.moves(USER, None)


def _queue_runs_dry(guild, gateway):
    player = amy.music_manager.player_for(500)
    player.idle_task = asyncio.create_task(amy.idle_disconnect(guild))


def _listener_returns(gateway):
    gateway.moves(USER, 779)


def _more_voice_events(gateway):
    for _ in range(5):
        gateway.moves(USER, None)


def _song_is_queued(gateway):
    amy.music_manager.player_for(500).queue.append(make_track(amy, "song"))


class _EndlessSong(discord.AudioSource):
    def read(self):
        return b"frame"

    def is_opus(self):
        return True


def _refused():
    return discord.ConnectionClosed(None, shard_id=None, code=4006)


async def _wait_for(happened, seconds=8):
    deadline = asyncio.get_running_loop().time() + seconds
    while not happened() and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.02)


async def _voice_drops(guild, vc, gateway):
    vc.ws.drop(4006)


_failed_lookups = [0]


def drops_while_playing(problems, meanwhile, songs, drop=_voice_drops, song=_EndlessSong):
    outcome = {}
    _failed_lookups.append(0)

    async def happen(guild, vc, gateway):
        sent, starts = [], []

        async def prepare(track, volume, start_at, filter_name, wanted):
            if not gateway.network:
                _failed_lookups[-1] += 1
                raise OSError("getaddrinfo failed")
            starts.append((track.title, round(start_at, -1)))
            if track.title == "preview" and start_at:
                raise amy.music.NothingLeftToPlay
            if starts == [("slow", 0)]:
                socket_problems[:] = [_refused()]
                vc.ws.drop(4006)
                await _wait_for(lambda: not vc.is_connected())
            if len(starts) > 1 and _drops_while_loading:
                _drops_while_loading.pop()
                vc.ws.drop(4006)
                await _wait_for(lambda: not vc.is_connected())
            return song() if len(starts) == 1 or song is _SongCutOff else _EndlessSong()

        def send(self, data, *, encode=True):
            sent.append(self)

        player = amy.music_manager.player_for(500)
        player.queue.extend(make_track(amy, title) for title in songs)
        real = (amy.music.prepare_source, discord.VoiceClient.send_audio_packet, amy.bot.get_guild)
        amy.music.prepare_source, discord.VoiceClient.send_audio_packet = prepare, send
        amy.bot.get_guild = lambda guild_id: guild
        try:
            gateway.moves(USER, 779)
            if songs:
                await amy.advance_playback(guild)
                await _wait_for(lambda: sent)
            socket_problems[:] = problems
            await drop(guild, vc, gateway)
            await _wait_for(lambda: not vc.is_connected() or hasattr(gateway, "over"))
            if meanwhile is not None:
                await meanwhile(guild, vc, gateway)
            await _wait_for(lambda: guild.voice_client is None or (
                not socket_problems and guild.voice_client.is_connected()), 4)
            sent.clear()
            await _wait_for(lambda: sent, 2)
            now = guild.voice_client
            outcome.update(
                playing=bool(sent) and sent[-1] is now, starts=list(starts),
                current=player.current and player.current.title,
                queue=[t.title for t in player.queue], voice="left" if now is None else "connected" if now.is_connected() else "stuck",
                one_client=now is vc or _stopped_trying(vc._connection))
        finally:
            socket_problems.clear()
            for client in {vc, guild.voice_client} - {None}:
                client.stop()
            await asyncio.sleep(0.05)
            (amy.music.prepare_source, discord.VoiceClient.send_audio_packet, amy.bot.get_guild) = real
    return happen, outcome


def _stopped_trying(connection):
    return all(task is None or task.done() for task in (connection._runner, connection._connector))


async def _is_told_to_leave(guild, vc, gateway):
    await _wait_for(lambda: not socket_problems)
    await amy.voice.leave_voice(guild, amy.voice_manager, on_cleanup=amy.cleanup_guild_music)
    await asyncio.sleep(0.05)


async def _gets_a_new_server_and_is_given_up_on(guild, vc, gateway):
    await _wait_for(lambda: not socket_problems)
    socket_problems.append(HANGS)
    guild._state.parse_voice_server_update({"guild_id": "500", "token": "t", "endpoint": "new.test"})
    await _is_given_up_on(guild, vc, gateway)


async def _skips(guild, vc, gateway):
    amy.music_manager.player_for(500).skip_requested = True
    vc.stop()


async def _is_given_up_on(guild, vc, gateway):
    await _wait_for(lambda: not socket_problems)
    vc.lost_at = amy.time.monotonic() - 500
    player = amy.music_manager.player_for(500)
    if player.voice_lost_at is not None:
        player.started_at = player.voice_lost_at - 60
    await amy.voice_watch_task.coro()
    await _wait_for(lambda: guild.voice_client is not vc)


_during_outage, _drops_while_loading, _noted, _rejoins = [], [], [], []


async def _network_goes_down(guild, vc, gateway):
    gateway.goes_down(vc)


async def _network_returns(guild, vc, gateway):
    await asyncio.sleep(0.5)
    _during_outage.append(list(gateway.refused))
    gateway.comes_back()


async def _network_returns_after_the_limit(guild, vc, gateway):
    vc.lost_at -= 500
    amy.voice.gateway.back_at = 0
    await amy.voice_watch_task.coro()
    gateway.comes_back()
    await asyncio.sleep(0)
    await amy.voice_watch_task.coro()


async def _network_returns_with_a_new_session(guild, vc, gateway):
    await gateway.starts_a_new_session()


async def _is_replaced_before_she_notices(guild, vc, gateway):
    gateway.seen.append(None)
    guild._state._voice_clients.clear()
    new = await amy.voice.connect_to(guild.get_channel(779))
    joined = list(gateway.seen)
    vc.ws.drop(4006)
    await asyncio.sleep(0.5)
    _noted.append((gateway.seen == joined, guild.voice_client is new, new.is_connected()))
    vc.cleanup()
    _noted.append(guild.voice_client is new)
    gateway.over = True


async def _joins_anew_in_a_new_session(guild, vc, gateway):
    gateway.up = gateway.network = True
    gateway.seen.append(None)
    guild._state._voice_clients.clear()
    await amy.voice.connect_to(guild.get_channel(779))
    gateway.comes_back()
    await asyncio.sleep(0.5)
    _rejoins.append(list(gateway.seen))


async def _is_kicked_while_the_network_is_down(guild, vc, gateway):
    VoiceGateway.tell(gateway, None)
    await asyncio.sleep(0.05)
    gateway.comes_back()
    await asyncio.sleep(1)


async def _is_moved_while_the_network_is_down(guild, vc, gateway):
    gateway.moves(USER, 780)
    gateway.moves(1, 780)
    await asyncio.sleep(0.05)
    gateway.comes_back()
    await _wait_for(vc.is_connected)
    _noted.append((vc.channel.id, gateway.seen[-1]))


async def _leaves_right_after_the_network_returns(guild, vc, gateway):
    gateway.comes_back()
    real, amy.say_goodbye = amy.say_goodbye, _silent_goodbye
    try:
        reply = await amy.voice_leave(Interaction(guild.get_member(USER), guild), guild)
    finally:
        amy.say_goodbye = real
    _noted.append(text_of(reply))
    await asyncio.sleep(1)


async def _voice_server_crashes(guild, vc, gateway):
    vc.ws.drop(4015)
    gateway.over = True


async def _leaves_and_joins_again(guild, vc, gateway):
    await _wait_for(lambda: gateway.seen[1:] and vc.is_connected(), 3)
    _rejoins.append(list(gateway.seen))


async def _comes_back_on_the_second_try(guild, vc, gateway):
    await _wait_for(lambda: not socket_problems)
    await _leaves_and_joins_again(guild, vc, gateway)


async def _gets_a_voice_server_she_cannot_reach(guild, vc, gateway):
    _the_voice_server_moves(guild, gateway)


async def _is_looked_at_once_discord_py_stopped(guild, vc, gateway):
    await _wait_for(vc._connection._runner.done)
    await amy.voice_watch_task.coro()


async def _voice_drops_and_a_retry_times_out(guild, vc, gateway):
    vc._connection.timeout = 0.5
    vc.ws.drop(4006)


async def _is_kicked_once_back(guild, vc, gateway):
    await _wait_for(lambda: not socket_problems and vc.is_connected())
    VoiceGateway.tell(gateway, None)
    await _wait_for(lambda: guild.voice_client is None, 1)


async def _voice_drops_while_a_seek_loads(guild, vc, gateway):
    _drops_while_loading.append(True)
    amy.music_manager.player_for(500).current.query = "https://youtu.be/first"
    interaction = Interaction(guild.get_member(USER), guild)
    reply = await amy.music_seek(amy.MusicContext.build(interaction, guild), "0:20")
    _noted.append(text_of(reply))


async def _queue_is_saved(guild, vc, gateway):
    amy.snapshot_player(500)
    _noted.append(amy.db.load_player_state(500)["voice_channel_id"])


class _SongCutOff(_EndlessSong):
    def __init__(self):
        self.stalled, self.cut = threading.Event(), threading.Event()

    def read(self):
        if self.stalled.is_set():
            self.cut.wait(5)
            return b""
        return super().read()


def _song_is_cut_off_at(seconds):
    async def drop(guild, vc, gateway):
        song = amy.mixer.music_source(vc)
        song.stalled.set()
        await asyncio.sleep(0.1)
        amy.music_manager.player_for(500).started_at = amy.time.monotonic() - seconds
        gateway.goes_down(vc)
        await _wait_for(lambda: not vc.is_connected())
        song.cut.set()
    return drop


def _cut_off(vc, seconds=30):
    player, song = amy.music_manager.player_for(500), amy.mixer.music_source(vc)
    player.started_at += player.position() - seconds
    song.stalled.set()
    song.cut.set()


def _in_this_order(notices_first, returns, cut=None, code=4006):
    async def drop(guild, vc, gateway):
        gateway.goes_silent()
        if cut == "before":
            _cut_off(vc)
            await asyncio.sleep(0.1)
        if notices_first == "voice":
            vc.ws.drop(1006 if code == 4006 else code)
            if code == 4006:
                await _wait_for(lambda: 779 in gateway.vanished)
            else:
                await asyncio.sleep(0.1)
        gateway.goes_down()
        if cut == "during":
            _cut_off(vc)
        await asyncio.sleep(0.2)
        if returns == "resume":
            gateway.comes_back()
        else:
            await gateway.starts_a_new_session()
        if notices_first == "gateway":
            await asyncio.sleep(0.1)
            joins = gateway.seen.count(779)
            vc.ws.drop(code)
            await _wait_for(lambda: gateway.seen.count(779) > joins, 3)
        await _wait_for(lambda: vc.is_connected() and guild.voice_client is vc, 3)
        assert gateway.seen.count(779) > 1, "she didn't join again"
        if cut == "after":
            _cut_off(vc)
        await asyncio.sleep(0.4)
        joined = list(gateway.seen)
        await asyncio.sleep(0.3)
        _calm.append(gateway.seen == joined)
        gateway.over = True
    return drop


_calm = []


async def _is_kicked_in_a_new_session(guild, vc, gateway):
    gateway.goes_down()
    await gateway.starts_a_new_session()
    await asyncio.sleep(0.1)
    gateway.seen.append(779)
    vc.ws.drop(4014)
    await asyncio.sleep(0.02)
    VoiceGateway.tell(gateway, None)
    await asyncio.sleep(0.5)
    assert gateway.seen == [779, None, 779, None], gateway.seen
    gateway.over = True


async def _voice_closes_while_the_gateway_is_down(guild, vc, gateway):
    gateway.goes_down()
    await asyncio.sleep(0.05)
    vc.ws.drop(4014)
    await asyncio.sleep(0.1)
    await gateway.starts_a_new_session()
    await _wait_for(lambda: gateway.seen.count(779) > 1 and vc.is_connected(), 3)
    joined = list(gateway.seen)
    assert joined.count(779) == 2, joined
    _the_voice_server_moves(guild, gateway)
    await asyncio.sleep(0.4)
    assert gateway.seen == joined, "a new voice server needs no new join"
    gateway.over = True


async def _is_kicked_after_a_leave_that_vanished(guild, vc, gateway):
    gateway.goes_silent()
    vc.ws.drop(1006)
    await _wait_for(lambda: 779 in gateway.vanished)
    gateway.goes_down()
    VoiceGateway.tell(gateway, None)
    await asyncio.sleep(0.05)
    gateway.comes_back()
    await _wait_for(vc.is_connected, 3)
    _noted.append(vc.is_connected() and guild.voice_client is vc)
    VoiceGateway.tell(gateway, None)
    await _wait_for(lambda: guild.voice_client is None, 1)
    gateway.over = True


async def _everyone_left_during_the_outage(guild, vc, gateway):
    gateway.goes_down(vc)
    await _wait_for(lambda: not vc.is_connected())
    await gateway.starts_a_new_session(listeners=())
    await _wait_for(lambda: gateway.seen.count(779) > 1, 3)
    await _wait_for(lambda: guild.voice_client is None, 2)
    gateway.over = True


async def _is_paused_through_the_outage(guild, vc, gateway):
    player = amy.music_manager.player_for(500)
    amy.music.pause_music(vc, player)
    at = player.position()
    await _in_this_order("voice", "resume")(guild, vc, gateway)
    _noted.append((vc.is_paused(), abs(player.position() - at) < 0.1))
    amy.music.resume_music(vc, player)


async def _speaks_through_the_outage(guild, vc, gateway):
    heard = threading.Event()

    class Speech(_EndlessSong):
        def read(self):
            return b"" if heard.is_set() else b"speech"

    ended = []
    vc.play(Speech(), after=ended.append)
    await _in_this_order("voice", "new session")(guild, vc, gateway)
    _noted.append((vc.is_playing(), list(ended)))
    heard.set()
    await _wait_for(lambda: ended)


async def _ends_early_again_and_again(guild, vc, gateway):
    player = amy.music_manager.player_for(500)
    player.current.query = "https://youtu.be/first"

    async def ends_at(seconds):
        ended = vc.source
        _cut_off(vc, seconds)
        await _wait_for(lambda: vc.source not in (None, ended) and vc.is_playing(), 2)

    for seconds in (12, 22, 32):
        await ends_at(seconds)
    interaction = Interaction(guild.get_member(USER), guild)
    await amy.music_seek(amy.MusicContext.build(interaction, guild), "0:04")
    for seconds in (12, 22, 32, 42, 12):
        await ends_at(seconds)
    gateway.over = True


async def _waits_for_the_network(guild, vc, gateway, then):
    player = amy.music_manager.player_for(500)
    gateway.goes_silent()
    _cut_off(vc)
    await _wait_for(lambda: _failed_lookups[-1])
    await asyncio.sleep(0.1)
    await then(player)
    gateway.network = True
    await asyncio.sleep(0.5)
    gateway.over = True


async def _is_saved_and_skipped_while_waiting(guild, vc, gateway):
    async def look(player):
        amy.snapshot_player(500)
        _while_waiting.append(round(amy.db.load_player_state(500)["resume_position"], -1))
        ctx = amy.MusicContext.build(Interaction(guild.get_member(USER), guild), guild)
        _while_waiting.append(text_of(await amy.music_skip(ctx)))

    await _waits_for_the_network(guild, vc, gateway, look)
    _while_waiting.append(text_of(amy.nothing_playing(SimpleNamespace(
        queue=[1], lock=asyncio.Lock(), waiting_for_network=amy.music_manager.player_for(500).waiting_for_network))))


async def _is_stopped_during_the_network_check(guild, vc, gateway):
    player, real = amy.music_manager.player_for(500), amy.voice.discord_answers

    async def checks_slowly():
        if len(_stopped) == 0:
            _stopped.append(True)
            player.stop_all()
        return False

    amy.voice.discord_answers = checks_slowly
    real_delay, amy.music.IDLE_DISCONNECT_DELAY = amy.music.IDLE_DISCONNECT_DELAY, 60
    gateway.goes_silent()
    _cut_off(vc)
    await _wait_for(lambda: _stopped)
    await asyncio.sleep(0.1)
    amy.voice.discord_answers, gateway.network = real, True
    await asyncio.sleep(0.5)
    amy.music.IDLE_DISCONNECT_DELAY = real_delay
    gateway.over = True


_while_waiting, _stopped = [], []
_ended_early = []


async def _ends_early_without_a_drop(guild, vc, gateway):
    told, real = [], amy.tell_unplayable

    async def tell(_channel_id, failed):
        told.extend(failed.titles)

    amy.tell_unplayable = tell
    try:
        _cut_off(vc)
        await asyncio.sleep(0.5)
    finally:
        amy.tell_unplayable = real
    _ended_early.append(([t.title for t in amy.music_manager.player_for(500).history], told))
    gateway.over = True


async def _gateway_is_lost_twice_at_once(guild, vc, gateway):
    gateway.goes_silent()
    vc.ws.drop(1006)
    await _wait_for(lambda: 779 in gateway.vanished)
    for _ in range(5):
        amy.voice.gateway.lost()
        await asyncio.sleep(0)
    gateway.goes_down()
    await asyncio.sleep(0.1)
    gateway.comes_back()
    await _wait_for(vc.is_connected, 3)
    gateway.over = True


async def _ends_with_autoplay_on(guild, vc, gateway):
    looked_up = []

    async def related(last):
        looked_up.append(gateway.network)
        return [make_track(amy, "related")] if gateway.network else []

    real = amy.autoplay_applies, amy.autoplay_candidates, amy.music.autoplay_picks
    amy.autoplay_applies = lambda *args, **options: True
    amy.autoplay_candidates, amy.music.autoplay_picks = related, lambda found, _recent: found
    try:
        gateway.goes_silent()
        _cut_off(vc, 59)
        await _wait_for(lambda: looked_up)
        gateway.goes_down(vc)
        await asyncio.sleep(0.3)
        gateway.comes_back()
        await _wait_for(lambda: len(looked_up) > 1 and vc.is_playing(), 3)
    finally:
        amy.autoplay_applies, amy.autoplay_candidates, amy.music.autoplay_picks = real
    gateway.over = True


async def _both_servers_drop(guild, vc, gateway):
    state = guild._state
    other = real_guild(state, guild_id=600)
    state._add_guild(other)
    gateway.moves(USER, 879, 600)
    second = await amy.voice.connect_to(other.get_channel(879))
    gateway.goes_silent()
    second.ws.drop(1006)
    vc.ws.drop(1006)
    await _wait_for(lambda: gateway.vanished.count(None) > 1)
    gateway.goes_down()
    await gateway.starts_a_new_session()
    await _wait_for(lambda: vc.is_connected() and second.is_connected(), 3)
    _noted.append((second.is_connected(), other.voice_client is second))
    await second.disconnect(force=True)
    gateway.over = True


class _SpeechOverOpus(discord.AudioSource):
    reads = 0

    def read(self):
        self.reads += 1
        return b"" if self.reads > 6 else amy.mixer.SILENCE if self.reads > 3 else b"opus"

    def is_opus(self):
        return self.reads <= 3


async def _speaks_over_a_song(guild, vc, gateway):
    packets, ended = [], []
    real, discord.VoiceClient._get_voice_packet = (
        discord.VoiceClient._get_voice_packet, lambda client, data: packets.append(data) or b"")
    try:
        vc.play(_SpeechOverOpus(), after=ended.append)
        await _wait_for(lambda: ended)
    finally:
        discord.VoiceClient._get_voice_packet = real
    speech = [data for data in packets if data not in (b"opus", discord.player.OPUS_SILENCE)]
    _heard.append((ended, len(speech)))


async def _drops_twice_between_watch_ticks(guild, vc, gateway):
    clock = [1000.0]
    real = amy.voice.time, amy.music.time
    amy.voice.time = amy.music.time = SimpleNamespace(monotonic=lambda: clock[0], sleep=real[0].sleep)
    player = amy.music_manager.player_for(500)
    player.mark_started(0.0)
    gateway.moves(USER, 779)

    async def drop():
        gateway.answering.clear()
        vc.ws.drop(4006)
        await _until(lambda: not vc.is_connected())

    async def come_back():
        gateway.answering.set()
        await _until(vc.is_connected)

    try:
        for happens in (drop, come_back, drop):
            clock[0] += 10
            await happens()
            clock[0] += 5
            _positions.append(player.position())
        _positions.append((vc.lost_at, vc.is_lost()))
        await come_back()
    finally:
        amy.voice.time, amy.music.time = real
        player.mark_stopped()


async def _is_given_up_on_and_cannot_rejoin(guild, vc, gateway):
    async def refuse(channel):
        raise asyncio.TimeoutError()

    real, amy.voice.connect_to = amy.voice.connect_to, refuse
    try:
        await _is_given_up_on(guild, vc, gateway)
        await asyncio.sleep(0.5)
    finally:
        amy.voice.connect_to = real


def _she_is_kicked(guild, gateway):
    VoiceGateway.tell(gateway, None)


def _the_voice_server_moves(guild, gateway):
    guild._state.parse_voice_server_update({"guild_id": "500", "token": "t", "endpoint": "new.test"})


def joins_when(problems, meanwhile=None):
    async def join():
        loop, limits = asyncio.get_running_loop(), (voice.FIRST_CONNECT_TIMEOUT, voice.CONNECT_TIMEOUT)
        voice.FIRST_CONNECT_TIMEOUT, voice.CONNECT_TIMEOUT = 0.5, 3
        with gateway_bot(amy) as (guild, gateway):
            answer = gateway.tell
            gateway.tell = lambda channel_id: loop.call_later(0 if channel_id else 0.3, answer, channel_id)
            socket_problems[:] = problems
            begun = loop.time()

            async def once_the_first_socket_hangs():
                await _wait_for(lambda: not socket_problems, 5)
                meanwhile(guild, gateway)

            interrupting = meanwhile and asyncio.create_task(once_the_first_socket_hangs())
            try:
                vc = await voice.connect_to(guild.get_channel(779))
                outcome = "joined" if vc is guild.voice_client and vc.is_connected() else "stuck"
                limit = vc.timeout
            except asyncio.TimeoutError:
                outcome, limit = "refused" if guild.voice_client is None else "stuck", None
            except asyncio.CancelledError:
                await _wait_for(lambda: guild.voice_client and guild.voice_client.is_connected(), 2)
                outcome, limit = "joined later", guild.voice_client and guild.voice_client.timeout
            finally:
                took = loop.time() - begun
                voice.FIRST_CONNECT_TIMEOUT, voice.CONNECT_TIMEOUT = limits
                socket_problems.clear()
            seen = list(gateway.seen)
            if interrupting:
                await interrupting
            if guild.voice_client is not None:
                await guild.voice_client.disconnect(force=True)
            return outcome, limit, seen, took
    voice = amy.voice
    return asyncio.run(join())


_real_delay = getattr(amy.voice, "RECONNECT_DELAY", None)
amy.voice.RECONNECT_DELAY = 0.05
_reconnect_real = (discord.voice_state.ExponentialBackoff,
                   discord.voice_state.DiscordVoiceWebSocket.from_connection_state)
discord.voice_state.ExponentialBackoff = NoDelay
discord.voice_state.DiscordVoiceWebSocket.from_connection_state = fake_voice_socket
try:
    for label, happen, expect in (
            ("a channel Amy made is remembered through a voice reconnect, then deleted when she leaves",
             _drops_and_reconnects, ([779, None, 779, None], (True, True), [779])),
            ("a channel Amy made is forgotten when someone disconnects her",
             _is_kicked, ([779, None], (False, False), [])),
            ("a kick after a reconnect still forgets it",
             _reconnects_then_is_kicked, ([779, None, 779, None], (False, False), [])),
            ("...also when the voice socket closes before Discord reports the kick",
             _reconnects_then_socket_closes_before_the_kick_arrives,
             ([779, None, 779, None], (False, False), []))):
        got = asyncio.run(_made_room_after(happen))
        verify(label, got == expect, got)

    amy.music.IDLE_DISCONNECT_DELAY = amy.voice.EMPTY_DISCONNECT_DELAY = 0
    left, stayed = (False, False), (True, True)
    for label, happen, expect in (
            ("empty-channel timer firing during a voice reconnect leaves once she is back",
             leaves_during_a_reconnect(_listener_leaves), left),
            ("...but stays when someone returned meanwhile",
             leaves_during_a_reconnect(_listener_leaves, _listener_returns), stayed),
            ("the last listener leaving during a voice reconnect still makes her leave",
             leaves_during_a_reconnect(lambda guild, gateway: None,
                                       lambda gateway: gateway.moves(USER, None)), left),
            ("...and still leaves after more voice events meanwhile",
             leaves_during_a_reconnect(_listener_leaves, _more_voice_events), left),
            ("idle timer firing during a voice reconnect leaves once she is back",
             leaves_during_a_reconnect(_queue_runs_dry), left),
            ("...but stays when a song was queued meanwhile",
             leaves_during_a_reconnect(_queue_runs_dry, _song_is_queued), stayed)):
        amy.music_manager.cleanup(500)
        amy.voice_manager._locks.pop(500, None)
        _, *got = asyncio.run(_made_room_after(happen))
        verify(label, got == [expect, [779]], got)
    for label, problems, meanwhile, songs, expect in (
            ("a song plays on after a reconnect whose first attempt failed", [_refused()], None,
             ("first", "second"), dict(playing=True, starts=[("first", 0)], current="first",
                                       queue=["second"], voice="connected")),
            ("a skip while voice is down plays the next song once she is back", [_refused()], _skips,
             ("first", "second"), dict(playing=True, starts=[("first", 0), ("second", 0)],
                                       current="second", queue=[], voice="connected")),
            ("voice that never comes back is dropped, joined again, and the song goes on from there",
             [HANGS], _is_given_up_on, ("first", "second"),
             dict(playing=True, starts=[("first", 0), ("first", 60)], current="first",
                  queue=["second"], voice="connected")),
            ("...also while discord.py is still trying, and its attempt is stopped", [HANGS],
             _is_given_up_on, ("first", "second"),
             dict(playing=True, starts=[("first", 0), ("first", 60)], current="first",
                  queue=["second"], voice="connected")),
            ("...also when that attempt had moved to a new voice server", [HANGS],
             _gets_a_new_server_and_is_given_up_on, ("first", "second"),
             dict(playing=True, starts=[("first", 0), ("first", 60)], current="first",
                  queue=["second"], voice="connected")),
            ("leaving while voice is down stops discord.py from coming back", [HANGS],
             _is_told_to_leave, ("first", "second"),
             dict(playing=False, starts=[("first", 0)], current=None, queue=[], voice="left")),
            ("a song still loading when voice drops is played once she is back", [_refused()], None,
             ("slow", "second"), dict(playing=True, starts=[("slow", 0), ("slow", 0)],
                                      current="slow", queue=["second"], voice="connected")),
            ("if she cannot join again, the queue is kept", [HANGS],
             _is_given_up_on_and_cannot_rejoin, ("first", "second"),
             dict(playing=False, starts=[("first", 0)], current=None, queue=["first", "second"],
                  voice="left")),
            ("...and with nothing to play she just leaves", [HANGS], _is_given_up_on,
             (), dict(playing=False, starts=[], current=None, queue=[], voice="left"))):
        amy.music_manager.cleanup(500)
        amy.voice_manager._locks.pop(500, None)
        happen, got = drops_while_playing(problems, meanwhile, songs)
        try:
            asyncio.run(_made_room_after(happen))
        except Exception as e:
            got = repr(e)
        verify(label, got == dict(expect, one_client=True), got)

    first_goes_on = dict(playing=True, starts=[("first", 0)], current="first", queue=["second"],
                         voice="connected")
    gone = dict(playing=False, starts=[("first", 0)], current=None, queue=[], voice="left")
    no_network = OSError("getaddrinfo failed")
    for label, problems, drop, meanwhile, song, expect in (
            ("a full network drop: the song goes on once the gateway is back", [],
             _network_goes_down, _network_returns, _EndlessSong, first_goes_on),
            ("...also when the first voice sockets still fail", [no_network, no_network],
             _network_goes_down, _network_returns, _EndlessSong, first_goes_on),
            ("...and the limit doesn't run while the gateway is down", [], _network_goes_down,
             _network_returns_after_the_limit, _EndlessSong, first_goes_on),
            ("...and when Discord starts a new session", [], _network_goes_down,
             _network_returns_with_a_new_session, _EndlessSong, first_goes_on),
            ("...but not when she joined anew meanwhile", [], _network_goes_down,
             _joins_anew_in_a_new_session, _EndlessSong, dict(first_goes_on, playing=False)),
            ("a kick during a network drop is final", [], _network_goes_down,
             _is_kicked_while_the_network_is_down, _EndlessSong, gone),
            ("a move during a network drop is kept", [], _network_goes_down,
             _is_moved_while_the_network_is_down, _EndlessSong, first_goes_on),
            ("/leave right after a network drop is final", [], _network_goes_down,
             _leaves_right_after_the_network_returns, _EndlessSong, gone),
            ("a song that lost its stream in the drop goes on from there", [],
             _song_is_cut_off_at(30), _network_returns, _SongCutOff,
             dict(first_goes_on, starts=[("first", 0), ("first", 30)])),
            ("...but one that was over is over", [], _song_is_cut_off_at(59), _network_returns,
             _SongCutOff, dict(first_goes_on, starts=[("first", 0), ("second", 0)],
                               current="second", queue=[])),
            ("a voice socket that can't be opened is tried again", [no_network], _voice_drops,
             _comes_back_on_the_second_try,
             _EndlessSong, first_goes_on),
            ("a voice server crash keeps the song", [],
             _voice_server_crashes, _leaves_and_joins_again, _EndlessSong, first_goes_on),
            ("a voice client discord.py gave up on is replaced at the next look", [no_network],
             _gets_a_voice_server_she_cannot_reach, _is_looked_at_once_discord_py_stopped,
             _EndlessSong, dict(first_goes_on, starts=[("first", 0), ("first", 0)])),
            ("a kick after a retry is still a kick", [_refused()], _voice_drops_and_a_retry_times_out,
             _is_kicked_once_back, _EndlessSong, gone),
            ("a voice drop while a seek loads keeps the song", [_refused()],
             _voice_drops_while_a_seek_loads, None, _EndlessSong,
             dict(first_goes_on, starts=[("first", 0), ("first", 20)])),
            ("the queue can be saved during a drop", [_refused()], _voice_drops, _queue_is_saved,
             _EndlessSong, first_goes_on),
            *((f"network drop, {first} notices first, {returns}, song cut off {cut or 'never'}", [],
               _in_this_order(first, returns, cut), None, _SongCutOff,
               dict(first_goes_on, starts=[("first", 0), ("first", 30)] if cut else [("first", 0)]))
              for first in ("voice", "gateway") for returns in ("resume", "new session")
              for cut in (None, "before", "during", "after")),
            *((f"voice closed with 4014, {first} notices first, {returns}, song cut off {cut or 'never'}", [],
               _in_this_order(first, returns, cut, 4014), None, _SongCutOff,
               dict(first_goes_on, starts=[("first", 0), ("first", 30)] if cut else [("first", 0)]))
              for first, returns, cut in (
                  ("voice", "resume", None), ("voice", "new session", None),
                  ("voice", "new session", "during"), ("gateway", "new session", None),
                  ("gateway", "new session", "before"), ("gateway", "new session", "during"),
                  ("gateway", "new session", "after"))),
            ("...also while the gateway is down, and a later server change is an ordinary one", [],
             _voice_closes_while_the_gateway_is_down, None, _EndlessSong, first_goes_on),
            ("a kick in the new session is final, also when 4014 comes first", [],
             _is_kicked_in_a_new_session, None, _EndlessSong, gone),
            ("a kick that looks like her own lost leave brings her back, the next one is final", [],
             _is_kicked_after_a_leave_that_vanished, None, _EndlessSong, gone),
            ("she leaves a channel that emptied during the outage", [],
             _everyone_left_during_the_outage, None, _EndlessSong, gone),
            ("a paused song stays paused, and can go on", [], _is_paused_through_the_outage, None,
             _EndlessSong, first_goes_on),
            ("two servers drop and both come back", [], _both_servers_drop, None, _EndlessSong,
             first_goes_on)):
        amy.music_manager.cleanup(500)
        amy.voice_manager._locks.pop(500, None)
        happen, got = drops_while_playing(problems, meanwhile, ("first", "second"), drop, song)
        try:
            asyncio.run(_made_room_after(happen))
        except Exception as e:
            got = repr(e)
        verify(label, got == dict(expect, one_client=True), got)
    verify("...and she doesn't leave and join again and again", len(_calm) == 24 and all(_calm), _calm)
    for label, songs, drop, expect in (
            ("a short network failure uses up no song", ["s%d" % i for i in range(5)],
             _in_this_order("gateway", "resume", "before"),
             dict(playing=True, starts=[("s0", 0), ("s0", 30)], current="s0",
                  queue=["s1", "s2", "s3", "s4"], voice="connected")),
            ("a song that ends early without a drop goes on too", ["first", "second"],
             _ends_early_without_a_drop, dict(first_goes_on, starts=[("first", 0), ("first", 30)])),
            ("...unless there is nothing left of it", ["preview", "second"], _ends_early_without_a_drop,
             dict(first_goes_on, starts=[("preview", 0), ("preview", 30), ("second", 0)],
                  current="second", queue=[])),
            ("...at most three times, and a seek or a new song begins a new count", ["first", "second"],
             _ends_early_again_and_again,
             dict(first_goes_on, starts=[("first", at) for at in (0, 10, 20, 30, 0, 10, 20, 30)]
                  + [("second", 0), ("second", 10)],
                  current="second", queue=[])),
            ("a song that waits for the network is saved, and /skip says what she waits for",
             ["first", "second"], _is_saved_and_skipped_while_waiting,
             dict(first_goes_on, starts=[("first", 0), ("first", 30)])),
            ("/stop while the network is checked is final", ["first", "second"],
             _is_stopped_during_the_network_check,
             dict(playing=False, starts=[("first", 0)], current=None, queue=[], voice="connected")),
            ("two reports of the same gateway loss are fine", ["first", "second"],
             _gateway_is_lost_twice_at_once, first_goes_on),
            ("an old client that notices late leaves the new one alone", ["first", "second"],
             _is_replaced_before_she_notices, dict(first_goes_on, playing=False)),
            ("autoplay looks again when the network failed during its lookup", ["first"],
             _ends_with_autoplay_on, dict(playing=True, starts=[("first", 0), ("related", 0)],
                                          current="related", queue=[], voice="connected")),
            ("speech goes on after the outage", [], _speaks_through_the_outage,
             dict(playing=False, starts=[], current=None, queue=[], voice="connected"))):
        amy.music_manager.cleanup(500)
        amy.voice_manager._locks.pop(500, None)
        happen, got = drops_while_playing([], None, songs, drop, _SongCutOff)
        try:
            asyncio.run(_made_room_after(happen))
        except Exception as e:
            got = repr(e)
        verify(label, got == dict(expect, one_client=True), got)
    verify("...the saved position and what /skip says are right", len(_while_waiting) == 3
           and _while_waiting[0] == 30 and "by itself" in _while_waiting[1]
           and "/join" not in _while_waiting[1] and "/join" in _while_waiting[2], _while_waiting)
    verify("...which then counts as played, without a message",
           _ended_early == [([], []), (["preview"], [])], _ended_early)
    verify("a song that can't be looked up without a network is tried once, then waits",
           max(_failed_lookups) == 1, _failed_lookups)
    verify("nothing tries to join while the gateway is down",
           _during_outage and all(779 not in refused for refused in _during_outage), _during_outage)
    verify("retries leave the channel first, and stop when she joined anew",
           _rejoins == [[779, None, 779], [779, None, 779, None, 779], [779, None, 779]], _rejoins)
    verify("...the moved, left, sought and saved ones say so",
           len(_noted) == 10 and _noted[0] == (780, 780) and "Left" in _noted[1]
           and "still playing" in _noted[2] and _noted[3] == 779, _noted)
    verify("...she came back, stayed paused, came back in both servers kept speaking and was not thrown out",
           _noted[4:] == [True, (True, True), (True, True), (True, True, True), True, (True, [])], _noted[4:])

    async def _looks_for_discord(opened):
        asked, real, limit = [], asyncio.open_connection, amy.voice.NETWORK_CHECK_TIMEOUT

        async def open_connection(host, port):
            asked.append((host, port))
            return await opened()

        asyncio.open_connection, amy.voice.NETWORK_CHECK_TIMEOUT = open_connection, 0.1
        try:
            return await amy.voice.discord_answers.real(), asked
        except Exception as e:
            return repr(e), asked
        finally:
            asyncio.open_connection, amy.voice.NETWORK_CHECK_TIMEOUT = real, limit

    async def _connects():
        return None, SimpleNamespace(close=lambda: _closed.append(True))

    async def _no_dns():
        raise OSError("getaddrinfo failed")

    async def _hangs():
        await asyncio.sleep(60)

    _closed = []
    got = [asyncio.run(_looks_for_discord(opened)) for opened in (_connects, _no_dns, _hangs)]
    verify("the network is back once Discord can be reached",
           got == [(answer, [("discord.com", 443)]) for answer in (True, False, False)] and _closed == [True],
           (got, _closed))

    async def _started_up():
        async def stop_here(**_kwargs):
            raise InterruptedError
        real, amy.bot.change_presence = amy.bot.change_presence, stop_here
        try:
            await amy.on_ready()
        except InterruptedError:
            pass
        finally:
            amy.bot.change_presence = real

    amy.voice.gateway.lost()
    asyncio.run(_started_up())
    verify("a new session counts as the gateway being back", amy.voice.gateway.up)

    async def _snapshot_tick(lock_held):
        saved, real = [], amy.snapshot_player
        amy.snapshot_player = saved.append
        amy.music_manager.player_for(500)
        lock = amy.voice_manager.lock_for(500)
        try:
            if lock_held:
                await lock.acquire()
            await amy.snapshot_queues_task.coro()
        finally:
            amy.snapshot_player = real
            if lock_held:
                lock.release()
        return 500 in saved

    got = asyncio.run(_snapshot_tick(True)), asyncio.run(_snapshot_tick(False))
    verify("no snapshot is taken while she joins or leaves", got == (False, True), got)
    amy.voice_manager._locks.pop(500, None)

    for label, problems, meanwhile, expect, longest in (
            ("a voice connection that hangs is tried once more", [HANGS], None,
             ("joined", 3, [779, None, 779]), 2),
            ("...and refused after the second try, without waiting any longer", [HANGS, HANGS],
             None, ("refused", None, [779, None, 779, None]), 6),
            ("...but not after someone disconnects her during the first try", [HANGS], _she_is_kicked,
             ("refused", None, [779, None]), 2),
            ("...and a first try that works keeps the usual limit for reconnects", [], None,
             ("joined", 3, [779]), 2),
            ("...as does one that a new voice server interrupts", [HANGS], _the_voice_server_moves,
             ("joined later", 3, [779, 779]), 2)):
        *got, took = joins_when(problems, meanwhile)
        verify(label, tuple(got) == expect and took < longest, (got, took))

    _heard, _positions = [], []
    asyncio.run(_made_room_after(_speaks_over_a_song))
    verify("speech over a song that was already Opus is encoded and sent", _heard == [([None], 3)], _heard)
    asyncio.run(_made_room_after(_drops_twice_between_watch_ticks))
    verify("the song's position stands still while voice is down, from the moment it drops",
           _positions[:3] == [10.0, 15.0, 25.0], _positions)
    verify("...and a second drop before the next watch tick is timed on its own",
           _positions[3] == (1040.0, False), _positions)

    verify("voice events during a reconnect never add a second empty-channel timer",
           _timers_waiting == [1, 0, 1, 1, 0, 0], _timers_waiting)
finally:
    amy.music.IDLE_DISCONNECT_DELAY, amy.voice.EMPTY_DISCONNECT_DELAY = _delays
    amy.voice.RECONNECT_DELAY = _real_delay
    amy.voice_manager._locks.pop(500, None)
    amy.music_manager.cleanup(500)
    (discord.voice_state.ExponentialBackoff,
     discord.voice_state.DiscordVoiceWebSocket.from_connection_state) = _reconnect_real

print()
print("{}/{} passed".format(sum(results), len(results)))
