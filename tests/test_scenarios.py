import asyncio
import http.server
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import discord
import ollama
import yt_dlp

import elevenlabs_tts
import music
import speech
import voice
from _check import check, fails, finish
from _fakes import (HANGS, Interaction, NoDelay, SentMessage, fake_voice_socket, gateway_bot,
                    isolate_db, load_bot, socket_problems, text_of)
from mixer import audioop

SONG, SONG_TITLE = "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "Never Gonna Give You Up"
SECOND, SECOND_TITLE = "https://youtu.be/jNQXAC9IVRw", "Me at the zoo"
CLOUD, CLOUD_TITLE = "https://soundcloud.com/forss/flickermood", "Flickermood"
GUILD, ROOM, CHAT, LISTENER = 500, 779, 77, 99
FRAMES = 50
OUTAGE = 15
RATE = 2000
AUDIBLE, SILENT = 300, 20
FIRST_LIFE = "first-life"
FORBIDDEN = ("elevenlabs", "discord")
VOICE_CAN = discord.Permissions(view_channel=True, connect=True, speak=True)

hosts, sent, cards, references, not_tested, processes = [], [], [], {}, [], []
refusals = []
_getaddrinfo, _Popen = socket.getaddrinfo, subprocess.Popen
amy = guild = None


class GaveUp(Exception):
    pass


class TrackedPopen(_Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        processes.append(self)


def guarded_getaddrinfo(host, *args, **kwargs):
    name = (host.decode() if isinstance(host, bytes) else str(host)).lower()
    hosts.append(name)
    if any(word in name for word in FORBIDDEN):
        raise OSError("this suite never contacts " + name)
    return _getaddrinfo(host, *args, **kwargs)


def forbidden_lookups():
    return [name for name in hosts if any(word in name for word in FORBIDDEN)]


class Refuses(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_error(403)

    def log_message(self, *args):
        pass


def refuse_streams():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Refuses)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    look_up = music._ytdl_extract

    def sometimes_refused(query):
        info = look_up(query)
        if refusals:
            refusals.pop()
            info["url"] = "http://127.0.0.1:%d/videoplayback" % server.server_port
        return info

    music._ytdl_extract = sometimes_refused


def capture_packet(client, opus):
    sent.append((time.monotonic(), client, bytes(opus)))
    return b""


async def post_card(channel, content=None, *, embed=None, view=None):
    cards.append(SentMessage(content, embed, view))
    return cards[-1]


def fake_discord():
    socket.getaddrinfo, subprocess.Popen = guarded_getaddrinfo, TrackedPopen
    discord.voice_state.ExponentialBackoff = NoDelay
    discord.voice_state.DiscordVoiceWebSocket.from_connection_state = fake_voice_socket
    discord.VoiceClient._get_voice_packet = capture_packet
    discord.TextChannel.send = post_card


def main_checkout():
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            cwd=PROJ, capture_output=True, text=True).stdout.strip()
    return os.path.dirname(common) if common else PROJ


def piper_voice():
    beside_main = os.path.join(main_checkout(), os.path.relpath(speech.PIPER_MODEL, PROJ))
    for path in (os.getenv("PIPER_VOICE"), speech.PIPER_MODEL, beside_main):
        if path and speech.piper_install_problem(path) is None:
            return path
    return None


def chat_model():
    try:
        loaded = [m.model for m in ollama.ps().models]
        installed = [m.model for m in ollama.list().models]
    except (ConnectionError, OSError, ollama.ResponseError):
        return None, False
    wanted = os.getenv("OLLAMA_MODEL") or "qwen3.5:2b"
    if loaded:
        return loaded[0], True
    return (wanted if wanted in installed else next(iter(installed), None)), False


def reachable(host):
    try:
        socket.create_connection((host, 443), 5).close()
        return True
    except OSError:
        return False


def set_environment(**settings):
    for name in list(os.environ):
        if name.startswith("ELEVENLABS_") or name in ("GUILD_ID", "MUSIC_DIR", "WEB_SEARCH"):
            del os.environ[name]
    os.environ.update(DISCORD_TOKEN="dummy-not-a-real-token", TTS_ENGINE="piper", **settings)


def pcm(start, end=None):
    decoder = discord.opus.Decoder()
    return b"".join(decoder.decode(opus, fec=False) for _, _, opus in sent[start:end]
                    if not opus.startswith((b"OpusHead", b"OpusTags")))


