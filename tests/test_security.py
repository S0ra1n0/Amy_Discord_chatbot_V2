"""Verify the local-file sandbox actually contains /play."""
import asyncio, io, os, sys, tempfile
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
# Resolve the project root from this file, so the suite runs from any checkout
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
os.chdir(PROJ)
import music

from _check import check, finish

# --- with MUSIC_DIR unset, local playback must be completely off ---
os.environ.pop("MUSIC_DIR", None)
print("=== MUSIC_DIR unset -> local playback disabled ===")
check(".env not reachable", music.resolve_local_path(os.path.join(PROJ, ".env")) is None)
check("hosts file not reachable",
      music.resolve_local_path(r"C:\Windows\System32\drivers\etc\hosts") is None)
check("get_music_dir() is None", music.get_music_dir() is None)

t = asyncio.run(music.resolve_metadata.__wrapped__(".env", "x")) if hasattr(
    music.resolve_metadata, "__wrapped__") else None

# --- with MUSIC_DIR set, only files inside it are reachable ---
base = tempfile.mkdtemp(prefix="amy_music_")
inside = os.path.join(base, "song.mp3")
open(inside, "wb").close()
sub = os.path.join(base, "sub")
os.makedirs(sub, exist_ok=True)
nested = os.path.join(sub, "deep.mp3")
open(nested, "wb").close()
os.environ["MUSIC_DIR"] = base

print()
print("=== MUSIC_DIR set -> only files inside are reachable ===")
check("file in music dir resolves", music.resolve_local_path("song.mp3") == os.path.realpath(inside))
check("nested file resolves", music.resolve_local_path(r"sub\deep.mp3") == os.path.realpath(nested))
check("absolute path inside dir resolves", music.resolve_local_path(inside) == os.path.realpath(inside))
check("missing file in dir -> None", music.resolve_local_path("nope.mp3") is None)

print()
print("=== escape attempts must all be rejected ===")
attacks = [
    r"..\..\..\Windows\System32\drivers\etc\hosts",
    os.path.join(PROJ, ".env"),
    r"C:\Windows\System32\drivers\etc\hosts",
    "../" * 12 + "Windows/System32/drivers/etc/hosts",
    os.path.join(base, "..", os.path.basename(PROJ), ".env"),
]
for a in attacks:
    got = music.resolve_local_path(a)
    check("rejected: %s" % (a[:52]), got is None)

# sibling directory with a prefix-matching name must not be reachable
sibling = base + "_evil"
os.makedirs(sibling, exist_ok=True)
evil = os.path.join(sibling, "x.mp3")
open(evil, "wb").close()
check("prefix-similar sibling dir rejected", music.resolve_local_path(evil) is None)

print()
print("=== resolve_metadata honours the sandbox ===")
async def main():
    tr = await music.resolve_metadata("song.mp3", "tester")
    check("in-dir file -> local Track", tr.is_local and tr.title == "song.mp3")
asyncio.run(main())

# cleanup
import shutil
os.environ.pop("MUSIC_DIR", None)
shutil.rmtree(base, ignore_errors=True)
shutil.rmtree(sibling, ignore_errors=True)

print()
print("=== /play opens YouTube and SoundCloud links only ===")
import http.server
import threading

import yt_dlp

_hits = []


class _Local(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        _hits.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Local)
threading.Thread(target=_server.serve_forever, daemon=True).start()
_local = "http://127.0.0.1:%d" % _server.server_port


def _lookup(fn, url):
    try:
        asyncio.run(fn(url, "tester"))
        return "resolved"
    except ValueError:
        return "refused"


try:
    for _fn, _path in ((music.resolve_metadata, "/a.wav"), (music.resolve_metadata, "/page"),
                       (music.resolve_playlist, "/a?list=PL123")):
        _got = _lookup(_fn, _local + _path)
        check("refused without a request: %s %s" % (_fn.__name__, _path),
              _got == "refused" and not _hits, (_got, _hits))
finally:
    _server.shutdown()
    _server.server_close()

_asked = []
_real_extract = yt_dlp.YoutubeDL.extract_info
yt_dlp.YoutubeDL.extract_info = lambda self, url, **kw: _asked.append(url) or {"title": "t"}
try:
    for _q in ("never gonna give you up", "peertube:127.0.0.1:abc", "file:///c:/x",
               "https://youtu.be/dQw4w9WgXcQ", " Https://YouTu.be/dQw4w9WgXcQ "):
        asyncio.run(music.resolve_metadata(_q, "tester"))
    asyncio.run(music.resolve_playlist("Https://YouTube.com/playlist?list=PL1", "tester"))
finally:
    yt_dlp.YoutubeDL.extract_info = _real_extract
check("anything that isn't a web link is a YouTube search, never a yt-dlp scheme",
      _asked == ["ytsearch:never gonna give you up", "ytsearch:peertube:127.0.0.1:abc",
                 "ytsearch:file:///c:/x", "https://youtu.be/dQw4w9WgXcQ", "https://youtu.be/dQw4w9WgXcQ",
                 "https://youtube.com/playlist?list=PL1"], _asked)

