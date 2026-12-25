import io, os, sys, importlib.util
from collections import deque
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
# Resolve the project root from this file, so the suite runs from any checkout
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ); os.chdir(PROJ)
import discord, music, ui
from music import LoopMode

from _check import check, finish

def T(title="Song", dur=215, thumb=None, url="https://youtu.be/x", who="me"):
    return music.Track(title=title, query=url, duration=dur, requested_by=who, thumbnail=thumb)

print("=== Reply defaults ===")
r = ui.Reply()
check("all fields default to None", r.content is None and r.embed is None and r.view is None)
r2 = ui.Reply(content="hi")
check("content can be set alone", r2.content == "hi" and r2.embed is None)

print()
print("=== now_playing_embed ===")
e = ui.now_playing_embed(T(thumb="https://img/t.jpg"), queue_len=3,
                         loop_mode=LoopMode.QUEUE, volume=0.5)
check("title is the track title", e.title == "Song", e.title)
check("author says Now playing", e.author.name == "Now playing", e.author.name)
check("colour is OK-green", e.colour and e.colour.value == ui.COLOUR_OK, e.colour)
check("clickable url set for http source", e.url == "https://youtu.be/x", e.url)
check("thumbnail attached", e.thumbnail.url == "https://img/t.jpg", e.thumbnail.url)
names = {f.name: f.value for f in e.fields}
check("duration formatted", names.get("Duration") == "3:35", names)
check("volume shown as percent", names.get("Volume") == "50%", names)
check("queue length shown", names.get("Up next") == "3 track(s)", names)
check("loop shown when not off", names.get("Loop") == "queue", names)

e2 = ui.now_playing_embed(T(), loop_mode=LoopMode.OFF)
check("loop field hidden when off", "Loop" not in {f.name for f in e2.fields})
check("queue field hidden when empty", "Up next" not in {f.name for f in e2.fields})
check("no thumbnail when track has none", e2.thumbnail.url is None, e2.thumbnail.url)

ep = ui.now_playing_embed(T(), paused=True)
check("paused state in author", ep.author.name == "Paused", ep.author.name)
check("paused uses warn colour", ep.colour.value == ui.COLOUR_WARN)
es = ui.now_playing_embed(T(), stopped=True)
check("stopped state in author", es.author.name == "Playback finished", es.author.name)

print()
print("=== local file has no clickable url ===")
local = music.Track(title="song.mp3", query=r"C:\music\song.mp3", requested_by="me")
check("url omitted for filesystem path", ui.now_playing_embed(local).url is None)

print()
print("=== queued / playlist embeds ===")
q = ui.queued_embed(T(), position=4)
check("queued shows position", {f.name: f.value for f in q.fields}.get("Position") == "4")
check("queued author", q.author.name == "Added to queue", q.author.name)
pl = ui.playlist_embed("My Mix", added=50, skipped=133)
vals = {f.name: f.value for f in pl.fields}
check("playlist shows added", vals.get("Queued") == "50 track(s)", vals)
check("playlist shows skipped", "133" in vals.get("Skipped", ""), vals)
pl2 = ui.playlist_embed("Mix", added=5, skipped=0)
check("skipped field hidden when zero", "Skipped" not in {f.name for f in pl2.fields})

print()
print("=== queue_embed delegates to render_queue ===")
big = deque([T(title="t%d" % i) for i in range(1, 26)])
qe = ui.queue_embed(T(title="cur"), big, LoopMode.OFF, page=2)
check("page 2 uses absolute positions", "`11.`" in qe.description and "`20.`" in qe.description)
check("page indicator present", "page 2/3" in qe.description)

print()
print("=== Discord length limits respected ===")
long_title = "X" * 900
e3 = ui.now_playing_embed(T(title=long_title))
check("title clipped to 256", len(e3.title) <= ui.MAX_EMBED_TITLE, len(e3.title))
huge = deque([T(title="Y" * 200) for _ in range(200)])
qe2 = ui.queue_embed(None, huge, LoopMode.OFF, page=1)
check("description clipped to 4096", len(qe2.description) <= ui.MAX_EMBED_DESC, len(qe2.description))