def quiet_for(seconds):
    now = time.monotonic()
    recent = [i for i, frame in enumerate(sent) if frame[0] > now - seconds]
    return not recent or audioop.rms(pcm(recent[0]), 2) < SILENT


def audible_since(start):
    return len(sent) - start >= 25 and audioop.rms(pcm(max(start, len(sent) - 25)), 2) > AUDIBLE


def low_rate(*source, data=None):
    return subprocess.run(
        [music.find_ffmpeg() or "ffmpeg", "-v", "error", *source, "-ac", "1", "-ar", str(RATE),
         "-f", "s16le", "-"], input=data, capture_output=True, timeout=60, check=True).stdout


def low_rate_sent(start, end):
    return low_rate("-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "pipe:0", data=pcm(start, end))


def match(reference, clip):
    offset, _ = audioop.findfit(reference, clip)
    same = reference[2 * offset:2 * offset + len(clip)]
    loudness = audioop.findfactor(clip, same)
    rest = audioop.add(clip, audioop.mul(same, 2, -loudness), 2)
    return offset / RATE, loudness, audioop.rms(rest, 2) / max(1, audioop.rms(clip, 2))


def song_start(url, since, volume=1.0):
    end = len(sent)
    if end - since < 2 * FRAMES:
        return None
    clip = low_rate_sent(end - 2 * FRAMES, end)
    if audioop.rms(clip, 2) < SILENT:
        return None
    position, loudness, rest = match(references[url], clip)
    if rest > 0.5 or not near(loudness, volume, 0.15 * volume):
        return None
    return position - (end - 2 * FRAMES - since) / FRAMES


def voice_over_song(url, since, start):
    heard, second = low_rate_sent(since, len(sent)), 2 * RATE
    for at in range(0, len(heard) - second, second // 2):
        around = 2 * int(RATE * max(0, start + at / second - 0.1))
        clip = heard[at:at + second]
        _, loudness, rest = match(references[url][around:around + second + second // 5], clip)
        if rest > 0.5 and loudness > 0.3:
            return True
    return False


def load_reference(url):
    problem = None
    for _ in range(6):
        try:
            with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "format": "bestaudio"}) as ydl:
                stream = ydl.extract_info(url, download=False)["url"]
            references[url] = low_rate("-i", stream, "-t", "90")
            return
        except subprocess.SubprocessError as e:
            problem = e
        except yt_dlp.utils.YoutubeDLError as e:
            problem = e
            break
    check("%s can be fetched to compare with" % url, False, repr(problem))


async def wait(label, happened, seconds):
    deadline = time.monotonic() + seconds
    while True:
        got = await asyncio.to_thread(happened)
        if got is not None and got is not False:
            check(label, True)
            return got
        if time.monotonic() > deadline:
            check(label, False, "not within %d s" % seconds)
            raise GaveUp()
        await asyncio.sleep(0.05)


async def hear(label, url, since, volume=1.0):
    return await wait(label, lambda: song_start(url, since, volume), 25)


async def hear_her_over(url, since, start):
    await wait("...then Amy's voice over it", lambda: voice_over_song(url, since, start), 15)
    await hear("...then the song alone again, at full volume", url, since)


async def use(command, *args):
    interaction = Interaction(guild.get_member(LISTENER), guild, CHAT)
    await command.callback(interaction, *args)
    return text_of(None, interaction)


def player():
    return amy.music_manager.player_for(GUILD)


def queued_titles():
    return [track.title for track in player().queue]


def card():
    return text_of(None, SimpleNamespace(sent=cards[-1:]))


def near(got, expected, seconds):
    return abs(got - expected) <= seconds


async def join_again(can_speak):
    if can_speak:
        await wait("Amy's voice is ready", lambda: amy.speaker.ready, 40)
    if guild.voice_client is not None:
        await use(amy.slash_leave)
    since = len(sent)
    reply = await use(amy.slash_join)
    check("/join answers", "Joined" in reply, reply)
    if can_speak:
        await wait("...and Amy greets the call", lambda: audible_since(since), 10)


async def stop_song():
    if player().current is not None:
        await use(amy.slash_stop)
        await wait("/stop silences the last scenario's song", lambda: quiet_for(0.5), 20)


async def start_song(second=None):
    await stop_song()
    since = len(sent)
    await use(amy.slash_play, SONG)
    if second:
        await use(amy.slash_play, second)
    return since


async def restarted_mid_song(first_life):
    saved = amy.db.load_player_state(GUILD)
    since = len(sent)
    await amy.on_ready()
    check("the killed process had saved its queue", bool(saved), saved)
    if not saved:
        raise GaveUp()
    start = await hear("after the restart the same song is heard again", SONG, since)
    check("...from the saved position", near(start, saved["resume_position"], 1.5),
          (start, saved["resume_position"]))
    check("...which is where the killed process was", near(start, first_life["heard"], 3),
          (start, first_life["heard"]))
    shown = await use(amy.slash_queue)
    check("...with the next song still queued",
          SONG_TITLE in shown.split("Up next")[0] and SECOND_TITLE in shown.split("Up next")[-1], shown)


async def plays_queues_skips_and_goes_back(can_speak):
    await join_again(can_speak)
    since = len(sent)
    await use(amy.slash_play, "rick astley never gonna give you up")
    check("/play a search text posts the now-playing card",
          "Now playing" in card() and SONG_TITLE in card(), card())
    start = await hear("...and that song is heard", SONG, since)
    if can_speak:
        await hear_her_over(SONG, since, start)
    reply = await use(amy.slash_play, SECOND)
    check("/play while playing answers with the queue position",
          "Added to queue" in reply and SECOND_TITLE in reply and "Position\n1" in reply, reply)
    shown = await use(amy.slash_queue)
    check("/queue lists the playing song and the next one",
          SONG_TITLE in shown.split("Up next")[0] and SECOND_TITLE in shown.split("Up next")[-1], shown)
    since = len(sent)
    reply = await use(amy.slash_skip)
    check("/skip names the skipped song", "Skipped" in reply and SONG_TITLE in reply, reply)
    await hear("...and the second song is heard", SECOND, since)
    check("...and shown on the card", SECOND_TITLE in card(), card())
    since = len(sent)
    reply = await use(amy.slash_previous)
    check("/previous names the first song", "Going back to" in reply and SONG_TITLE in reply, reply)
    await hear("...and the first song is heard", SONG, since)
    check("...with the second one next", queued_titles() == [SECOND_TITLE], queued_titles())


async def opens_only_known_links(can_cloud):
    await hear("a YouTube link plays", SONG, await start_song())
    if can_cloud:
        reply = await use(amy.slash_play, CLOUD)
        check("a SoundCloud link is queued", CLOUD_TITLE in reply, reply)
        since = len(sent)
        await use(amy.slash_skip)
        await hear("...and heard", CLOUD, since)
    before = player().current
    reply = await use(amy.slash_play, "https://example.com/a.mp3")
    check("any other link is refused with the reason",
          "I couldn't open that link. Only public YouTube and SoundCloud links work." in reply, reply)
    check("...queues nothing", player().current is before and not player().queue, queued_titles())
    check("...and its site is never contacted", "example.com" not in hosts)


async def pauses_speaks_and_resumes(can_speak):
    since = await start_song()
    begun = await hear("the song is heard before the pause", SONG, since)
    await wait("...for six seconds", lambda: len(sent) - since > 6 * FRAMES, 10)
    reply, paused = await use(amy.slash_pause), len(sent)
    stopped_at = begun + (paused - since) / FRAMES
    check("/pause answers", "Paused" in reply, reply)
    if can_speak:
        await wait("Amy's voice confirms the pause", lambda: audible_since(paused + 5), 10)
    await wait("the music is silent while paused", lambda: quiet_for(1.5), 15)
    if can_speak:
        said = len(sent)
        reply = await use(amy.slash_say, "This is a short spoken test.")
        check("/say answers", "Saying it now" in reply, reply)
        await wait("/say is audible over the paused song", lambda: audible_since(said), 10)
        await wait("the music stays silent after she spoke", lambda: quiet_for(1.5), 15)
    resumed = len(sent)
    reply = await use(amy.slash_resume)
    check("/resume answers", "Resumed" in reply, reply)
    start = await hear("the song is heard again after /resume", SONG, resumed)
    check("...from where it was paused", near(start, stopped_at, 1), (start, stopped_at))
    since = len(sent)
    reply = await use(amy.slash_volume, 30)
    check("/volume answers", "Volume set to **30%**" in reply, reply)
    quieter = await hear("...and the playing song goes on at 30%", SONG, since, 0.3)
    reached = start + (since - resumed) / FRAMES
    check("...from where it was", near(quieter, reached, 2), (quieter, reached))
    await use(amy.slash_volume, 100)


async def looks_refused_streams_up_again():
    await stop_song()
    since, refusals[:] = len(sent), [SONG] * 3
    await use(amy.slash_play, SONG)
    await hear("a song is heard although its first two streams are refused", SONG, since)
    check("...after its own lookup and two more", not refusals, refusals)
    refusals[:] = [SONG]
    reply, since = await use(amy.slash_seek, "0:30"), len(sent)
    check("/seek answers", "Jumped" in reply, reply)
    start = await hear("...and /seek works although the first stream is refused", SONG, since)
    check("...at the right spot", near(start, 30, 1.5), start)
    await use(amy.slash_play, SECOND)
    await use(amy.slash_loop, amy.app_commands.Choice(name="track", value="track"))
    refusals[:] = [SECOND] * music.STREAM_LOOKUPS
    shown = len(cards)
    await use(amy.slash_skip)
    await wait("a song whose streams are all refused ends the music", lambda: (
        not refusals and player().current is None and not player().lock.locked()), 25)
    told = text_of(None, SimpleNamespace(sent=cards[shown:]))
    check("...and the channel is told which one",
          told.count("I couldn't play **%s**, so I skipped it." % SECOND_TITLE) == 1, told)
    await use(amy.slash_loop, amy.app_commands.Choice(name="off", value="off"))


async def play_until_a_drop(problems, volume=1.0, right_after_a_tick=False):
    since = await start_song(SECOND)
    client = guild.voice_client
    begun = await hear("the song is heard before voice drops", SONG, since, volume)
    await wait("...for six seconds", lambda: len(sent) - since > 6 * FRAMES, 10)
    if right_after_a_tick:
        due = amy.voice_watch_task.next_iteration
        await wait("...until the watch task has just looked",
                   lambda: amy.voice_watch_task.next_iteration != due, 10)
    socket_problems[:] = problems
    client.ws.drop(4006)
    await wait("...then voice drops", lambda: not client.is_connected(), 5)
    dropped = len(sent)
    return client, dropped, begun + (dropped - since) / FRAMES


async def survives_a_short_drop():
    refused = discord.ConnectionClosed(None, shard_id=None, code=4006)
    client, dropped, stopped_at = await play_until_a_drop([refused, refused])
    await wait("sound is sent again once voice is back", lambda: len(sent) > dropped + FRAMES, 25)
    sent_since, shown_at = len(sent) - dropped, player().position()
    start = await hear("...and it is the same song", SONG, dropped)
    check("...from where it was", near(start, stopped_at, 1), (start, stopped_at))
    check("...on the same connection", guild.voice_client is client and client.is_connected())
    check("...with the queue intact", queued_titles() == [SECOND_TITLE], queued_titles())
    heard_at = start + sent_since / FRAMES
    check("...and the position she shows and saves is the one that is heard",
          near(shown_at, heard_at, 1.5), (shown_at, heard_at))


async def survives_a_network_drop(gateway):
    since = await start_song(SECOND)
    client = guild.voice_client
    begun = await hear("the song is heard before the network drops", SONG, since)
    await wait("...for six seconds", lambda: len(sent) - since > 6 * FRAMES, 10)
    gateway.goes_silent()
    client.ws.drop(1006)
    await wait("...then everything drops", lambda: not client.is_connected(), 5)
    dropped = len(sent)
    stopped_at = begun + (dropped - since) / FRAMES
    await wait("...and what she asks Discord for gets no answer", lambda: gateway.vanished, 5)
    gateway.goes_down()
    await asyncio.sleep(OUTAGE)
    check("nothing is sent during %d s without a network" % OUTAGE, len(sent) == dropped)
    gateway.comes_back()
    await wait("voice is back within 5 seconds of the gateway", client.is_connected, 5)
    start = await hear("...with the same song", SONG, dropped)
    check("...from where it was", near(start, stopped_at, 1), (start, stopped_at))
    check("...on the same connection", guild.voice_client is client)
    check("...with the queue intact", queued_titles() == [SECOND_TITLE], queued_titles())


async def replaces_a_lost_connection():
    half = 0.5
    await use(amy.slash_volume, int(100 * half))
    limit, voice.RECONNECT_LIMIT = voice.RECONNECT_LIMIT, 1
    try:
        client, dropped, stopped_at = await play_until_a_drop([HANGS], half, right_after_a_tick=True)
        await wait("Amy replaces the lost connection", lambda: (
            guild.voice_client not in (None, client) and guild.voice_client.is_connected()), 20)
    finally:
        voice.RECONNECT_LIMIT = limit
    start = await hear("the same song goes on", SONG, dropped, half)
    check("...from where it was", near(start, stopped_at, 1.5), (start, stopped_at))
    check("...only on the new connection",
          {sender for _, sender, _ in sent[dropped:]} == {guild.voice_client})
    check("...with the queue intact", queued_titles() == [SECOND_TITLE], queued_titles())
    await use(amy.slash_volume, 100)


async def keeps_the_volume_set_before_joining():
    await use(amy.slash_leave)
    reply = await use(amy.slash_volume, 40)
    check("/volume answers while Amy is in no channel", "Volume set to **40%**" in reply, reply)
    since = len(sent)
    await use(amy.slash_play, SONG)
    await hear("...and the song that brings her in is heard at 40%", SONG, since, 0.4)
    await use(amy.slash_volume, 100)


async def first_song_survives_her_voice():
    await use(amy.slash_leave)
    since = len(sent)
    await use(amy.slash_play, SONG)
    start = await hear("the song is heard when /play itself brings Amy in", SONG, since)
    await hear_her_over(SONG, since, start)


async def answers_a_chat_message():
    amy.STREAM_EDIT_INTERVAL = 0
    question, replies = "What is 2 + 2? Answer in one short sentence.", []

    async def reply(content):
        replies.append(SentMessage(content))
        return replies[-1]

    await amy.on_message(SimpleNamespace(
        id=1, author=guild.get_member(LISTENER), guild=guild, channel=guild.get_channel(CHAT),
        content="<@1> " + question, mentions=[], raw_mentions=[1], raw_role_mentions=[],
        reference=None, is_system=lambda: False, reply=reply))
    check("one message gets one reply", len(replies) == 1, len(replies))
    shown, steps = replies[0].content, [content for content, _ in replies[0].edits]
    check("...that answers it (%s)" % amy.model_manager.current, "4" in shown or "four" in shown.lower(),
          shown)
    check("...and grew on screen while it was written",
          any(0 < len(step.rstrip(" ▌")) < len(shown) and shown.startswith(step.rstrip(" ▌"))
              for step in steps), steps[:5])
    stored = [(m["role"], m["content"]) for m in amy.db.get_messages(GUILD, CHAT, limit=10)]
    check("the question and the reply are stored in the history",
          stored == [("user", question), ("assistant", shown)], stored)


async def run(name, scenario):
    print("=== %s ===" % name)
    started = time.monotonic()
    try:
        await asyncio.wait_for(scenario, 120)
    except GaveUp:
        pass
    except Exception as e:      # boundary: one broken scenario must not hide the others
        check("scenario %s runs to its end" % name, False, repr(e))
    print("        %.0f s" % (time.monotonic() - started))


async def nothing(*_args, **_kwargs):
    return []


async def start_bot():
    global amy
    amy = load_bot(real_voice=True)
    amy.bot.change_presence = amy.tree.sync = nothing


async def first_life():
    global guild
    await start_bot()
    amy.snapshot_queues_task.change_interval(seconds=1)
    with gateway_bot(amy, owner_id=LISTENER, permissions=VOICE_CAN.value) as (guild, gateway):
        gateway.moves(LISTENER, ROOM)
        await amy.on_ready()
        await use(amy.slash_play, SONG)
        await use(amy.slash_play, SECOND)
        await wait("the first process plays for nine seconds", lambda: len(sent) > 9 * FRAMES, 40)
        print(FIRST_LIFE + json.dumps({
            "heard": len(sent) / FRAMES, "forbidden": forbidden_lookups(),
            "pids": [os.getpid(), *(p.pid for p in processes)]}), flush=True)
        await asyncio.sleep(60)


def is_running(pid):
    listed = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
                            capture_output=True, text=True).stdout.lower()
    return "python" in listed or "ffmpeg" in listed


def live_and_get_killed():
    process = subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), FIRST_LIFE], stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
        env=dict(os.environ, TTS="off", OLLAMA_HOST="http://127.0.0.1:9"))
    too_long = threading.Timer(90, process.kill)
    too_long.start()
    output, state = [], None
    for line in process.stdout:
        output.append(line)
        if line.startswith(FIRST_LIFE):
            state = json.loads(line[len(FIRST_LIFE):])
            break
    process.kill()
    process.wait()
    process.stdout.close()
    too_long.cancel()
    check("a first process plays, then is killed mid-song", state is not None, "".join(output)[-160:])
    return state


