"""
/filter: the preset table, how a filter changes the FFmpeg source (and refuses the opus
passthrough), position in TRACK seconds under a speed-changing filter, the command (restart at
the current position, idle, show, permissions, reset on leave) and the player-card field.
"""
import asyncio
import io
import os
import sys
import threading

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import discord
from discord import app_commands

from _fakes import (Guild, Interaction, Member, RealVoiceChannel, SentMessage, VoiceClient,
                    load_bot, seed_queue, text_of)
from _check import check, finish

amy = load_bot()
music, ui, voicelines = amy.music, amy.ui, amy.voicelines

OWNER, USER = 42, 99
CH = RealVoiceChannel(10, "Chung")

# ---- preset table --------------------------------------------------------------------------
print("=== presets ===")
check("the four presets", list(music.FILTER_PRESETS) == ["off", "bass boost", "nightcore", "slowed"],
      list(music.FILTER_PRESETS))
check("off has no chain and rate 1", music.filter_chain("off") == "" and music.filter_rate("off") == 1.0)
for name in ("bass boost", "nightcore", "slowed"):
    check("%s has a chain" % name, music.filter_chain(name) != "")
check("rates: bass 1.0, nightcore 1.25, slowed 0.8",
      (music.filter_rate("bass boost"), music.filter_rate("nightcore"), music.filter_rate("slowed"))
      == (1.0, 1.25, 0.8))
check("nightcore resamples to 48k, asetrate 60000, back to 48k",
      music.filter_chain("nightcore") == "aresample=48000,asetrate=60000,aresample=48000")
check("slowed uses asetrate 38400", "asetrate=38400" in music.filter_chain("slowed"))
check("bass boost ends in a limiter (the boost can't clip)",
      "bass=" in music.filter_chain("bass boost") and "alimiter" in music.filter_chain("bass boost"))
check("unknown names mean off", music.filter_chain("???") == "" and music.filter_rate("???") == 1.0)
check("normalise_filter: case and spacing",
      music.normalise_filter("  Bass   BOOST ") == "bass boost" and music.normalise_filter("echo") is None
      and music.normalise_filter(None) is None)

# ---- source building -----------------------------------------------------------------------
print()
print("=== build_source ===")
check("no filter: options are just -vn", music.source_options("off") == "-vn")
check("filter: -af chain follows", music.source_options("nightcore") == "-vn -af " + music.filter_chain("nightcore"))

calls = []


class FakePCM(discord.AudioSource):
    def __init__(self, source, **kw):
        calls.append(("pcm", kw))

    def read(self):
        return b""


class FakeOpus(discord.AudioSource):
    def __init__(self, source, **kw):
        calls.append(("opus", kw))

    def is_opus(self):
        return True

    def read(self):
        return b""


_real_pcm, _real_opus = discord.FFmpegPCMAudio, discord.FFmpegOpusAudio
_real_probe, music.probe_codec = music.probe_codec, lambda source, executable: ("opus", 128)
discord.FFmpegPCMAudio, discord.FFmpegOpusAudio = FakePCM, FakeOpus   # type: ignore[misc,assignment]
try:
    src = asyncio.run(music.build_source("https://x/y", 1.0, "ffmpeg", 0.0))
    check("full volume, no filter: opus passthrough", calls[-1][0] == "opus", calls)
    check("...with plain options", calls[-1][1]["options"] == "-vn", calls[-1])
    asyncio.run(music.build_source("https://x/y", 1.0, "ffmpeg", 30.0))
    check("...and from 30 s, the packets FFmpeg copies from before that point are dropped",
          calls[-1][0] == "opus" and calls[-1][1]["options"] == "-vn -copypriorss 0", calls[-1])
    asyncio.run(music.build_source("https://x/y", 0.5, "ffmpeg", 30.0))
    check("...which a decoded source does not need", calls[-1][1]["options"] == "-vn", calls[-1])
    src = asyncio.run(music.build_source("https://x/y", 1.0, "ffmpeg", 30.0, "nightcore"))
    check("full volume WITH a filter: no passthrough (PCM)", calls[-1][0] == "pcm", calls)
    check("...carrying the -af chain", calls[-1][1]["options"].endswith("-af " + music.filter_chain("nightcore")),
          calls[-1])
    check("...and -ss in track time before the input", "-ss 30.000" in calls[-1][1]["before_options"], calls[-1])
    check("...wrapped for /volume", isinstance(src, discord.PCMVolumeTransformer))
    src = asyncio.run(music.build_source("https://x/y", 0.5, "ffmpeg", 0.0, "bass boost"))
    check("below full volume the chain is there too", "alimiter" in calls[-1][1]["options"], calls[-1])
    src = asyncio.run(music.build_source("/music/a.mp3", 1.0, "ffmpeg", 0.0, "slowed"))
    check("a local file is filtered too", calls[-1][0] == "pcm" and "asetrate=38400" in calls[-1][1]["options"], calls[-1])
