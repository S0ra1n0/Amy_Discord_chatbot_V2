"""Verify the opus-passthrough path engages on a real YouTube stream."""
import asyncio, io, os, socket, sys, time
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
# Resolve the project root from this file, so the suite runs from any checkout
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ); os.chdir(PROJ)
import discord, music
FFMPEG = music.find_ffmpeg()

async def main():
    track = await music.resolve_metadata("rick astley never gonna give you up", "tester")
    for _ in range(music.STREAM_LOOKUPS):
        url = await music.resolve_stream_url(track)
        src = await music.build_source(url, 1.0, FFMPEG)
        playable = music._read_past_headers(src)
        src.cleanup()
        if playable:
            break
    print("resolved:", track.title[:60])

    src = await music.build_source(url, 1.0, FFMPEG)
    print("volume 100% ->", type(src).__name__)
    assert isinstance(src, discord.FFmpegOpusAudio), "full volume should pass opus through"
    src.cleanup()

    src = await music.build_source(url, 0.5, FFMPEG)
    print("volume  50% ->", type(src).__name__)
    assert isinstance(src, discord.PCMVolumeTransformer), "below full volume must decode to PCM"
    assert abs(src.volume - 0.5) < 0.001
    src.cleanup()

    src = await music.build_source(url, 1.0, FFMPEG)
    frames = 0
    for _ in range(50):
        if not src.read(): break
        frames += 1
    src.cleanup()
    print("frames read:", frames, "(~%dms of audio)" % (frames * 20))
    assert frames >= 40, "stream did not produce a steady frame flow"
    print()
    # Local files decode end to end, across the formats people actually keep in MUSIC_DIR.
# Both failure modes here were silent: FFmpeg refused the HTTP reconnect flags for a local
# path, and a lossless file's probed bitrate was above what libopus accepts. In each case
# the source constructed fine and then produced nothing.
import subprocess as _sp, tempfile as _tf

_ff = music.find_ffmpeg()
if _ff:
    _dir = _tf.mkdtemp(prefix="amy_local_")
    for _ext, _codec, _rate in [("mp3", "libmp3lame", "192k"), ("m4a", "aac", "192k"),
                                ("opus", "libopus", "128k"), ("wav", "pcm_s16le", None),
                                ("flac", "flac", None)]:
        _path = os.path.join(_dir, "probe." + _ext)
        _cmd = [_ff, "-y", "-f", "lavfi", "-i", "sine=frequency=1000:duration=6",
                "-ac", "2", "-ar", "48000", "-c:a", _codec]
        if _rate:
            _cmd += ["-b:a", _rate]
        _sp.run(_cmd + [_path], capture_output=True, check=True)

        for _start, _label in [(0.0, "plain"), (3.0, "seeked")]:
            _src = asyncio.run(music.build_source(_path, 1.0, _ff, _start))
            _frames = sum(1 for _ in range(10) if _src.read())
            _src.cleanup()
            assert _frames > 0,                 "local .%s (%s) produced no audio - %d/10 frames" % (_ext, _label, _frames)
            print("  local .%-4s %-7s -> %d/10 frames" % (_ext, _label, _frames))
        os.remove(_path)
    _late = os.path.join(_dir, "late.webm")
    _sp.run([_ff, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=12", "-af",
             "volume=0:enable='lt(t,8)'", "-c:a", "libopus", "-cluster_time_limit", "10000", _late],
            capture_output=True, check=True)
    for _volume in (1.0, 0.5):
        _src = asyncio.run(music.build_source(_late, _volume, _ff, 8.5))
        _dec, _pcm = discord.opus.Decoder(), []
        while len(_pcm) < 25:
            _data = _src.read()
            assert _data, "the seeked source ended early"
            if not _data.startswith((b"OpusHead", b"OpusTags")):
                _pcm.append(_dec.decode(_data, fec=False) if _src.is_opus() else _data)
        _src.cleanup()
        _loud = music.mixer.audioop.rms(b"".join(_pcm[5:]), 2)
        print("  8.5 s into a file silent until 8 s, volume %.1f -> RMS %d" % (_volume, _loud))
        assert _loud > 500, "the seek landed before 8 s"
    os.remove(_late)
    # Audio filters: a filtered source decodes (no passthrough, even at full volume) and its
    # length is the track's divided by the preset's rate; -ss is in TRACK time. 6 s tone,
    # started 2 s in: 4 track seconds -> 4 / rate seconds of 20 ms frames.
    _wav = os.path.join(_dir, "filter.wav")
    _sp.run([_ff, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=6", "-ac", "2",
             "-ar", "44100", _wav], capture_output=True, check=True)
    for _name, (_chain, _fr) in music.FILTER_PRESETS.items():
        _src = asyncio.run(music.build_source(_wav, 1.0, _ff, 2.0, _name))
        _n = 0
        while _src.read():
            _n += 1
        _src.cleanup()
        _expect = 4.0 / _fr / 0.02
        print("  filter %-10s -> %d frames (expected ~%d)" % (_name, _n, _expect))
        assert abs(_n - _expect) <= 12, "filter %s: %d frames, expected ~%d" % (_name, _n, _expect)
        if _chain:
            assert isinstance(_src, discord.PCMVolumeTransformer), "a filter must not pass opus through"
    _builds, _real_build = [], music.build_source
    _real_resolve, _real_timeout = music.resolve_stream_url, music.FIRST_FRAME_TIMEOUT

    async def _counted(*args):
        _builds.append(args)
        return await _real_build(*args)

    async def _address(_track):
        return _wav

    music.build_source, music.resolve_stream_url = _counted, _address
    for _volume in (1.0, 0.5):
        _builds.clear()
        try:
            asyncio.run(music.prepare_source(music.Track(title="t", query="t"), _volume, 60.0))
            raise AssertionError("there is no sound a minute into 6 seconds")
        except ValueError as _e:
            assert len(_builds) == 1 and "from that position" in str(_e), (_builds, _e)
    print("  a start past the end is not looked up again")

    _silent = socket.create_server(("127.0.0.1", 0))
    async def _address(_track):
        return "http://127.0.0.1:%d/x" % _silent.getsockname()[1]
    music.resolve_stream_url, music.FIRST_FRAME_TIMEOUT = _address, 1.0
    for _volume in (1.0, 0.5):
        _began = time.monotonic()
        try:
            asyncio.run(music.prepare_source(music.Track(title="t", query="t"), _volume))
            raise AssertionError("a server that says nothing has no sound")
        except asyncio.TimeoutError:
            print("  a stream that hangs is given up after %.1f s (limit 1 s)" % (time.monotonic() - _began))
    _silent.close()
    music.build_source, music.resolve_stream_url, music.FIRST_FRAME_TIMEOUT = (
        _real_build, _real_resolve, _real_timeout)
    os.remove(_wav)
    os.rmdir(_dir)
else:
    print("  SKIP local file decoding (no ffmpeg)")

print("ALL AUDIO PATH TESTS PASSED")

asyncio.run(main())