async def scenarios(can_play, can_speak, can_chat):
    global guild
    life = None
    if can_play:
        life, *_ = await asyncio.gather(asyncio.to_thread(live_and_get_killed),
                                        *(asyncio.to_thread(load_reference, url) for url in can_play))
    await start_bot()
    refuse_streams()
    with gateway_bot(amy, owner_id=LISTENER, permissions=VOICE_CAN.value) as (guild, gateway):
        gateway.moves(LISTENER, ROOM)
        try:
            if can_play:
                await run("5 restart", restarted_mid_song(life or {"heard": -1}))
                await run("2 music", plays_queues_skips_and_goes_back(can_speak))
                await run("3 links", opens_only_known_links(CLOUD in can_play))
                await run("4 pause", pauses_speaks_and_resumes(can_speak))
                await run("7 refused streams", looks_refused_streams_up_again())
                await run("6a short voice drop", survives_a_short_drop())
                await run("6c network drop", survives_a_network_drop(gateway))
                await run("6b lost voice", replaces_a_lost_connection())
                await run("2 music, volume set before joining", keeps_the_volume_set_before_joining())
                if can_speak:
                    await run("2 music, joining by /play", first_song_survives_her_voice())
        finally:
            await voice.leave_voice(guild, amy.voice_manager, on_cleanup=amy.cleanup_guild_music)
        if can_chat:
            await run("1 chat", answers_a_chat_message())
        for loop in (amy.prune_old_messages_task, amy.snapshot_queues_task, amy.voice_watch_task):
            loop.cancel()
    print("=== safety ===")
    check("speech used Piper", isinstance(amy.speaker.engine, speech.PiperEngine))
    life = life or {"pids": [], "forbidden": []}
    tried = life["forbidden"] + forbidden_lookups()
    check("nothing tried to reach ElevenLabs or Discord, in either process", not tried, tried)
    amy.speaker.close()
    deadline = time.monotonic() + 5
    while (any(p.poll() is None for p in processes)
           or any(is_running(pid) for pid in life["pids"])):
        if time.monotonic() > deadline:
            break
        await asyncio.sleep(0.2)
    left = [p.args for p in processes if p.poll() is None]
    left += [pid for pid in life["pids"] if is_running(pid)]
    check("no FFmpeg, Piper or Python process is left behind", not left, left)