print()
print("=== PlayerControls is a legal persistent view ===")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fakes import assert_isolated_db, isolate_db
isolate_db()            # before importing: the bot reads its DB at import time
spec = importlib.util.spec_from_file_location("amy", os.path.join(PROJ, "Amy_chatbot_V2.py"))
amy = importlib.util.module_from_spec(spec); sys.modules["amy"] = amy
spec.loader.exec_module(amy)
assert_isolated_db(amy)
# Whether the Shush button appears depends on whether TTS is set up - which a local .env can
# change. Pin both cases explicitly so the result never depends on the machine.
_real_speaker = amy.speaker
amy.speaker = object()                          # voice set up
voiced = list(amy.PlayerControls().children)
amy.speaker = None                              # voice not set up
v = amy.PlayerControls()
amy.speaker = _real_speaker
with_voice = [i.label for i in voiced]
check("with TTS set up there's a fifth button, Shush, at the end",
      with_voice == ["Previous", "Pause", "Skip", "Stop", "Shush"], with_voice)
check("Shush has a fixed custom_id (persistent buttons are matched by it)",
      getattr(voiced[-1], "custom_id", None) == "amy:shush", getattr(voiced[-1], "custom_id", None))
check("timeout is None (required for add_view)", v.timeout is None, v.timeout)
items = list(v.children)
check("without TTS: four buttons, no Shush", len(items) == 4, len(items))
check("every button has a custom_id",
      all(getattr(i, "custom_id", None) for i in items),
      [getattr(i, "custom_id", None) for i in items])
check("custom_ids are unique",
      len({i.custom_id for i in items}) == len(items))
labels = [i.label for i in items]
check("in order Previous, Pause, Skip, Stop", labels == ["Previous", "Pause", "Skip", "Stop"],
      labels)
check("Previous keeps its custom_id (persistent buttons are matched by it)",
      items[0].custom_id == "amy:previous", items[0].custom_id)
check("paused=True flips the Pause label to Resume",
      [i.label for i in amy.PlayerControls(paused=True).children][1] == "Resume")

print()
# The progress bar replaces the Duration field only while something is actually playing.
# On the finished card a position would be meaningless.
_t = music.Track(title="Song", query="https://youtu.be/x", duration=260, requested_by="me")

_live = ui.now_playing_embed(_t, elapsed=63)
_names = [f.name for f in _live.fields]
assert "Position" in _names, _names
assert "Duration" not in _names, "Position replaces Duration while playing"
_pos = [f for f in _live.fields if f.name == "Position"][0]
assert "1:03" in _pos.value and "4:20" in _pos.value, _pos.value
assert _pos.inline is False, "the bar needs full width to read as a scrubber"

_plain = ui.now_playing_embed(_t)
assert "Duration" in [f.name for f in _plain.fields], "no elapsed -> keep Duration"
assert "Position" not in [f.name for f in _plain.fields]

_done = ui.now_playing_embed(_t, stopped=True, elapsed=63)
assert "Position" not in [f.name for f in _done.fields], "finished card shows no position"

_live_stream = ui.now_playing_embed(
    music.Track(title="Radio", query="https://x.test/s", duration=None, requested_by="me"),
    elapsed=42)
_lp = [f for f in _live_stream.fields if f.name == "Position"][0]
assert "live" in _lp.value, _lp.value
print("now_playing progress bar: OK (replaces Duration, hidden when finished)")

print()
# Live end time: Discord renders <t:N:R> and counts down by itself between card redraws.
check("end_timestamp normal", music.end_timestamp(63, 260, 1000.0) == 1197)
check("end_timestamp rounds", music.end_timestamp(63.4, 260, 1000.0) == 1197
      and music.end_timestamp(63.6, 260, 1000.0) == 1196)
check("end_timestamp unknown duration is None",
      music.end_timestamp(5, None, 1000.0) is None and music.end_timestamp(5, 0, 1000.0) is None)
check("end_timestamp at/after end is None",
      music.end_timestamp(260, 260, 1000.0) is None and music.end_timestamp(300, 260, 1000.0) is None)


def _pos_value(**kw) -> str:
    return [f for f in ui.now_playing_embed(_t, **kw).fields if f.name == "Position"][0].value


_v = _pos_value(elapsed=63, now=1000.0)
check("playing card has Ends line", _v.endswith("\nEnds <t:1197:R>"), _v)
check("bar stays on first line", "1:03" in _v.split("\n")[0])
check("paused card has no Ends line", "<t:" not in _pos_value(elapsed=63, paused=True, now=1000.0))
check("live stream has no Ends line",
      "<t:" not in [f for f in _live_stream.fields if f.name == "Position"][0].value)