finally:
    discord.FFmpegPCMAudio, discord.FFmpegOpusAudio = _real_pcm, _real_opus   # type: ignore[misc]
    music.probe_codec = _real_probe

# ---- time maths ----------------------------------------------------------------------------
print()
print("=== position is TRACK seconds ===")
check("rate 1: unchanged", music.elapsed_seconds(100.0, None, 45.0, 130.0) == 75.0)
check("nightcore: 8 wall seconds = 10 track seconds",
      abs(music.elapsed_seconds(100.0, None, 0.0, 108.0, 1.25) - 10.0) < 1e-9)
check("slowed: 10 wall seconds = 8 track seconds",
      abs(music.elapsed_seconds(100.0, None, 0.0, 110.0, 0.8) - 8.0) < 1e-9)
check("the seek offset is track time, not scaled",
      abs(music.elapsed_seconds(100.0, None, 60.0, 108.0, 1.25) - 70.0) < 1e-9)
check("paused clock still freezes under a rate",
      abs(music.elapsed_seconds(100.0, 104.0, 0.0, 999.0, 1.25) - 5.0) < 1e-9)

pl = music.GuildPlayer(1)
check("rate is a read-only property of the active filter",
      isinstance(music.GuildPlayer.rate, property) and music.GuildPlayer.rate.fset is None and pl.rate == 1.0)
pl.active_filter = "slowed"
check("rate follows active_filter (slowed 0.8)", pl.rate == 0.8, pl.rate)
pl.filter_name = "nightcore"
check("...and ignores the stored preset", pl.rate == 0.8, pl.rate)
pl.active_filter = "nightcore"
pl.mark_started(100.0, now=1000.0)
check("mark_started no longer takes a rate", "rate" not in music.GuildPlayer.mark_started.__code__.co_varnames)
check("player.position scales by the active rate", abs(pl.position(now=1008.0) - 110.0) < 1e-9, pl.position(now=1008.0))
pl.mark_paused(now=1008.0)
pl.mark_resumed(now=1100.0)
check("a pause adds nothing under a rate", abs(pl.position(now=1100.0) - 110.0) < 1e-9, pl.position(now=1100.0))
check("...and it runs on at the rate after resuming", abs(pl.position(now=1108.0) - 120.0) < 1e-9)
pl.mark_voice_lost(1108.0)
pl.mark_voice_back(1138.0)
check("a voice drop adds nothing under a rate", abs(pl.position(now=1138.0) - 120.0) < 1e-9, pl.position(now=1138.0))
check("...and it runs on at the rate once she is back", abs(pl.position(now=1146.0) - 130.0) < 1e-9)
pl.mark_stopped()
check("stopped: position 0 and rate back to 1", pl.position(now=5000.0) == 0.0 and pl.rate == 1.0)
pl.mark_started(0.0, now=0.0)
check("no active filter: rate 1", pl.rate == 1.0 and pl.position(now=10.0) == 10.0)

print("-- starting a source sets the clock rate of the filter it was built with --")


class _Src(discord.AudioSource):
    def read(self):
        return b"sound"


class _VC:
    def __init__(self):
        self.source = None

    def is_connected(self):
        return True

    def play(self, source, after=None):
        self.source = source

    def stop(self):
        pass

    def is_playing(self):
        return self.source is not None

    def is_paused(self):
        return False


built = []
_rb, _rr = music.build_source, music.resolve_stream_url


async def _fake_build(url, volume, ffmpeg, start_at=0.0, filter_name="off"):
    built.append((start_at, filter_name))
    return _Src()


async def _fake_resolve(track):
    return "https://stream/x"


