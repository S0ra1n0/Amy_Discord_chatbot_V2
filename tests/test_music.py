import io, os, sys
from collections import deque
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
# Resolve the project root from this file, so the suite runs from any checkout
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
os.chdir(PROJ)

import music
from music import LoopMode, Track, advance_queue, format_duration

def T(name, dur=None):
    return Track(title=name, query=name, duration=dur, requested_by="tester")

# ---- format_duration ----
assert format_duration(0) == "0:00"
assert format_duration(5) == "0:05"
assert format_duration(65) == "1:05"
assert format_duration(599) == "9:59"
assert format_duration(3600) == "1:00:00"
assert format_duration(3725) == "1:02:05"
assert format_duration(None) == "?:??"
assert format_duration(-1) == "?:??"
print("format_duration: OK (8 cases)")


# ---- advance_queue: LoopMode.OFF ----
q = deque([T("b"), T("c")])
nxt = advance_queue(T("a"), q, LoopMode.OFF)
assert nxt.title == "b", nxt.title
assert [t.title for t in q] == ["c"], [t.title for t in q]
print("advance OFF: takes next, drops finished: OK")

q = deque()
assert advance_queue(T("a"), q, LoopMode.OFF) is None
print("advance OFF: empty queue -> None: OK")

# ---- advance_queue: LoopMode.TRACK ----
q = deque([T("b")])
cur = T("a")
nxt = advance_queue(cur, q, LoopMode.TRACK)
assert nxt is cur, "TRACK must replay the same track"
assert [t.title for t in q] == ["b"], "TRACK must not consume the queue"
print("advance TRACK: replays current, queue untouched: OK")

# TRACK with nothing playing should still pull from the queue
q = deque([T("b")])
nxt = advance_queue(None, q, LoopMode.TRACK)
assert nxt.title == "b"
print("advance TRACK: no current -> pulls next: OK")

# ---- advance_queue: LoopMode.QUEUE ----
q = deque([T("b"), T("c")])
nxt = advance_queue(T("a"), q, LoopMode.QUEUE)
assert nxt.title == "b"
assert [t.title for t in q] == ["c", "a"], [t.title for t in q]
print("advance QUEUE: rotates finished to the back: OK")

# full rotation returns to the start
q = deque([T("b")])
cur = T("a")
n1 = advance_queue(cur, q, LoopMode.QUEUE)          # -> b, queue [a]
n2 = advance_queue(n1, q, LoopMode.QUEUE)           # -> a, queue [b]
assert (n1.title, n2.title) == ("b", "a"), (n1.title, n2.title)
assert [t.title for t in q] == ["b"]
print("advance QUEUE: full rotation cycles correctly: OK")

# ---- total_duration ----
assert music.total_duration(deque([T("a", 60), T("b", 30)])) == 90
assert music.total_duration(deque([T("a", 60), T("b", None)])) is None
assert music.total_duration(deque()) == 0
print("total_duration: OK (3 cases)")

# ---- render_queue ----
out = music.render_queue(None, deque(), LoopMode.OFF)
assert "Nothing is playing" in out
out = music.render_queue(T("Song A", 100), deque([T("Song B", 200)]), LoopMode.OFF)
assert "Song A" in out and "Song B" in out and "1:40" in out and "3:20" in out
assert "Loop" not in out, "loop line should be hidden when off"
out = music.render_queue(T("Song A"), deque(), LoopMode.QUEUE)
assert "Loop" in out and "queue" in out
# truncation
big = deque([T("t%d" % i) for i in range(25)])
out = music.render_queue(T("cur"), big, LoopMode.OFF, page=1, page_size=10)
assert "page 1/3" in out, out[-120:]
assert "`10.`" in out and "`11.`" not in out, "page 1 must stop at position 10"
print("render_queue: OK (4 cases incl. pagination)")