def refuses_elevenlabs():
    try:
        elevenlabs_tts.urllib_post(elevenlabs_tts.API_HOST + "/v1/none", {}, b"", 5)
    except OSError as e:
        return "never contacts" in str(e) and forbidden_lookups() == ["api.elevenlabs.io"]
    return False


def main():
    voice_file, (model, loaded) = piper_voice(), chat_model()
    youtube, cloud = reachable("www.youtube.com"), reachable("soundcloud.com")
    play = music.find_ffmpeg() is not None and youtube
    for ready, what in (
            (model, "1 chat (no Ollama model)"),
            (play, "2-7 music (no FFmpeg)" if youtube else "2-7 music (YouTube unreachable)"),
            (cloud or not play, "3 SoundCloud link (unreachable)"),
            (voice_file or not play, "2 and 4 with Amy speaking (no Piper voice)")):
        if not ready:
            not_tested.append(what)
    set_environment(TTS="on", OLLAMA_MODEL=model or "none", OLLAMA_KEEP_ALIVE="30m" if loaded else "1m",
                    **({"PIPER_VOICE": voice_file} if voice_file else {}))
    isolate_db()
    if model or play:
        check("an ElevenLabs request is stopped before it leaves", refuses_elevenlabs())
        hosts.clear()
        try:
            asyncio.run(scenarios(play and [SONG, SECOND] + [CLOUD] * cloud, voice_file, model))
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
    if not_tested and not fails:
        print("SKIP, not tested: " + "; ".join(not_tested))
        sys.exit(77)
    finish("ALL 7 SCENARIOS PASSED")


fake_discord()
if sys.argv[1:] == [FIRST_LIFE]:
    asyncio.run(first_life())
else:
    main()