check("finished card has no timestamp",
      "<t:" not in str([f.value for f in ui.now_playing_embed(_t, stopped=True, elapsed=63, now=1000.0).fields]))
check("elapsed past end has no Ends line", "<t:" not in _pos_value(elapsed=999, now=1000.0))

print()
print("=== stranger-controlled text is escaped (web results, requester names) ===")
from types import SimpleNamespace as NS
BS = chr(92)
web = ui.search_web_embed("q", [
    NS(title="Evil](https://evil.example) [more", url="https://ok.example/a", snippet="**bold** ||spoiler||"),
    NS(title="Paren", url="https://ok.example/a_(b)", snippet=""),
    NS(title="Spacey", url="https://ok.example/a b", snippet=""),
    NS(title="Script", url="javascript:alert(1)", snippet=""),
])
d = web.description
line1 = d.split("\n")[0]
check("web title cannot close the link early (brackets removed, not merely escaped)",
      line1.count("](") == 1 and line1.endswith("](https://ok.example/a)") and "evil.example)" not in line1.split("](")[1]
      and line1.startswith("`1.` [Evil)(https://evil.example) (more]("), line1)
check("web snippet escaped (bold and spoiler)",
      BS + "*" + BS + "*bold" in d and BS + "|" + BS + "|spoiler" in d, d)
check("')' in a URL is percent-encoded", "](https://ok.example/a_(b%29)" in d, d)
check("a URL with whitespace is listed without a link", "[Spacey]" not in d and "`3.` Spacey" in d, d)
check("a non-http URL is listed without a link", "javascript:" not in d and "`4.` Script" in d, d)
check("safe_link_url: normal URL unchanged", ui.safe_link_url("https://a.b/c?d=1") == "https://a.b/c?d=1")
check("safe_link_url: a trailing newline is rejected", ui.safe_link_url("https://a.b/c\n") is None)
check("safe_link_url: empty/None rejected", ui.safe_link_url("") is None and ui.safe_link_url(None) is None)

NAME = "**x**||y||"
ESC_NAME = BS + "*" + BS + "*x" + BS + "*" + BS + "*" + BS + "|" + BS + "|y" + BS + "|" + BS + "|"
fields = {f.name: f.value for f in ui.now_playing_embed(T(who=NAME)).fields}
check("now playing 'Requested by' escaped", fields["Requested by"] == ESC_NAME, fields["Requested by"])
fields = {f.name: f.value for f in ui.queued_embed(T(who=NAME), 2).fields}
check("queued 'Requested by' escaped", fields["Requested by"] == ESC_NAME, fields["Requested by"])
check("a very long requester name stays within the field limit",
      len(ui._requester(T(who="*" * 5000))) <= ui.MAX_FIELD_VALUE)
check("...and its cut leaves no lone backslash (clipped, then escaped)",
      ui._requester(T(who="*" * 5000)).endswith(BS + "*\u2026"),
      ui._requester(T(who="*" * 5000))[-4:])
q = music.render_queue(T(who=NAME), deque([T(who=NAME)]), LoopMode.OFF)
check("/queue: requester names escaped (now playing and queued)", q.count(ESC_NAME) == 2 and NAME not in q, q)

long_links = [NS(title="r%d" % i, url="https://example.com/" + "a" * 900 + "/end", snippet="s")
              for i in range(6)]
desc = ui.search_web_embed("q", long_links).description
check("a web search too long for one message is cut between lines, never inside a link",
      len(desc) <= ui.MAX_EMBED_DESC and desc.count("https://") == desc.count("/end)") == 4 and desc.endswith("\n\u2026"),
      (len(desc), desc.count("https://"), desc.count("/end)")))
desc = ui.queue_embed(T(title="cur"), deque([T(title="t" * 600 + "END") for _ in range(10)]), LoopMode.OFF).description
check("a queue page too long for one message shows whole entries only",
      len(desc) <= ui.MAX_EMBED_DESC and desc.count("ttt") and desc.count("END") == desc.count(".` "), len(desc))
check("one huge line is still cut to the limit", len(ui._clip_lines("x" * 9000, 100)) == 100)

finish("ALL UI TESTS PASSED")