# ---- GuildPlayer / MusicManager ----
mgr = music.MusicManager()
p = mgr.player_for(1)
assert mgr.player_for(1) is p, "same guild must reuse its player"
assert mgr.player_for(2) is not p
p.queue.append(T("x"))
p.current = T("y")
p.loop_mode = LoopMode.QUEUE
mgr.cleanup(1)
p2 = mgr.player_for(1)
assert len(p2.queue) == 0 and p2.current is None and p2.loop_mode is LoopMode.OFF, "cleanup must reset"
mgr.cleanup(999)  # cleaning a guild that never played must not raise
print("MusicManager player/cleanup: OK")

# ---- find_ffmpeg honours FFMPEG_PATH ----
old = os.environ.get("FFMPEG_PATH")
os.environ["FFMPEG_PATH"] = r"C:\definitely\not\here\ffmpeg.exe"
got = music.find_ffmpeg()
assert got != r"C:\definitely\not\here\ffmpeg.exe", "nonexistent FFMPEG_PATH must fall through to PATH"
real = os.path.abspath(__file__)  # any file that certainly exists
os.environ["FFMPEG_PATH"] = real
assert music.find_ffmpeg() == real, "an existing FFMPEG_PATH must win"
if old is None:
    del os.environ["FFMPEG_PATH"]
else:
    os.environ["FFMPEG_PATH"] = old
print("find_ffmpeg: OK (honours valid path, ignores bogus one)")

# ---- Playback position ----------------------------------------------------------------
# discord.py exposes no playback cursor, so position is derived from the clock. That only
# works if paused stretches are excluded and any seek offset is added back - get either
# wrong and the progress bar drifts, and /seek lands in the wrong place.
assert music.elapsed_seconds(None, None, 0.0, 100.0) == 0.0, "nothing playing"
assert music.elapsed_seconds(100.0, None, 0.0, 130.0) == 30.0, "plain elapsed"
assert music.elapsed_seconds(100.0, None, 45.0, 130.0) == 75.0, "seek offset must be added"
assert music.elapsed_seconds(100.0, 110.0, 0.0, 999.0) == 10.0, "paused clock must freeze"
assert music.elapsed_seconds(200.0, None, 0.0, 100.0) == 0.0, "never negative"

pl = music.GuildPlayer(1)
assert pl.position(now=500.0) == 0.0, "no position before anything plays"
pl.mark_started(0.0, now=100.0)
assert pl.position(now=130.0) == 30.0
pl.mark_paused(now=130.0)
assert pl.position(now=400.0) == 30.0, "position must not advance while paused"
pl.mark_paused(now=500.0)                       # double pause must not rewind
assert pl.position(now=600.0) == 30.0
pl.mark_resumed(now=430.0)                      # paused for 300s
assert pl.position(now=440.0) == 40.0, "time spent paused must not count"
pl.mark_resumed(now=999.0)                      # resume when not paused is a no-op
assert pl.position(now=440.0) == 40.0

pl.mark_started(90.0, now=1000.0)               # a seek restarts the clock at the offset
assert pl.position(now=1005.0) == 95.0
pl.mark_stopped()
assert pl.position(now=2000.0) == 0.0
pl.mark_started(10.0, now=10.0)
pl.reset()
assert pl.position(now=99.0) == 0.0, "reset must clear the position too"

for label, events, want in (
        ("a voice drop freezes the clock", [("mark_voice_lost", 110), ("mark_voice_back", 140)], 30),
        ("...also while she is still away", [("mark_voice_lost", 110)], 10),
        ("a second report of the same drop changes nothing",
         [("mark_voice_lost", 110), ("mark_voice_lost", 130), ("mark_voice_back", 140)], 30),
        ("two drops add up", [("mark_voice_lost", 110), ("mark_voice_back", 120),
                              ("mark_voice_lost", 125), ("mark_voice_back", 140)], 35),
        ("a drop while paused leaves the pause in charge",
         [("mark_paused", 110), ("mark_voice_lost", 120), ("mark_voice_back", 130)], 10),
        ("...and /resume goes on from the pause",
         [("mark_paused", 110), ("mark_voice_lost", 120), ("mark_voice_back", 130),
          ("mark_resumed", 150)], 20),
        ("a pause during a drop counts from the drop",
         [("mark_voice_lost", 110), ("mark_paused", 120), ("mark_voice_back", 130),
          ("mark_resumed", 150)], 20),
        ("a pause that ends during a drop leaves the drop in charge",
         [("mark_paused", 110), ("mark_voice_lost", 120), ("mark_resumed", 130),
          ("mark_voice_back", 150)], 20)):
    pl.mark_started(0.0, now=100.0)
    for event, moment in events:
        getattr(pl, event)(float(moment))
    assert pl.position(now=160.0) == want, (label, pl.position(now=160.0))