music.build_source, music.resolve_stream_url = _fake_build, _fake_resolve
try:
    song = music.Track(title="S", query="https://youtu.be/abcdefghijk", duration=300, requested_by="u")
    pl = music.GuildPlayer(2)
    pl.filter_name = "nightcore"
    asyncio.run(music.restart_at(_VC(), pl, song, lambda e: None, 90.0))
    check("restart_at builds with the filter and runs the clock at its rate",
          built[-1] == (90.0, "nightcore") and pl.rate == 1.25 and pl.seek_offset == 90.0, (built, pl.rate))
    pl = music.GuildPlayer(3)
    pl.filter_name = "slowed"
    asyncio.run(music.play_track(_VC(), pl, song, lambda e: None, 10.0))
    check("play_track too", built[-1] == (10.0, "slowed") and pl.rate == 0.8, (built, pl.rate))
    pl = music.GuildPlayer(4)
    asyncio.run(music.play_track(_VC(), pl, song, lambda e: None))
    check("no filter: rate 1", pl.rate == 1.0 and built[-1][1] == "off")
    pl = music.GuildPlayer(5)
    check("a new player has no active filter", pl.active_filter == "off")
    asyncio.run(music.play_track(_VC(), pl, music.Track(title="S", query="https://youtu.be/abcdefghijk",
                                                        duration=300, requested_by="u"), lambda e: None))
    pl.filter_name = "nightcore"
    check("changing the stored filter does not touch the playing source's",
          pl.active_filter == "off" and pl.rate == 1.0)
    pl.filter_name = "slowed"
    asyncio.run(music.restart_at(_VC(), pl, music.Track(title="S", query="https://youtu.be/abcdefghijk",
                                                        duration=300, requested_by="u"), lambda e: None, 5.0))
    check("_start records the filter the source was built with", pl.active_filter == "slowed")
    pl.mark_stopped()
    check("stopped: active filter off", pl.active_filter == "off")

finally:
    music.build_source, music.resolve_stream_url = _rb, _rr

print("-- end timestamp, wall time = remaining / rate --")
check("rate 1 as before", music.end_timestamp(63, 260, 1000.0) == 1197)
check("nightcore: 100 track s left ends in 80 wall s", music.end_timestamp(160, 260, 1000.0, 1.25) == 1080)
check("slowed: 80 track s left ends in 100 wall s", music.end_timestamp(180, 260, 1000.0, 0.8) == 1100)
check("still None at/after the end", music.end_timestamp(260, 260, 1000.0, 1.25) is None)

print("-- autoplay's played-enough uses the position (track seconds) --")
pl.active_filter = "nightcore"
pl.mark_started(0.0, now=0.0)
check("8 wall seconds of nightcore = 10 track seconds = played enough",
      music.played_enough(pl.position(now=8.0), 200))

# ---- the card ------------------------------------------------------------------------------
print()
print("=== player card ===")
trk = music.Track(title="Song", query="https://youtu.be/abcdefghijk", duration=260, requested_by="userA")


def fields(**kw):
    return {f.name: f.value for f in ui.now_playing_embed(trk, **kw).fields}


check("no Filter field when off", "Filter" not in fields(elapsed=10, now=1000.0))
check("Filter field names the preset", fields(elapsed=10, now=1000.0, filter_name="nightcore").get("Filter") == "nightcore")
check("no Filter field on the finished card", "Filter" not in fields(stopped=True, filter_name="nightcore"))
check("Ends is scaled by the rate (250 s left at 1.25 = 200 s)",
      "<t:1200:R>" in fields(elapsed=10, now=1000.0, filter_name="nightcore")["Position"],
      fields(elapsed=10, now=1000.0, filter_name="nightcore"))

print("-- the card shows what the source REALLY plays, not what is stored for the next one --")
import re as _re
import time as _time
_p = seed_queue(amy, 9100, [], current="playing")
_p.current = music.Track(title="Long song", query="https://youtu.be/long", duration=600, requested_by="u")
_ctx_it = Interaction(Member(USER, CH, name="userA"),
                      Guild(OWNER, Member(USER, CH, name="userA"), VoiceClient(CH), guild_id=9100))


def card_text(player):
    r = asyncio.run(amy.music_nowplaying(amy.MusicContext.build(_ctx_it, _ctx_it.guild)))
    return text_of(r)


_p.mark_started(0.0, now=_time.monotonic() - 40.0)         # 40 s in, source built unfiltered
_p.filter_name = "nightcore"                               # stored for the NEXT source only
_txt = card_text(_p)
_end = int(_re.search(r"<t:(\d+):R>", _txt).group(1))
check("stored nightcore, source at rate 1: Ends uses 1.0 (560 s left)",
      abs(_end - (_time.time() + 560)) <= 3, (_end - _time.time()))
check("...and no Filter field is shown", "Filter" not in _txt, _txt)
_p.active_filter = "nightcore"
_p.mark_started(0.0, now=_time.monotonic() - 40.0)
_txt = card_text(_p)
_end = int(_re.search(r"<t:(\d+):R>", _txt).group(1))
check("source really at nightcore: Ends uses 1.25 and the field says so",
      abs(_end - (_time.time() + 550 / 1.25)) <= 3 and "nightcore" in _txt, _txt)