for _name, _options in (("one track", music.YTDL_OPTIONS), ("playlist", music.YTDL_FLAT_OPTIONS)):
    with yt_dlp.YoutubeDL(_options) as _ydl:
        def _known(url):
            return any(ie.suitable(url) for ie in _ydl._ies.values())
        _wanted = ["https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://youtu.be/dQw4w9WgXcQ",
                   "https://music.youtube.com/watch?v=dQw4w9WgXcQ", "https://www.youtube.com/shorts/dQw4w9WgXcQ",
                   "https://www.youtube.com/playlist?list=PL123456789012", "ytsearch5:x",
                   "https://soundcloud.com/a/b", "https://soundcloud.com/a/sets/b",
                   "https://api.soundcloud.com/tracks/123"]
        check("%s lookup: YouTube and SoundCloud links are known" % _name,
              all(map(_known, _wanted)), [u for u in _wanted if not _known(u)])
        _unwanted = [_local + "/a.wav", "http://192.168.1.1/", "http://[::1]/", "https://example.com/a.mp3",
                     "peertube:127.0.0.1:9c9de5e8-0a1e-484a-b099-e80766180a6d"]
        check("%s lookup: nothing else is" % _name, not any(map(_known, _unwanted)),
              [u for u in _unwanted if _known(u)])

# --- review L8: a local track is re-checked against the sandbox when it PLAYS ---
# A track saved in the queue snapshot is rebuilt at startup and handed to FFmpeg. If
# MUSIC_DIR had since been unset or moved, the stored absolute path still played - the
# check only happened when the track was first queued.
print()
print("=== local tracks are re-checked at play time ===")
_play_dir = tempfile.mkdtemp(prefix="amy_play_")
_song = os.path.join(_play_dir, "song.mp3")
open(_song, "wb").close()
os.environ["MUSIC_DIR"] = _play_dir
_inside = music.Track(title="song.mp3", query=os.path.realpath(_song), is_local=True)
check("a track inside MUSIC_DIR still plays",
      asyncio.run(music.resolve_stream_url(_inside)) == os.path.realpath(_song))
_forged = music.Track(title=".env", query=os.path.join(PROJ, ".env"), is_local=True)
try:
    asyncio.run(music.resolve_stream_url(_forged))
    check("a stored path outside MUSIC_DIR is refused", False)
except Exception:
    check("a stored path outside MUSIC_DIR is refused", True)
os.environ.pop("MUSIC_DIR", None)
try:
    asyncio.run(music.resolve_stream_url(_inside))
    check("with MUSIC_DIR unset, a previously valid local track is refused", False)
except Exception:
    check("with MUSIC_DIR unset, a previously valid local track is refused", True)

# --- review M10: nothing Amy sends may ping @everyone, a role, or an arbitrary user ---
# discord.py sends no mention restriction unless the client sets one, and Discord then
# parses everything. Amy repeats text she doesn't control - model replies, which can be
# steered by fetched web pages or simply by asking; YouTube titles in "Loading **...**" -
# so any of it could mass-ping the server.
print()
print("=== no text Amy sends can ping everyone, roles or users ===")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fakes import assert_isolated_db, isolate_db
isolate_db()
import importlib.util
import discord
from discord.http import handle_message_parameters
_spec = importlib.util.spec_from_file_location("amy", os.path.join(PROJ, "Amy_chatbot_V2.py"))
amy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(amy)
assert_isolated_db(amy)

am = amy.bot.allowed_mentions
check("the bot sets a client-wide mention policy", am is not None)
if am is not None:
    check("@everyone and @here never ping", am.everyone is False)
    check("roles never ping", am.roles is False)
    check("arbitrary users never ping", am.users is False)
    check("replying to someone still notifies them, as before", am.replied_user is True)

    hostile = "@everyone @here <@123456789> <@!987654321> <@&555> read this"
    sent = handle_message_parameters(content=hostile, previous_allowed_mentions=am)
    wire = sent.payload.get("allowed_mentions") or {}
    check("on the wire, Discord is told to parse no mentions at all", wire.get("parse") == [])
    check("and no user or role ids are whitelisted",
          not wire.get("users") and not wire.get("roles"))

    # Slash-command follow-ups (the "Loading **<title>**..." line) are sent through an
    # interaction webhook, a different code path from channel messages. Build one exactly
    # as discord.Interaction.followup does and check it inherits the same policy.
    hook = discord.Webhook.from_state(
        data={"id": "1", "type": 3, "token": "t", "application_id": "1"},
        state=amy.bot._connection)
    check("slash-command follow-ups inherit the policy",
          getattr(hook._state, "allowed_mentions", None) is am)

finish("ALL SECURITY CHECKS PASSED")