pl.mark_voice_lost(170.0)
pl.mark_started(0.0, now=200.0)
assert pl.position(now=210.0) == 10.0, "a new song must not inherit an old drop"
pl.mark_stopped()
pl.mark_voice_lost(220.0)
pl.mark_voice_back(230.0)
assert pl.position(now=240.0) == 0.0, "a drop with no song (speech alone) must not start a clock"
print("playback position: OK (pause, resume, seek offset, reset, voice drops)")

# ---- parse_timestamp ------------------------------------------------------------------
for text, want in [("90", 90), ("0", 0), ("1:30", 90), ("0:05", 5), ("10:00", 600),
                   ("1:02:03", 3723), ("  2:00  ", 120)]:
    assert music.parse_timestamp(text) == want, "%r -> %s" % (text, music.parse_timestamp(text))
# "1:75" is a typo; treating it as 2:15 would be worse than refusing.
for bad in ["", "   ", "abc", "1:aa", "-5", "1:-2", "1:75", "1:2:3:4", "1.5", None]:
    assert music.parse_timestamp(bad) is None, "%r should be rejected" % bad
print("parse_timestamp: OK (m:ss, h:mm:ss, bare seconds; rejects nonsense)")

# ---- clamp_seek -----------------------------------------------------------------------
assert music.clamp_seek(50.0, 200) == 50.0
assert music.clamp_seek(-10.0, 200) == 0.0, "never negative"
assert music.clamp_seek(500.0, 200) == 200 - music.SEEK_END_MARGIN, "must stop short of the end"
assert music.clamp_seek(500.0, None) == 500.0, "live streams have no end to clamp to"
assert music.clamp_seek(5.0, 1) == 0.0, "a track shorter than the margin clamps to 0"
print("clamp_seek: OK")

# ---- progress_bar ---------------------------------------------------------------------
bar = music.progress_bar(63, 260)
assert bar.startswith("1:03") and bar.endswith("4:20"), bar
assert "●" in bar.lower() or "●" in bar, "needs a position marker"
start, end = music.progress_bar(0, 100), music.progress_bar(100, 100)
assert start.index("●") < end.index("●"), "marker must move with elapsed time"
assert "live" in music.progress_bar(30, None), "unknown duration must not fake a full bar"
assert "live" in music.progress_bar(30, 0)
for e, d in [(0, 10), (10, 10), (99, 10), (5, 1)]:
    assert "●" in music.progress_bar(e, d), "bar broke at elapsed=%s dur=%s" % (e, d)
print("progress_bar: OK (moves, handles live streams and overruns)")

# ---- seek_before_options --------------------------------------------------------------
# -ss must come BEFORE the input, or FFmpeg decodes and throws away everything up to the
# seek point instead of jumping by container index.
URL = "https://example.test/audio.webm"
assert music.seek_before_options(0, URL).startswith(music.FFMPEG_BEFORE_OPTIONS), "no offset, no -ss"
assert "-ss" not in music.seek_before_options(-5, URL)
opts = music.seek_before_options(90.5, URL)
assert opts.startswith("-ss 90.500"), opts
assert music.FFMPEG_BEFORE_OPTIONS in opts, "-nostdin must survive"