print("-- every live-card path (ui.player_card) reads the PLAYING source, behaviourally --")
_p.filter_name = "slowed"                      # stored for the next song: must not show anywhere


def _card_ok(embed, where):
    f = {x.name: x.value for x in embed.fields}
    end = int(_re.search(r"<t:(\d+):R>", f["Position"]).group(1))
    check("%s: Filter field is the playing source's (nightcore, not the stored slowed)"
          % where, f.get("Filter") == "nightcore", f)
    check("%s: Ends uses the playing source's rate (550 s left at 1.25)" % where,
          abs(end - (_time.time() + 550 / 1.25)) <= 3, end - _time.time())


_card_ok(ui.player_card(_p, False), "ui.player_card")
try:
    ui.player_card(music.GuildPlayer(1))
    _no_track_raises = False
except ValueError:
    _no_track_raises = True
check("player_card without a track is an error, not a bogus card", _no_track_raises)


class _Chan(discord.TextChannel):             # passes isinstance(channel, TextChannel) offline
    def __init__(self):
        self.sent = []

    async def send(self, content=None, *, embed=None, view=None, **kw):
        self.sent.append(embed)
        return None


class _VoiceChat(discord.VoiceChannel):
    __init__, send = _Chan.__init__, _Chan.send


class _ThreadChat(discord.Thread):
    __init__, send = _Chan.__init__, _Chan.send


_chan, _real_gc = _Chan(), amy.bot.get_channel
amy.bot.get_channel = lambda cid: _chan
_p.text_channel_id = 555
_p.now_playing_msg = None
try:
    asyncio.run(amy.refresh_now_playing(_ctx_it.guild))
    _card_ok(_chan.sent[-1], "refresh_now_playing (new message)")
    for _kind in (_VoiceChat, _ThreadChat):
        _where, _p.now_playing_msg = _kind(), None
        amy.bot.get_channel = lambda cid: _where
        asyncio.run(amy.refresh_now_playing(_ctx_it.guild))
        check("the card is posted in a %s too" % _kind.__base__.__name__, len(_where.sent) == 1, _where.sent)
    amy.bot.get_channel = lambda cid: _chan
    _msg = SentMessage()
    _p.now_playing_msg = _msg
    asyncio.run(amy.refresh_now_playing(_ctx_it.guild))
    _card_ok(_msg.embed, "refresh_now_playing (edit in place)")

    async def _unreachable(*_args, **_kwargs):
        raise OSError("Cannot connect to host discord.com:443")

    _msg.edit = _unreachable
    asyncio.run(amy.refresh_now_playing(_ctx_it.guild))
    check("a card that can't be updated without a network is kept for later",
          amy.music_manager.player_for(_ctx_it.guild.id).now_playing_msg is _msg)
    _real_send, _chan.send = _chan.send, _unreachable
    amy.music_manager.player_for(_ctx_it.guild.id).now_playing_msg = None
    asyncio.run(amy.refresh_now_playing(_ctx_it.guild))
    _chan.send = _real_send

    _it_btn = Interaction(Member(USER, CH, name="userA"), _ctx_it.guild)
    _ctx_it.guild.voice_client._paused = True              # paused, so the button resumes
    _p.mark_paused()
    asyncio.run(amy.PlayerControls().pause_button.callback(_it_btn))
    _card_ok(_it_btn.sent[-1].embed, "the pause/resume button")
finally:
    amy.bot.get_channel = _real_gc
_txt = card_text(_p)
check("/nowplaying: the same card", "nightcore" in _txt and "slowed" not in _txt, _txt)

# ---- voice lines ---------------------------------------------------------------------------
print()
print("=== spoken confirmations ===")
check("filter lines are calm and name the preset",
      all("!" not in l and "{name}" in l for l in voicelines.LINES["filter"]), voicelines.LINES["filter"])
check("filter_off lines are calm", all("!" not in l for l in voicelines.LINES["filter_off"]))
check("filter_later lines are calm, name the preset and say 'next song'",
      all("!" not in l and "{name}" in l and "next song" in l for l in voicelines.LINES["filter_later"]),
      voicelines.LINES["filter_later"])
check("filter_off_later lines are calm and don't claim the music changed now",
      all("!" not in l and "next song" in l for l in voicelines.LINES["filter_off_later"]),
      voicelines.LINES["filter_off_later"])

# ---- /filter -------------------------------------------------------------------------------
print()
print("=== /filter ===")
cmd = amy.tree.get_command("filter")
check("registered, guild-only, four choices", cmd is not None and cmd.guild_only
      and [c.value for c in cmd.parameters[0].choices] == list(music.FILTER_PRESETS))