# The reconnect flags are HTTP-protocol options. Passing them for a local file made FFmpeg
# exit with "Option reconnect not found" before opening anything - the source still built,
# then played silence, so local files failed with no error surfaced anywhere.
assert music.FFMPEG_RECONNECT_OPTIONS in music.seek_before_options(0, URL),     "http sources still need reconnect"
assert music.FFMPEG_RECONNECT_OPTIONS in music.seek_before_options(0, "HTTP://X.test/a")
for local in ["C:/music/song.mp3", "/home/me/song.mp3", "song.mp3", ""]:
    got = music.seek_before_options(0, local)
    assert "-reconnect" not in got, "%r must not get HTTP options: %r" % (local, got)
    assert "-nostdin" in got, got
assert "-ss 6.000" in music.seek_before_options(6, "C:/music/song.mp3"), "local seek still works"
print("seek_before_options: OK (-ss leads; reconnect only for http)")

# ---- clamp_bitrate --------------------------------------------------------------------
# A lossless local file probes far above what libopus accepts (a WAV reports 1536 kbps).
# Unclamped, the encoder fails to open and the track plays as silence.
assert music.clamp_bitrate(1536) == music.MAX_OPUS_BITRATE
assert music.clamp_bitrate(128) == 128, "normal bitrates pass through"
assert music.clamp_bitrate(music.MAX_OPUS_BITRATE) == music.MAX_OPUS_BITRATE
assert music.clamp_bitrate(0) == 1, "never zero - libopus needs a positive rate"
assert music.clamp_bitrate(-5) == 1
assert music.clamp_bitrate(None) is None, "unknown bitrate stays unknown"
print("clamp_bitrate: OK (lossless sources no longer play as silence)")

# ---- Track serialisation (queue persistence) ------------------------------------------
_orig = [music.Track("Song %d" % i, "https://youtu.be/%d" % i, 100 + i, "user%d" % i,
                     is_local=(i == 2), thumbnail=None if i == 1 else "https://t/%d.jpg" % i)
         for i in range(4)]
_round = [music.track_from_dict(music.track_to_dict(t)) for t in _orig]
assert _round == _orig, "a track must survive a save/load round trip unchanged"
assert _round[2].is_local is True and _round[0].is_local is False
assert _round[1].thumbnail is None, "a missing thumbnail must stay missing"

# A restored queue is read from a database an older build may have written, so one bad row
# must cost that track alone - not the whole restore.
assert music.track_from_dict({"title": "A", "query": "https://a/1"}) is not None
for bad in [{}, {"title": "no query"}, {"query": "https://a/2"}, {"title": "", "query": "x"},
            {"title": "t", "query": ""}, "not a dict", None, 42, []]:
    assert music.track_from_dict(bad) is None, "%r should not make a Track" % (bad,)

_odd = music.track_from_dict({"title": "Odd", "query": "https://a/3", "duration": "abc",
                              "requested_by": None, "thumbnail": 5, "is_local": "yes"})
assert _odd is not None
assert _odd.duration is None, "a non-integer duration must not survive as one"
assert _odd.requested_by == "unknown"
assert _odd.thumbnail is None
assert _odd.is_local is True, "truthy is_local should coerce to a bool"
assert music.track_from_dict({"title": "t", "query": "q", "duration": -5}).duration is None
print("track serialisation: OK (round trip exact, bad rows skipped)")

for _v, _want in [("off", music.LoopMode.OFF), ("track", music.LoopMode.TRACK),
                  ("queue", music.LoopMode.QUEUE), ("QUEUE", music.LoopMode.QUEUE),
                  ("  track ", music.LoopMode.TRACK), ("nonsense", music.LoopMode.OFF),
                  (None, music.LoopMode.OFF), ("", music.LoopMode.OFF),
                  (5, music.LoopMode.OFF)]:
    assert music.loop_mode_from(_v) is _want, "%r -> %s" % (_v, music.loop_mode_from(_v))
print("loop_mode_from: OK (unknown values fall back to off)")

# resume_position is one-shot: consumed by the first advance after a restore, so a later
# track can't accidentally start partway through.
_p = music.GuildPlayer(7)
assert _p.resume_position == 0.0
_p.resume_position = 61.5
_p.reset()
assert _p.resume_position == 0.0, "reset must clear a pending resume"
print("resume_position: OK (defaults to 0, cleared by reset)")

# ---- starts_immediately --------------------------------------------------------------
# Whether a just-added track is the one that plays next. With a backlog ahead of it - a
# queue restored after a restart - /play used to say "Loading <it>" while the backlog's
# head played instead.
assert music.starts_immediately(1, False) is True, "alone and idle -> plays now"
assert music.starts_immediately(3, False) is False, "idle with a backlog -> queued behind it"
assert music.starts_immediately(1, True) is False, "something playing -> queued"
assert music.starts_immediately(5, True) is False
print("starts_immediately: OK (only alone-and-idle plays straight away)")

# ---- Playback engine: seeking and stopping (review M6, L1, L2) -------------------------
import asyncio as _aio
import logging
import subprocess
import threading
from types import SimpleNamespace


class _Src:
    """Stands in for an FFmpeg source; records whether its process was cleaned up."""
    def __init__(self, label):
        self.label, self.cleaned = label, False

    def read(self):
        return b"sound"

    def cleanup(self):
        self.cleaned = True


class _VC:
    """Just enough of discord.VoiceClient for the engine: play/stop/pause and their state."""
    def __init__(self, playing=None, paused=False):
        self.playing, self.paused, self.stops = playing, paused, 0

    def is_connected(self):
        return True

    def is_playing(self):
        return self.playing is not None and not self.paused

    def is_paused(self):
        return self.playing is not None and self.paused

    def stop(self):
        self.stops += 1
        self.playing, self.paused = None, False

    def play(self, source, after=None):
        assert self.playing is None, "Already playing audio"
        self.playing, self.paused = source, False

    def pause(self):
        self.paused = True


_real_resolve, _real_build = music.resolve_stream_url, music.build_source


async def _ok_resolve(track):
    return "https://stream/" + track.title


async def _ok_build(url, volume, ffmpeg, start_at=0.0, filter_name="off"):
    return _Src("%s@%s" % (url, start_at))


def _on_finished(error):
    pass