check("/filter defers before the restart", "response.defer(" in __import__("inspect").getsource(cmd.callback))

restarts, said, refreshed = [], [], []
_real = (music.restart_at, amy.announce, amy.refresh_now_playing)


async def fake_restart(vc, player, track, after, position, catch_up=False):
    restarts.append((track.title, position, player.filter_name, player.lock.locked()))
    return True


async def fake_refresh(guild, stopped=False, paused=False):
    refreshed.append(paused)


def world(gid, who=USER, playing=True):
    amy.voice_cmd_store.clear()
    member = Member(who, CH, name="userA")
    vc = VoiceClient(CH)
    guild = Guild(OWNER, member, vc, guild_id=gid)
    p = seed_queue(amy, gid, ["next"], current="playing" if playing else None)
    if playing:
        p.current = music.Track(title="Long song", query="https://youtu.be/long", duration=600,
                                requested_by="userA")
        p.mark_started(0.0, now=music.time.monotonic() - 40.0)     # 40 s in, no filter yet
    return p, Interaction(member, guild), vc


def slash(it, name=None):
    amy.voice_cmd_store.clear()
    asyncio.run(cmd.callback(it, None if name is None else app_commands.Choice(name=name, value=name)))
    return text_of(None, it)


music.restart_at = fake_restart
amy.announce = lambda guild, event, title=None, **v: said.append((event, v))
amy.refresh_now_playing = fake_refresh
try:
    p, it, vc = world(9001)
    out = slash(it)
    check("no argument shows the current filter (off)", "**off**" in out and not restarts, out)

    out = slash(it, "nightcore")
    check("while playing: the song restarts once", len(restarts) == 1, restarts)
    check("...at the current TRACK position (~40 s)", abs(restarts[0][1] - 40.0) < 1.0, restarts)
    check("...with the new filter already set, under the player lock",
          restarts[0][2] == "nightcore" and restarts[0][3] is True, restarts)
    check("...and the player keeps it", p.filter_name == "nightcore")
    check("...spoken as a filter line (not Up next)", said == [("filter", {"name": "nightcore"})], said)
    check("...the card is refreshed", refreshed == [False], refreshed)
    check("...the reply names it", "nightcore" in out, out)

    out = slash(it)
    check("shows the active filter", "**nightcore**" in out, out)
    n = len(restarts)
    out = slash(it, "nightcore")
    check("choosing the same one again restarts nothing", len(restarts) == n, restarts)

    out = slash(it, "off")
    check("off restarts again, announced as filter_off",
          len(restarts) == n + 1 and p.filter_name == "off" and said[-1][0] == "filter_off", (restarts, said))

    # position mapping while a speed filter runs: 8 wall s at 1.25 = 10 track s past the start
    p.active_filter = "nightcore"
    p.mark_started(100.0, now=music.time.monotonic() - 8.0)
    slash(it, "slowed")
    check("a running nightcore song restarts at its TRACK position (~110 s)",
          abs(restarts[-1][1] - 110.0) < 1.0, restarts[-1])

    # a /stop during the restart's resolve (restart_at returns False): the filter is NOT changed
    async def stopped_restart(*a, **k):
        return False
    music.restart_at = stopped_restart
    p.filter_name = "off"
    out = slash(it, "nightcore")
    check("restart_at False: the filter reverts, matching the reply",
          p.filter_name == "off" and "didn't change" in out, (p.filter_name, out))
    music.restart_at = fake_restart

    # a failed restart keeps the old filter and says the song is still playing
    async def failing(*a, **k):
        raise RuntimeError("yt-dlp hiccup")
    music.restart_at = failing
    p.filter_name = "off"
    out = slash(it, "bass boost")
    check("a failed restart leaves the filter unchanged", p.filter_name == "off", p.filter_name)
    check("...and says the song is still playing", "still playing" in out, out)
    music.restart_at = fake_restart

    # idle: stored for the next song, nothing restarted
    restarts.clear(); said.clear()
    p, it, vc = world(9002, playing=False)
    out = slash(it, "slowed")
    check("idle: stored, no restart", p.filter_name == "slowed" and not restarts, (p.filter_name, restarts))
    check("...told it applies from the next song", "next song" in out, out)
    check("...and said as 'later', not as a change to the music (finding 4)",
          said == [("filter_later", {"name": "slowed"})], said)
    out = slash(it, "off")
    check("idle + off: the 'off later' line", said[-1] == ("filter_off_later", {"name": "off"}), said)
    said.clear()

    # finding 2: a playing track with a non-http query (can't be rebuilt): stored, not an error
    p, it, vc = world(9006)
    p.current = music.Track(title="Odd", query="not a url", duration=100, requested_by="userA")
    p.current.is_local = False
    restarts.clear(); said.clear()
    out = slash(it, "nightcore")
    check("non-http track: the preset is stored, no restart", p.filter_name == "nightcore" and not restarts,
          (p.filter_name, restarts))
    check("...replied as 'applies from the next song', not an error", "next song" in out
          and "couldn't" not in out.lower(), out)
    check("...and spoken as 'later'", said == [("filter_later", {"name": "nightcore"})], said)

    # finding 1: two identical /filter at once -> one restart, one announce
    restarts.clear(); said.clear()
    p, it, vc = world(9007)

    async def two_at_once():
        await p.lock.acquire()
        ctx = amy.MusicContext.build(it, it.guild)
        t1 = asyncio.ensure_future(amy.music_filter(ctx, "nightcore"))
        t2 = asyncio.ensure_future(amy.music_filter(ctx, "nightcore"))
        await asyncio.sleep(0.05)           # both pass the cheap check and queue on the lock
        p.lock.release()
        return text_of(await t1), text_of(await t2)

    o1, o2 = asyncio.run(two_at_once())
    check("concurrent identical /filter: exactly one restart", len(restarts) == 1, restarts)
    check("...and one announce", [s[0] for s in said] == ["filter"], said)
    check("...the loser just shows the status", "nightcore" in o1 and "nightcore" in o2, (o1, o2))

    # finding 3: restart_at can fail AFTER vc.stop() - the message must not claim "still playing"
    async def fails_after_stop(vc_, player, track, after, position, catch_up=False):
        vc_.stop()
        raise RuntimeError("ffmpeg gone")
    music.restart_at = fails_after_stop
    p, it, vc = world(9008)
    out = slash(it, "nightcore")
    check("filter: failure after stop says the song goes on from there, not 'still playing'",
          "where it broke off" in out and "still playing" not in out, out)
    check("...and the preset is put back", p.filter_name == "off", p.filter_name)
    p, it, vc = world(9020)
    p.current.duration = 41
    out = slash(it, "nightcore")
    check("...or that it stopped, when the song was as good as over",
          "stopped playing" in out and "still playing" not in out, out)
    music.restart_at = fake_restart

    # a /filter while an advance is LOADING the next song (lock held, nothing audible yet): it
    # must wait, and once the track is up restart it - the track captured the old filter.
    restarts.clear(); said.clear()
    p, it, vc = world(9005, playing=False)
    song = music.Track(title="Loading song", query="https://youtu.be/loadingsong", duration=300,
                       requested_by="userA")

    async def during_load():
        await p.lock.acquire()               # advance_playback is resolving the next track
        task = asyncio.ensure_future(
            amy.music_filter(amy.MusicContext.build(it, it.guild), "nightcore"))
        await asyncio.sleep(0.05)
        waited = not task.done() and p.filter_name == "off"
        p.current = song                     # the track started (built unfiltered)
        p.mark_started(0.0, now=music.time.monotonic() - 3.0)
        p.lock.release()
        return waited, text_of(await task)

    waited, out = asyncio.run(during_load())
    check("locked, nothing active: /filter waits for the load", waited)
    check("...then restarts the track that started", len(restarts) == 1 and restarts[0][0] == "Loading song"
          and p.filter_name == "nightcore", (restarts, p.filter_name))
    check("...and does not claim 'next song'", "next song" not in out, out)

    # /stop keeps it; leaving (reset) clears it
    p.filter_name = "bass boost"
    p.stop_all()
    check("/stop keeps the filter", p.filter_name == "bass boost")
    p.reset()
    check("leaving (reset) turns it off", p.filter_name == "off")

    # permissions: same gate as /loop
    restarts.clear()
    p, it, vc = world(9003)
    stranger = Member(77, None, name="stranger")
    it2 = Interaction(stranger, it.guild)
    out = slash(it2, "nightcore")
    check("someone outside Amy's channel can't change it", p.filter_name == "off" and not restarts
          and "voice channel" in out, out)
    out = slash(Interaction(stranger, it.guild))
    check("...but can read it", "**off**" in out, out)
    unconnected = Guild(OWNER, Member(USER, CH, name="userA"), None, guild_id=9004)
    out = slash(Interaction(Member(USER, CH, name="userA"), unconnected), "nightcore")
    check("not connected: refused", "not in a voice channel" in out, out)
    out = text_of(asyncio.run(amy.music_filter(amy.MusicContext.build(it, it.guild), "echo")))
    check("an unknown preset is rejected by the handler", "don't know" in out, out)
finally:
    music.restart_at, amy.announce, amy.refresh_now_playing = _real

# ---- a rebuild keeps the place that is heard ------------------------------------------------
print()
print("=== the place is kept while the new source loads ===")
LOAD = 3.0


class Loaded(discord.AudioSource):
    def __init__(self, frames=10_000, exit_code=0, at_read=None):
        self.frames, self.reads, self.cleaned = frames, 0, False
        self.at_read, self.threads = at_read, set()
        self._process = type("P", (), {"wait": lambda self, timeout=None: exit_code})()

    def read(self):
        self.reads += 1
        self.threads.add(threading.current_thread())
        if self.at_read is not None:
            self.at_read(self)
        return b"x" if self.reads <= self.frames else b""

    def is_opus(self):
        return True

    def cleanup(self):
        self.cleaned = True


def rebuild(gid, command, source=None, filter_before="off", paused=False, at=40.0, duration=600, loading=None):
    p, it, vc = world(gid, who=OWNER)
    p.current.duration = duration
    p.filter_name = p.active_filter = filter_before
    p.mark_started(at, now=music.time.monotonic())
    if paused:
        vc.pause()
        p.mark_paused()
    source = source or Loaded()
    source.vc = vc

    async def slow_resolve(track):
        if p.frozen_at is None:
            p.started_at -= LOAD
        if loading is not None:
            loading(vc, p)
        return "https://stream/x"

    async def build(url, volume, ffmpeg, start_at=0.0, filter_name="off"):
        source.start_at = start_at
        return source

    music.resolve_stream_url, music.build_source = slow_resolve, build
    result = asyncio.run(command(amy.MusicContext.build(it, it.guild)))
    started = bool(getattr(vc, "played", []))
    return p, vc, source, started, text_of(result)