try:
    music.build_source = _ok_build

    # M6: a seek whose new source fails to build must leave the old one playing. It used to
    # stop first, so the after-callback advanced the queue and the track was silently lost
    # while the user was told "I couldn't move to that position".
    async def _broken_resolve(track):
        raise RuntimeError("yt-dlp hiccup")

    music.resolve_stream_url = _broken_resolve
    pl = music.GuildPlayer(1)
    song = T("Song", 300)
    pl.current = song
    old = _Src("old")
    vc = _VC(playing=old)
    try:
        _aio.run(music.restart_at(vc, pl, song, _on_finished, 90.0))
        raised = False
    except RuntimeError:
        raised = True
    assert raised, "a failed seek must still report failure"
    assert vc.stops == 0, "the old source was stopped before the new one existed"
    assert vc.playing is old, "the track must keep playing when a seek fails"
    assert pl.current is song, "the current track must be untouched"

    # The happy path still works: old stopped, new playing at the offset.
    music.resolve_stream_url = _ok_resolve
    vc = _VC(playing=_Src("old"))
    ok = _aio.run(music.restart_at(vc, pl, song, _on_finished, 90.0))
    assert ok is True and vc.stops == 1
    assert vc.playing.label.endswith("@90.0"), vc.playing.label
    assert abs(pl.seek_offset - 90.0) < 1e-9
    print("restart_at: OK (a failed seek leaves the track playing)")

    # L2: seeking while paused must stay paused - it used to start the music for everyone.
    vc = _VC(playing=_Src("old"), paused=True)
    pl.mark_started(0.0, now=0.0)
    pl.mark_paused(now=5.0)
    ok = _aio.run(music.restart_at(vc, pl, song, _on_finished, 60.0))
    assert ok is True
    assert vc.is_paused(), "seeking a paused track must not unpause it"
    assert pl.paused_at is not None, "and the position clock must stay frozen"
    assert abs(pl.position(now=pl.paused_at + 100) - 60.0) < 1e-6, \
        "a paused seek must sit at the new position, not drift"
    print("restart_at: OK (a paused track stays paused after seeking)")

    # L1: a /stop that lands while a source is still being prepared must win. Simulate it
    # by stopping from inside the resolve, which is exactly the seconds-long window.
    def _stop_during(player_):
        async def _resolve(track):
            player_.stop_all()
            return "https://stream/" + track.title
        return _resolve

    pl = music.GuildPlayer(2)
    pl.current = song
    vc = _VC(playing=_Src("old"))
    music.resolve_stream_url = _stop_during(pl)
    built = []

    async def _tracking_build(url, volume, ffmpeg, start_at=0.0, filter_name="off"):
        src = _Src(url)
        built.append(src)
        return src

    music.build_source = _tracking_build
    ok = _aio.run(music.restart_at(vc, pl, song, _on_finished, 90.0))
    assert ok is False, "a seek overtaken by /stop must report that it did nothing"
    assert pl.current is None, "/stop cleared the track and nothing may bring it back"
    assert vc.playing is None or vc.playing.label == "old", "the new source must not start"
    assert built and built[-1].cleaned, "the unused FFmpeg source must be cleaned up"

    pl = music.GuildPlayer(3)
    vc = _VC()
    music.resolve_stream_url = _stop_during(pl)
    started = _aio.run(music.play_track(vc, pl, song, _on_finished))
    assert started is False, "a track start overtaken by /stop must not start"
    assert vc.playing is None and pl.current is None
    print("stop generation: OK (/stop during a resolve is not undone)")

    # stop_all is the single place that stops; reset counts as a stop too.
    pl = music.GuildPlayer(4)
    pl.queue.extend([T("a"), T("b")])
    pl.current, pl.loop_mode, pl.skip_requested, pl.resume_position = song, LoopMode.QUEUE, True, 9.0
    gen = pl.generation
    pl.stop_all()
    assert (list(pl.queue), pl.current, pl.loop_mode, pl.skip_requested, pl.resume_position) \
        == ([], None, LoopMode.OFF, False, 0.0)
    assert pl.generation == gen + 1
    pl.reset()
    assert pl.generation == gen + 2, "reset must also cancel in-flight starts"
    print("stop_all: OK (clears everything and bumps the generation)")

    class _Frames(_Src):
        def __init__(self, *frames):
            super().__init__("frames")
            self.frames = list(frames)

        def read(self):
            return self.frames.pop(0) if self.frames else b""

    def _prepare(*sources, track=song):
        looked_up, waiting = [], list(sources)

        async def _resolve(wanted):
            looked_up.append(wanted.title)
            return "https://stream/x"

        async def _build(*_args):
            return waiting.pop(0)

        music.resolve_stream_url, music.build_source = _resolve, _build
        try:
            return _aio.run(music.prepare_source(track, 1.0)), len(looked_up)
        except music.lookup_errors() as e:
            return e, len(looked_up)

    refused, heads_only = _Frames(), _Frames(b"OpusHead1", b"OpusTags1")
    good = _Frames(b"OpusHead1", b"OpusTags1", b"one", b"two")
    got, lookups = _prepare(refused, heads_only, good)
    assert got is good and lookups == 3, (got, lookups)
    assert refused.cleaned and heads_only.cleaned and not good.cleaned
    assert [good.read() for _ in range(3)] == [b"one", b"two", b""], "no frame may be lost or repeated"
    silent = [_Frames() for _ in range(20)]
    got, lookups = _prepare(*silent)
    assert isinstance(got, ValueError) and lookups == music.STREAM_LOOKUPS, (got, lookups)
    assert [s.cleaned for s in silent] == [n < lookups for n in range(20)]
    got, lookups = _prepare(*[_Frames() for _ in range(20)],
                            track=music.Track(title="a.mp3", query="a.mp3", is_local=True))
    assert isinstance(got, ValueError) and lookups == 1, "a local file is not looked up again"

    class _Hangs(_Src):
        def __init__(self):
            super().__init__("hangs")
            self.released = threading.Event()

        def read(self):
            self.released.wait(5)
            return b"too late"

        def cleanup(self):
            self.cleaned = True
            self.released.set()

    real_timeout, music.FIRST_FRAME_TIMEOUT = music.FIRST_FRAME_TIMEOUT, 0.05
    try:
        hanging = _Hangs()
        got, lookups = _prepare(hanging)
    finally:
        music.FIRST_FRAME_TIMEOUT = real_timeout
    assert isinstance(got, _aio.TimeoutError) and hanging.cleaned, got

    for exit_code, expected in ((0, 1), (3436169992, music.STREAM_LOOKUPS)):
        ended = [_Frames() for _ in range(20)]
        for source in ended:
            source._process = SimpleNamespace(wait=lambda _seconds: exit_code)
        got, lookups = _prepare(*ended)
        assert isinstance(got, ValueError) and lookups == expected, (exit_code, got, lookups)
    for expected, position, changes in (
            (True, 30, {}), (True, 189, {}), (False, 191, {}), (False, 200, {}), (False, 4, {}),
            (False, 64, dict(seek_offset=60.0)), (True, 70, dict(seek_offset=60.0)),
            (False, 30, dict(skip_requested=True)), (False, 30, dict(back_requested=True)),
            (False, 30, dict(current=music.Track(title="t", query="t"))),
            (False, 30, dict(current=music.Track(title="t", query="t", duration=200, is_local=True))),
            (False, 30, dict(current=None))):
        player = music.GuildPlayer(1)
        player.current = music.Track(title="t", query="t", duration=200)
        for name, value in changes.items():
            setattr(player, name, value)
        player.started_at = music.time.monotonic() - position + player.seek_offset
        assert player.was_cut_off() is expected, (expected, position, changes)
    print("was_cut_off: OK (well before the known length, unless skipped)")
    print("prepare_source: OK (a stream without sound is looked up again, and never starts)")

    def _hangs(args, **options):
        raise subprocess.TimeoutExpired(args, options["timeout"])

    real_run = subprocess.run
    try:
        for said, expected in (
                (b"  Duration: 00:03:33.08, start: -0.007000, bitrate: 128 kb/s\r\n"
                 b"  Stream #0:0(eng): Audio: opus, 48000 Hz, stereo, fltp (default)", ("opus", 512)),
                (b"bitrate: 1536 kb/s\n  Stream #0:0: Audio: pcm_s16le", ("pcm_s16le", 1536)),
                (b"Server returned 403 Forbidden (access denied)", (None, None))):
            subprocess.run = lambda *_args, **_options: SimpleNamespace(stdout=said)
            got = music.probe_codec("https://stream/x", "ffmpeg")
            assert got == expected, (got, expected)
    finally:
        subprocess.run = real_run
    print("probe_codec: OK (codec and bitrate read, nothing for a refused stream)")

    logged = []
    listener = logging.Handler()
    listener.emit = lambda record: logged.append(logging.Formatter().format(record))
    logging.getLogger().addHandler(listener)
    real_run, subprocess.run = subprocess.run, _hangs
    try:
        got = _aio.run(_real_build("https://stream/SECRET", 1.0, "ffmpeg"))
    except (_aio.TimeoutError, music.discord.ClientException) as e:
        got = e
    finally:
        subprocess.run = real_run
        logging.getLogger().removeHandler(listener)
    assert isinstance(got, _aio.TimeoutError), ("a stream that hangs was opened a second time", got)
    assert not any("SECRET" in line for line in logged), logged
    print("build_source: OK (a stream that hangs ends there, and its address is not logged)")
finally:
    music.resolve_stream_url, music.build_source = _real_resolve, _real_build

print()
print("ALL MUSIC TESTS PASSED")