def volume(ctx):
    return amy.music_volume(ctx, 30)


def filtered(name):
    return lambda ctx: amy.music_filter(ctx, name)


def near_place(player, place):
    return place <= player.seek_offset < place + 0.5


def dropped_frames_cover(player, source, rate):
    return abs(source.start_at + source.reads * 0.02 * rate - player.seek_offset) < 0.1


def discarded(source):
    return source.reads - 1


_fakes_real = (music.resolve_stream_url, music.build_source, music.FIRST_FRAME_TIMEOUT,
               music.restart_at, amy.announce, amy.refresh_now_playing)
amy.announce = lambda guild, event, title=None, **v: None
amy.refresh_now_playing = fake_refresh
try:
    p, vc, src, started, out = rebuild(9101, volume)
    check("/volume from 100%: the song goes on from where it is heard", started and near_place(p, 43.0),
          (p.seek_offset, out))
    check("...by dropping the frames heard meanwhile", dropped_frames_cover(p, src, 1.0), (p.seek_offset, src.reads))
    check("...read off the event loop", threading.main_thread() not in src.threads, src.threads)

    p, vc, src, started, out = rebuild(9102, filtered("nightcore"))
    check("/filter to a faster rate: same place in track time", started and near_place(p, 43.0), (p.seek_offset, out))
    check("...each new frame covering more of the track", dropped_frames_cover(p, src, 1.25), (p.seek_offset, src.reads))

    p, vc, src, started, out = rebuild(9103, filtered("off"), filter_before="nightcore")
    check("/filter from a faster rate: the old rate set how far the song went",
          started and near_place(p, 43.75) and dropped_frames_cover(p, src, 1.0), (p.seek_offset, src.reads))

    p, vc, src, started, out = rebuild(9104, lambda ctx: amy.music_seek(ctx, "1:30"))
    check("/seek goes to the chosen place", started and p.seek_offset == 90.0 and discarded(src) == 0,
          (p.seek_offset, src.reads))
    p, vc, src, started, out = rebuild(9105, amy.music_replay)
    check("/replay starts at zero", started and p.seek_offset == 0.0 and discarded(src) == 0,
          (p.seek_offset, src.reads))

    p, vc, src, started, out = rebuild(9106, volume, paused=True)
    check("a paused song drops nothing and stays paused",
          started and discarded(src) == 0 and vc.is_paused() and 40.0 <= p.position() < 40.5,
          (p.position(), src.reads, vc.is_paused()))

    p, vc, src, started, out = rebuild(9107, volume, source=Loaded(frames=20), at=592.0)
    check("the song ending meanwhile: the ended source is swapped in, at the place it ended",
          started and not src.cleaned and near_place(p, 592.4), (p.seek_offset, out))
    p, vc, src, started, out = rebuild(9113, volume, source=Loaded(frames=20))
    check("a clean exit far from the end is a broken stream: the old one stays",
          not started and not vc.stopped and src.cleaned and "still playing" in out, (out, src.cleaned))
    p, vc, src, started, out = rebuild(9114, volume, source=Loaded(frames=20), duration=None)
    check("...unless the song's length is unknown", started and near_place(p, 40.4), (p.seek_offset, out))

    p, vc, src, started, out = rebuild(9108, volume, source=Loaded(frames=20, exit_code=1), at=592.0)
    check("the new stream breaking meanwhile: the old one stays",
          not started and not vc.stopped and src.cleaned and "still playing" in out, (out, src.cleaned))

    def p_of(gid):
        return amy.music_manager.player_for(gid)

    def at_frame_10(action):
        return lambda source: action(source) if source.reads == 10 else None

    for gid, what, action in (
            (9109, "/stop", lambda s: amy.music_manager.player_for(9109).stop_all()),
            (9110, "a skip", lambda s: setattr(amy.music_manager.player_for(9110), "skip_requested", True))):
        p, vc, src, started, out = rebuild(gid, volume, source=Loaded(at_read=at_frame_10(action)))
        check("%s while catching up: nothing starts, the source is released" % what,
              not started and src.cleaned, (started, src.cleaned, out))
        check("...and it stops reading at once", src.reads <= 11, src.reads)

    p, vc, src, started, out = rebuild(
        9111, volume, source=Loaded(at_read=at_frame_10(lambda s: setattr(s.vc, "disconnected", True))))
    check("voice dropping while catching up: nothing starts, the source is released",
          not started and src.cleaned, (started, src.cleaned, out))

    p, vc, src, started, out = rebuild(
        9115, volume, source=Loaded(at_read=at_frame_10(lambda s: music.pause_music(s.vc, p_of(9115)))))
    check("a pause pressed while it loads stays after the swap", started and vc.is_paused()
          and p.paused_at is not None, (started, vc.is_paused(), p.paused_at))
    p, vc, src, started, out = rebuild(9116, volume, paused=True, loading=music.resume_music)
    check("a resume pressed while it loads stays after the swap", started and not vc.is_paused()
          and p.paused_at is None, (started, vc.is_paused(), p.paused_at))

    released = threading.Event()

    class Hangs(Loaded):
        def cleanup(self):
            super().cleanup()
            released.set()

    music.FIRST_FRAME_TIMEOUT = 0.5
    p, vc, src, started, out = rebuild(9112, volume, source=Hangs(at_read=lambda s: s.reads == 2 and released.wait(5)))
    check("a stream that hangs while catching up is given up and released",
          not started and src.cleaned and "still playing" in out, (started, src.cleaned, out))

    def cut_off_while_loading(gid, command):
        p, it, vc = world(gid, who=OWNER)
        advanced = []

        async def refused(track):
            vc.stopped = True
            vc.after(None)
            p.started_at -= LOAD
            raise ValueError("refused")

        async def scenario():
            after = music.make_after_callback(asyncio.get_running_loop(), lambda: advance(it.guild))
            music._start(vc, p, p.current, Loaded(), after, 0.0)
            p.started_at -= 20
            music.resolve_stream_url = refused
            result = await command(amy.MusicContext.build(it, it.guild))
            for _ in range(500):
                if advanced:
                    break
                await asyncio.sleep(0.01)
            return result

        async def advance(guild):
            async with p.lock:
                advanced.append((p.was_cut_off(), p.position()))

        out = text_of(asyncio.run(scenario()))
        ended_at = p.position()
        p.mark_stopped()
        check("a stop forgets where the last source ended", ended_at >= 20.0 and p.position() == 0.0,
              (ended_at, p.position()))
        return advanced, out

    for gid, what, command in ((9117, "/volume", volume), (9118, "/seek", lambda ctx: amy.music_seek(ctx, "1:30")),
                               (9119, "/filter", filtered("nightcore"))):
        advanced, out = cut_off_while_loading(gid, command)
        check("%s refused after the old stream broke off: the clock stopped with the sound" % what,
              len(advanced) == 1 and advanced[0][0] and 20.0 <= advanced[0][1] < 20.5, (advanced, out))
        check("...and the answer doesn't say the song stopped",
              "stopped playing" not in out and "where it broke off" in out, out)
finally:
    (music.resolve_stream_url, music.build_source, music.FIRST_FRAME_TIMEOUT,
     music.restart_at, amy.announce, amy.refresh_now_playing) = _fakes_real

finish("ALL FILTER TESTS PASSED")
