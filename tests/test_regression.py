import io, os, sys, tempfile, importlib.util
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
# Resolve the project root from this file, so the suite runs from any checkout
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ); os.chdir(PROJ)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _fakes
from _fakes import assert_isolated_db, isolate_db
isolate_db()            # before the import: the bot reads settings from its DB at import time
spec = importlib.util.spec_from_file_location("amy", os.path.join(PROJ, "Amy_chatbot_V2.py"))
amy = importlib.util.module_from_spec(spec); spec.loader.exec_module(amy)

# Review M5: this suite used to run against the operator's real amy_memory.db. Its warm-up
# test then took the fallback branch whenever a non-default /model was saved, and wrote the
# default over the user's choice.
assert_isolated_db(amy)
print("test database isolated: OK (%s)" % os.path.basename(amy.db.path))

_dotenv_reads = []
_real_load, _fakes._real_load_dotenv = _fakes._real_load_dotenv, lambda *a, **kw: _dotenv_reads.append(a)
_env_file = os.path.join(tempfile.mkdtemp(prefix="amy_test_"), ".env")
with open(_env_file, "w", encoding="utf-8") as f:
    f.write("AMY_DOTENV_MARKER=1" + chr(10))
try:
    amy.load_dotenv(_env_file)
    assert not _dotenv_reads and "AMY_DOTENV_MARKER" not in os.environ, "FAIL a test import loaded a .env file"
    assert amy.dotenv_values(_env_file) == {}, "FAIL a test import read a .env file"
finally:
    _fakes._real_load_dotenv = _real_load
    os.remove(_env_file)
    os.rmdir(os.path.dirname(_env_file))
print("test settings isolated: OK (no .env is read)")

UID = 1234
amy.rate_limit_store.clear()
for i in range(amy.RATE_LIMIT_MAX):
    allowed, reset = amy.check_rate_limit(UID)
    assert allowed is True and reset == 0, "call %d should be allowed" % (i + 1)
allowed, reset = amy.check_rate_limit(UID)
assert allowed is False and 0 < reset <= amy.RATE_LIMIT_WINDOW
print("check_rate_limit: OK (%d allowed, next blocked, reset=%ds)" % (amy.RATE_LIMIT_MAX, reset))

amy.rate_limit_store.clear(); amy.voice_cmd_store.clear()
for _ in range(amy.RATE_LIMIT_MAX):
    amy.check_rate_limit(UID)
assert amy.check_rate_limit(UID)[0] is False
assert amy.check_voice_cooldown(UID)[0] is True, "voice bucket must be independent"
print("limiters are independent: OK")

amy.voice_cmd_store.clear()
for i in range(amy.VOICE_CMD_MAX):
    assert amy.check_voice_cooldown(UID)[0] is True
assert amy.check_voice_cooldown(UID)[0] is False
print("check_voice_cooldown: OK (%d allowed, next blocked)" % amy.VOICE_CMD_MAX)

amy.rate_limit_store.clear()
for _ in range(amy.RATE_LIMIT_MAX):
    amy.check_rate_limit(555)
assert amy.get_rate_limited_count() == 1
print("get_rate_limited_count: OK")

amy.rate_limit_store.clear(); amy.voice_cmd_store.clear()
amy.check_rate_limit(1); amy.check_voice_cooldown(2)
amy.rate_limit_store[1] = [0.0]      # far outside the window
amy.voice_cmd_store[2] = [0.0]
assert amy.prune_rate_limit_stores() == 2
assert 1 not in amy.rate_limit_store and 2 not in amy.voice_cmd_store
print("prune_rate_limit_stores: OK (expired entries dropped)")

assert amy.find_split_index("hello world", 2000) == 11
assert amy.find_split_index("x" * 2500, 1990) == 1990
assert amy.extract_model_names({"models": [{"model": "a:1"}]}) == ["a:1"]
assert amy.strip_think_tags("<think>hmm</think>Answer") == "Answer"
assert amy.get_display_text("<think>still going") == ""
print("earlier helpers (split/model-names/think-tags): OK")

# Conversation history is bounded in two places and both matter. Storage trims each
# channel to MAX_MEMORY_MESSAGES, and get_messages(limit=) bounds what is replayed to the
# model on top of that. The trim must keep the NEWEST messages but hand them back
# oldest-first, which is the easy thing to get backwards - reversed history would make Amy
# answer the wrong turn.
import tempfile
from database import DEFAULT_MAX_MESSAGES as MAX_MEMORY_MESSAGES, ConversationDB

_tmp = tempfile.mktemp(suffix=".db")
_db = ConversationDB(_tmp)
for i in range(MAX_MEMORY_MESSAGES + 20):
    _db.store_message(1, 99, "user" if i % 2 == 0 else "assistant", "msg-%03d" % i)

full = _db.get_messages(1, 99)
assert len(full) == MAX_MEMORY_MESSAGES,     "storage must trim to the cap: kept %d of %d" % (len(full), MAX_MEMORY_MESSAGES)
last = MAX_MEMORY_MESSAGES + 20 - 1
assert full[-1]["content"] == "msg-%03d" % last, "newest message lost: %s" % full[-1]
assert [m["content"] for m in full] == sorted(m["content"] for m in full),     "history must be chronological, not reversed"

win = _db.get_messages(1, 99, limit=4)
assert len(win) == 4, "limit not applied: %d" % len(win)
assert win == full[-4:], "limit must take the newest, in order: %s" % win
assert win[-1]["content"] == "msg-%03d" % last

assert _db.get_messages(1, 99, limit=999) == full, "limit larger than history"
assert _db.get_messages(1, 99, limit=0) == full, "limit=0 means no limit, not empty"
assert len(_db.get_messages(1, 99, limit=1)) == 1
assert _db.get_messages(1, 77, limit=4) == [], "unknown channel"
assert _db.get_stats()["total_messages"] >= MAX_MEMORY_MESSAGES
_db.conn.close(); os.remove(_tmp)
print("history window: OK (cap=%d, newest kept, chronological)" % MAX_MEMORY_MESSAGES)

assert amy.db.max_messages == amy.HISTORY_LIMIT,     "one knob only - the bot and the database must not disagree about history depth"
assert amy.HISTORY_LIMIT >= 2, "a window below 2 cannot hold one exchange"
assert isinstance(amy.OLLAMA_KEEP_ALIVE, str) and amy.OLLAMA_KEEP_ALIVE,     "keep_alive must be a non-empty string for the ollama client"
print("speed settings: history=%d, keep_alive=%r"
      % (amy.HISTORY_LIMIT, amy.OLLAMA_KEEP_ALIVE))

# The startup warm-up must never be able to stop the bot from coming online. Ollama not
# running is a normal state (it is a separate service), and the only cost of a failed
# warm-up is that the first reply loads the model itself, the way it always did.
import asyncio as _asyncio

_real_chat = amy.ollama.chat
_calls = []

def _fake_chat(*a, **kw):
    _calls.append(kw)
    return {"done": True}

amy.ollama.chat = _fake_chat
try:
    _asyncio.run(amy.model_manager.warm())
    assert len(_calls) == 1, "warm_model should issue exactly one request"
    assert _calls[0].get("messages") == [],         "preload must send no messages, or it generates a throwaway reply"
    assert _calls[0].get("keep_alive") == amy.OLLAMA_KEEP_ALIVE,         "the preload must carry keep_alive, else it unloads again in 5 minutes"

    def _boom(*a, **kw):
        raise ConnectionError("Ollama is not running")
    amy.ollama.chat = _boom
    _asyncio.run(amy.model_manager.warm())          # must log and return, not raise
    print("model warm-up: OK (empty preload, carries keep_alive, survives a dead Ollama)")
finally:
    amy.ollama.chat = _real_chat

# ---- Settings persist across restarts -------------------------------------------------
# /toggle and /model were plain globals, so a restart silently reverted an admin's choice.
_stmp = tempfile.mktemp(suffix=".db")
_sdb = ConversationDB(_stmp)
assert _sdb.get_setting("model") is None, "unset key must be None"
assert _sdb.get_setting("model", "fallback") == "fallback", "default not honoured"
assert _sdb.get_bool_setting("bot_enabled", True) is True, "bool default not honoured"
assert _sdb.get_bool_setting("bot_enabled", False) is False

_sdb.set_setting("model", "qwen3.5:7b")
assert _sdb.get_setting("model") == "qwen3.5:7b"
_sdb.set_setting("model", "llama3:8b")
assert _sdb.get_setting("model") == "llama3:8b", "second write must overwrite"
assert _sdb.conn.execute("SELECT COUNT(*) FROM settings WHERE key='model'").fetchone()[0] == 1,     "upsert must not leave duplicate rows"

for stored, expected in [("true", True), ("True", True), ("1", True), ("yes", True),
                         ("on", True), ("false", False), ("0", False)]:
    _sdb.set_setting("flag", stored)
    assert _sdb.get_bool_setting("flag", True) is expected,         "%r should read back as %s" % (stored, expected)

_sdb.set_bool_setting("bot_enabled", False)
assert _sdb.get_bool_setting("bot_enabled", True) is False

# Review L6: the docstring promised unrecognised values fall back to the default, but the
# code read anything unrecognised as False - a hand-edited "enabled" turned Amy OFF.
for stored, default, expected in [("enabled", True, True), ("maybe", True, True),
                                  ("maybe", False, False), ("on", False, True),
                                  ("off", True, False), ("", True, True)]:
    _sdb.set_setting("flag", stored)
    assert _sdb.get_bool_setting("flag", default) is expected, \
        "%r with default %s should read as %s" % (stored, default, expected)

# Reopening is what a restart actually does.
_sdb.conn.close()
_sdb2 = ConversationDB(_stmp)
assert _sdb2.get_setting("model") == "llama3:8b", "model lost across reopen"
assert _sdb2.get_bool_setting("bot_enabled", True) is False, "toggle lost across reopen"
_sdb2.conn.close(); os.remove(_stmp)
print("settings persistence: OK (upsert, bool parsing, survives reopen)")

assert amy.DEFAULT_MODEL, "a fallback model must exist for when a saved one is uninstalled"

# ---- Slash command errors reach the user ----------------------------------------------
# The command callbacks are unguarded, so without tree.error an unexpected exception
# leaves the interaction unanswered and the user sees "application did not respond".
from discord import app_commands as _ac
import discord as _dc

class _Resp:
    def __init__(self, done): self._d = done; self.sent = []
    def is_done(self): return self._d
    async def send_message(self, **kw): self._d = True; self.sent.append(("response", kw))
class _Follow:
    def __init__(self, sent): self.sent = sent
    async def send(self, **kw): self.sent.append(("followup", kw))
class _It:
    def __init__(self, deferred=False):
        self.response = _Resp(deferred)
        self.followup = _Follow(self.response.sent)
        self.command = type("C", (), {"name": "play"})()
        self.user = "tester"
        self.guild = type("G", (), {"name": "guild"})()

# @tree.error replaces CommandTree.on_error with the plain function, so the registered
# handler should be ours. Without it, unhandled errors are invisible to the user.
assert amy.tree.on_error is amy.on_app_command_error,     "tree.error is not registered: %r" % amy.tree.on_error

# A failed permission check already replied via deny(); re-reporting would double up.
_quiet = _It()
_asyncio.run(amy.on_app_command_error(_quiet, _ac.CheckFailure("denied")))
assert _quiet.response.sent == [], "CheckFailure must stay quiet: %s" % _quiet.response.sent

_boom = _ac.CommandInvokeError(amy.tree.get_command("play"), RuntimeError("kaboom"))

_fresh = _It()
_asyncio.run(amy.on_app_command_error(_fresh, _boom))
assert len(_fresh.response.sent) == 1, "user must be told something went wrong"
assert _fresh.response.sent[0][0] == "response", "should respond directly when not deferred"
assert _fresh.response.sent[0][1].get("ephemeral") is True, "errors stay private"

_deferred = _It(deferred=True)
_asyncio.run(amy.on_app_command_error(_deferred, _boom))
assert _deferred.response.sent[0][0] == "followup",     "after defer() it must follow up, not respond twice"

# An expired interaction token is normal; the handler must swallow it, having logged.
_dead = _It()
async def _raise(**kw):
    raise _dc.HTTPException(type("R", (), {"status": 404, "reason": "Not Found"})(), "gone")
_dead.response.send_message = _raise
_asyncio.run(amy.on_app_command_error(_dead, _boom))
print("slash error handler: OK (quiet on CheckFailure, replies once, survives a dead token)")

# ---- Queue survives a restart ---------------------------------------------------------
# The queue only ever lived in memory, so restarting threw away whatever was lined up.
import music as _music

_qtmp = tempfile.mktemp(suffix=".db")
_qdb = ConversationDB(_qtmp)
assert _qdb.load_player_state(1) is None, "nothing saved yet"
assert _qdb.saved_guild_ids() == []

_tracks = [_music.Track("T%d" % i, "https://youtu.be/%d" % i, 200 + i, "asker") for i in range(3)]
_qdb.save_player_state(1, [_music.track_to_dict(t) for t in _tracks],
                       loop_mode="queue", volume=0.4, voice_channel_id=555,
                       text_channel_id=777, resume_position=42.5)

_st = _qdb.load_player_state(1)
assert _st is not None
assert [_music.track_from_dict(x) for x in _st["tracks"]] == _tracks, "order or content changed"
assert _st["loop_mode"] == "queue" and abs(_st["volume"] - 0.4) < 1e-9
assert _st["voice_channel_id"] == 555 and _st["text_channel_id"] == 777
assert abs(_st["resume_position"] - 42.5) < 1e-9, "mid-track position must survive"

# Saving again replaces the snapshot; appending would grow the queue on every tick.
_qdb.save_player_state(1, [_music.track_to_dict(_tracks[0])], "off", 1.0, None, None, 0.0)
assert len(_qdb.load_player_state(1)["tracks"]) == 1, "second save must replace"
assert _qdb.conn.execute(
    "SELECT COUNT(*) FROM saved_queue WHERE guild_id=1").fetchone()[0] == 1, "stale rows left"

# Guilds must not bleed into each other.
_qdb.save_player_state(2, [_music.track_to_dict(_tracks[2])], "track", 0.9, 1, 2, 3.0)
assert sorted(_qdb.saved_guild_ids()) == [1, 2]
_qdb.clear_player_state(1)
assert _qdb.saved_guild_ids() == [2], "clearing one guild must not touch another"
assert _qdb.load_player_state(1) is None
assert len(_qdb.load_player_state(2)["tracks"]) == 1

# An empty queue clears rather than saving an empty snapshot to restore later.
_qdb.save_player_state(2, [], "off", 1.0, None, None, 0.0)
assert _qdb.load_player_state(2)["tracks"] == []
_qdb.clear_player_state(2)
assert _qdb.saved_guild_ids() == []

_qdb.conn.close(); os.remove(_qtmp)
print("queue persistence: OK (round trip, replace-not-append, per-guild isolation)")

assert amy.SNAPSHOT_INTERVAL > 0, "snapshots need a positive interval"
assert hasattr(amy, "snapshot_player") and hasattr(amy, "restore_player")
assert amy.snapshot_queues_task.seconds == amy.SNAPSHOT_INTERVAL,     "the task interval and the documented constant must agree"
print("snapshot task: OK (every %ds)" % amy.SNAPSHOT_INTERVAL)

# ---- Per-model reasoning mode ---------------------------------------------------------
# The pure helpers (think modes, reasoning detection) are tested in test_llm.py, which
# imports llm.py on its own. Only the bot's own configuration is checked here.
assert amy.OLLAMA_THINK in amy.THINK_MODES, "the configured default must be a valid mode"
print("configured think mode is valid: OK (%s)" % amy.OLLAMA_THINK)

assert 0 < amy.models.PROBE_MAX_TOKENS <= 1024, "the probe must stay cheap"
assert 0 < amy.models.PROBE_TIMEOUT <= 120, "the probe must stay bounded - /model used to be instant"
print("probe bounds: OK (<=%d tokens, <=%.0fs)" % (amy.models.PROBE_MAX_TOKENS, amy.models.PROBE_TIMEOUT))

# ---- The prompt must not promise tools that aren't offered -----------------------------
# With search off, the old prompt still said she had a working search tool - and she acted
# on it, answering current-events questions from memory in 9 of 9 runs without once saying
# she couldn't check.
assert "Knowledge:" not in amy.BASE_SYSTEM_PROMPT, "the base must not carry a knowledge block"
_on = amy.build_system_prompt(amy.BASE_SYSTEM_PROMPT, True)
_off = amy.build_system_prompt(amy.BASE_SYSTEM_PROMPT, False)
assert "working web_search" in _on
assert "working web_search" not in _off, "must not promise a tool that isn't offered"
assert "Never claim to have searched" in _off
assert _on.count("Knowledge:") == 1 and _off.count("Knowledge:") == 1
for _p in (_on, _off):
    assert "Remember: You are here" in _p, "the persona must survive assembly"
    assert _p.startswith("You are Amy"), "the opening must stay put"
assert amy.system_prompt == (_on if amy.WEB_SEARCH else _off),     "the live prompt must match the running configuration"
# Same rule for actions: chat can't run slash commands or keep reminders. The old prompt said
# "Execute commands when instructed" and "Manage schedules, reminders" - inviting her to say
# "done, playing it now" when nothing happened.
_base = amy.BASE_SYSTEM_PROMPT.lower()
assert "execute commands" not in _base and "reminder" not in _base, \
    "the prompt must not promise actions chat can't perform"
assert ("you cannot remind anyone at a later time, set alarms, or keep a calendar or task list, "
        "and no slash command does either") in _base and "organized" not in _base, \
    "the prompt must say she keeps no calendar and sends no reminders"
assert "cannot run bot actions" in _base and "/play" in _base, \
    "the prompt must send her to the slash command instead"
print("system prompt: OK (claims match the tools actually offered)")

# ---- The prompt names the bans concretely (live feedback: too much, too energetic) ------
# qwen3.5:2b ignored "only ask when needed": it closed every reply with an offer of help or
# "How is your day going?", opened with "Hello!", and invented /start. Explicit bans and a
# list of REAL commands follow better; calm_reply is the net underneath.
import re
assert "exclamation" in _base, "the prompt must ban exclamation marks"
assert "never open with a greeting" in _base, "the prompt must ban greeting openers"
assert "how their day is going" in _base, "the prompt must ban asking the user how they are"
assert "anything else i can help with" in _base, "the prompt must ban closing offers of help"
assert "i'm at your service" not in _base, "the quoted example was being parroted"
_real_cmds = {c.name for c in amy.tree.get_commands()}
_named = set(re.findall(r"(?:^|(?<=\s))/([a-z]+)", amy.BASE_SYSTEM_PROMPT))   # "and/or", URLs don't count
assert _named and _named <= _real_cmds, "the prompt names commands that don't exist: %s" % (_named - _real_cmds)
assert {"join", "leave", "play", "skip", "loop", "queue", "volume", "shush", "say", "help"} <= _named
assert "never name a command that is not in this list" in _base
assert _on.rstrip().endswith("respect their time.") and _on.index("Knowledge:") < _on.index("Remember: You are here")
print("system prompt bans: OK")

# ---- Reply language (live 2026-12-02) ----------------------------------------------------
# Asked "Can you speak in Vietnamese?", qwen3.5:2b replied in Indonesian and claimed it spoke
# only Indonesian. The prompt had no language rule at all; the TTS just read what it got.
assert "same language as the user's latest message" in _base, "the prompt must ask for the user's language"
assert "vietnamese is not indonesian" in _base, "the prompt must tell Vietnamese from Indonesian"
assert "never claim you can speak only one language" in _base
print("system prompt language: OK")

# ---- Review M4: a failed warm-up must not lose the admin's saved /model choice ---------
# warm_model used to treat ANY preload failure as "the saved model was uninstalled", switch
# to the default, and persist that. Ollama simply not being up yet at login was enough to
# erase the choice - and a slow warm-up that failed after an admin's /model reverted it.
# startup_model_choice itself is tested in test_llm.py; this checks the bot acts on it.
D = amy.DEFAULT_MODEL

_real_chat, _real_list = amy.ollama.chat, amy.ollama.list
_real_model = amy.model_manager.current


def _dead_chat(*a, **kw):
    raise ConnectionError("Ollama is not running")


def _scenario(installed, label):
    """Run startup verification for a saved non-default model; return (active, stored)."""
    amy.db.set_setting("model", "big:7b")
    amy.model_manager.current = "big:7b"
    amy.ollama.chat = _dead_chat

    def _list(*a, **kw):
        if installed is None:
            raise ConnectionError("Ollama is not running")
        return {"models": [{"model": m} for m in installed]}

    amy.ollama.list = _list
    _asyncio.run(amy.model_manager.verify_restored())
    return amy.model_manager.current, amy.db.get_setting("model")


try:
    active, stored = _scenario(None, "Ollama down")
    assert active == "big:7b", "Ollama down at startup must not switch models: %s" % active
    assert stored == "big:7b", "Ollama down at startup must not rewrite the setting: %s" % stored

    active, stored = _scenario(["big:7b", D], "installed, failed to load")
    assert active == "big:7b", "a transient load failure must not switch models: %s" % active
    assert stored == "big:7b"

    active, stored = _scenario([D], "really uninstalled")
    assert active == D, "a model Ollama confirms is gone falls back for this run: %s" % active
    assert stored == "big:7b", \
        "the fallback is in memory only - reinstalling the model must bring the choice back"

    # warm is a plain preload now: whatever happens, it never changes the active model.
    # Warm a DIFFERENT model than the active one - warming the active one can't reveal a
    # warm() that quietly sets current = target, because nothing would visibly change.
    amy.model_manager.current = "chosen:1"
    amy.ollama.chat = _dead_chat
    ok = _asyncio.run(amy.model_manager.warm("other:2"))
    assert ok is False, "a failed preload reports failure"
    assert amy.model_manager.current == "chosen:1",         "warm must never switch models (failed load): %s" % amy.model_manager.current
    amy.ollama.chat = lambda **kw: {"done": True}
    assert _asyncio.run(amy.model_manager.warm("other:2")) is True
    assert amy.model_manager.current == "chosen:1",         "warm must never switch models (successful load): %s" % amy.model_manager.current
    amy.ollama.chat = _dead_chat                # the next scenario needs loads to fail

    # An admin who switches while startup verification is still running must win. Simulate
    # it by switching from inside the (slow) Ollama listing call.
    amy.db.set_setting("model", "big:7b")
    amy.model_manager.current = "big:7b"

    def _list_while_admin_switches(*a, **kw):
        amy.model_manager.current = "admins:pick"
        return {"models": [{"model": D}]}

    amy.ollama.list = _list_while_admin_switches
    _asyncio.run(amy.model_manager.verify_restored())
    assert amy.model_manager.current == "admins:pick", \
        "startup fallback must not overwrite a /model made meanwhile: %s" % amy.model_manager.current
    print("verify_restored_model: OK (keeps the choice unless Ollama confirms it is gone)")
finally:
    amy.ollama.chat, amy.ollama.list = _real_chat, _real_list
    amy.model_manager.current = _real_model

from _check import check

_saved_state = (amy.ollama.chat, amy.ollama.list, amy.model_manager.current,
                amy.model_manager.warmup_task, amy.db.get_setting("model"))
try:
    amy.db.set_setting("model", "saved:1")
    _restored = amy.models.ModelManager(amy.db, "default:1", "false", "30m")
    check("a saved /model choice is restored after a restart",
          _restored.current == "saved:1", _restored.current)

    async def _two_startup_checks():
        amy.model_manager.warmup_task = None
        amy.model_manager.start_startup_check()
        first = amy.model_manager.warmup_task
        amy.model_manager.start_startup_check()
        second = amy.model_manager.warmup_task
        await _asyncio.gather(first, second)
        return first is second

    amy.ollama.chat = lambda **kw: {"done": True}
    check("on_ready firing again (failed RESUME) starts no second check while one runs",
          _asyncio.run(_two_startup_checks()))

    def _down(*a, **kw):
        raise ConnectionError("down")

    amy.ollama.chat = _down
    amy.ollama.list = lambda: {"models": [{"model": "unsure:1"}]}
    amy.db.set_setting("think_mode:unsure:1", "true")

    async def _unverified_switch():
        await amy.model_manager.switch("unsure:1")
        await amy.model_manager.warmup_task

    _asyncio.run(_unverified_switch())
    check("an unverified probe records no guess over the known think mode",
          amy.db.get_setting("think_mode:unsure:1") == "true",
          amy.db.get_setting("think_mode:unsure:1"))
finally:
    (amy.ollama.chat, amy.ollama.list, amy.model_manager.current,
     amy.model_manager.warmup_task) = _saved_state[:4]
    amy.db.set_setting("model", _saved_state[4] or "")

# ---- Review M8: the /model probe's decisions, offline -----------------------------------
# These used to be reachable only through a live Ollama, in a network-tier suite that
# reported success when Ollama was missing. A scripted fake Ollama makes them deterministic.
LEAK = "Okay, the user wants to know what 2 + 2 is. Let me think about that."
# judge_probe_reply itself is tested in test_llm.py; this drives the probe end to end.

_m8_saved = (amy.ollama.chat, amy.ollama.list, amy.model_manager.think_default,
             amy.model_manager.current)


def _scripted(replies, calls):
    """A fake ollama.chat answering per `think` value; a raise-able Exception is raised."""
    def chat(model=None, messages=None, think="unset", keep_alive=None, options=None, **kw):
        calls.append({"model": model, "messages": messages, "think": think,
                      "keep_alive": keep_alive})
        reply = replies.get(think, ("", ""))
        if isinstance(reply, Exception):
            raise reply
        content, thinking = reply
        return {"message": {"content": content, "thinking": thinking}}
    return chat


try:
    amy.model_manager.think_default = "false"
    for replies, want, want_calls, label in [
        ({False: ("2 + 2 = 4.", "")}, "false", [False], "clean under the default"),
        ({False: (LEAK, ""), None: ("4", "")}, "auto", [False, None], "leaks, then clean"),
        ({False: (LEAK, ""), None: ("", "reasoning")}, "auto", [False, None],
         "leaks, then keeps reasoning separate"),
        ({False: (LEAK, ""), None: (LEAK, "")}, None, [False, None], "leaks either way"),
        ({False: ConnectionError("down")}, None, [False], "Ollama unreachable"),
    ]:
        calls = []
        amy.ollama.chat = _scripted(replies, calls)
        got = _asyncio.run(amy.model_manager.probe_think_mode("m:1"))
        assert got == want, "%s: probe returned %r, wanted %r" % (label, got, want)
        assert [c["think"] for c in calls] == want_calls, \
            "%s: tried %r" % (label, [c["think"] for c in calls])
        assert all(c["keep_alive"] == amy.models.PROBE_KEEP_ALIVE for c in calls), \
            "the probe must not hold a rejected candidate for the long keep-alive"

    # With OLLAMA_THINK already "auto", the probe used to try "auto" twice - wasting up to a
    # full timeout on a model that fails it.
    amy.model_manager.think_default = "auto"
    calls = []
    amy.ollama.chat = _scripted({None: (LEAK, "")}, calls)
    assert _asyncio.run(amy.model_manager.probe_think_mode("m:1")) is None
    assert len(calls) == 1, "each mode is tried once, not %d times" % len(calls)
    print("probe_think_mode: OK (accepts, falls back, gives up, never repeats a mode)")

    # switch_model: release the outgoing model FIRST, then probe, then record the result.
    amy.model_manager.think_default = "false"
    amy.model_manager.current = amy.DEFAULT_MODEL
    calls = []
    amy.ollama.chat = _scripted({False: (LEAK, ""), None: ("4", "")}, calls)
    amy.ollama.list = lambda: {"models": [{"model": amy.DEFAULT_MODEL}, {"model": "big:4b"}]}

    async def _switch():
        out = await amy.model_manager.switch("big:4b")
        if amy.model_manager.warmup_task is not None:
            await amy.model_manager.warmup_task           # let the post-switch warm-up finish here
        return out

    out = _asyncio.run(_switch())
    first = calls[0]
    assert first["model"] == amy.DEFAULT_MODEL and first["messages"] == [] \
        and first["keep_alive"] == 0, \
        "the old model must be released before anything else loads: %r" % first
    probes = [c for c in calls[1:] if c["messages"]]
    assert probes and all(c["model"] == "big:4b" for c in probes), probes
    assert amy.model_manager.current == "big:4b"
    assert amy.db.get_setting("model") == "big:4b", "the switch must persist"
    assert amy.db.get_setting("think_mode:big:4b") == "auto", "the probed mode must persist"
    assert amy.model_manager.think_mode_for("big:4b") == "auto"
    assert "auto" in out, "the admin is told this model needs a different mode: %r" % out

    calls.clear()
    out = _asyncio.run(amy.model_manager.switch("not:installed"))
    assert "not found" in out and calls == [], \
        "an unknown model is refused before anything is loaded or released"
    assert amy.model_manager.current == "big:4b", "a refused switch changes nothing"
    print("switch_model: OK (releases first, probes, persists, refuses unknown models)")
finally:
    (amy.ollama.chat, amy.ollama.list, amy.model_manager.think_default,
     amy.model_manager.current) = _m8_saved

# ---- /model shows progress: switching -> loading -> warming -> ready, in one message ------
# The probe loads the model, which can take minutes on a big one, and the admin used to stare
# at "thinking". The texts are pure helpers; switch() reports the first two stages through an
# optional callback; slash_model edits ONE message and closes it when the warm-up ends.
from _fakes import Interaction as _FakeInteraction, Member as _FakeMember, Guild as _FakeGuild
_sp = amy.models.switch_progress_text


def _pg_texts():
    assert _sp("switching", "b:4", "a:2") == "\U0001F9E0 Switching to `b:4`... releasing `a:2`", _sp("switching", "b:4", "a:2")
    assert _sp("switching", "b:4") == "\U0001F9E0 Switching to `b:4`..."
    assert _sp("switching", "b:4", "b:4") == "\U0001F9E0 Switching to `b:4`...", "same model: nothing to release"
    assert _sp("switching", "b:4", "") == "\U0001F9E0 Switching to `b:4`..."
    assert _sp("loading", "b:4") == ("⏳ Loading `b:4` into memory... "
                                     "(this can take a while on a big model)"), _sp("loading", "b:4")
    try:
        _sp("nonsense", "b:4")
        raise AssertionError("an unknown stage must raise")
    except ValueError:
        pass
    assert amy.models.ready_line(True, 3.14159) == "✅ Ready (loaded in 3.1s)", amy.models.ready_line(True, 3.14159)
    assert amy.models.ready_line(False, 3.1) == "⚠️ Couldn't preload it; the first reply will be slower"
    assert amy.models.WARMING_LINE == "⏳ Warming up..."
    print("switch progress texts: OK")


try:
    _pg_texts()
except Exception as _pg_err:      # keep the runner's FAIL line
    print("FAIL /model progress texts: %s" % (_pg_err,))
    raise

_pg_saved = (amy.ollama.chat, amy.ollama.list, amy.model_manager.think_default,
             amy.model_manager.current, amy.model_manager.warmup_task)


def _pg_setup(warm_fails=False, delay=0.0, gate=None):
    """
    A fake Ollama where big:4b probes clean under 'false'. Its warm-up can fail, take `delay`
    seconds, or block until the test sets `gate` (a threading.Event): overlap tests use the
    gate, so they depend on ordering and not on timing.
    """
    amy.model_manager.think_default = "false"
    amy.model_manager.current = "old:1"
    amy.ollama.list = lambda: {"models": [{"model": "old:1"}, {"model": "big:4b"},
                                          {"model": "other:2"}]}

    def chat(model=None, messages=None, think="unset", keep_alive=None, options=None, **kw):
        if messages == [] and keep_alive != 0:         # the warm-up preload
            if gate is not None:
                gate.wait(10)           # a safety net only; the tests set it
            if delay:
                _time.sleep(delay)
            if warm_fails:
                raise ConnectionError("down")
        return {"message": {"content": "2 + 2 = 4.", "thinking": ""}}
    amy.ollama.chat = chat


import time as _time
try:
    # switch(): progress is called in order, before the slow work it announces
    _pg_setup()
    seen = []
    order = []
    real_probe = amy.model_manager.probe_think_mode

    async def _watch_probe(n):
        order.append("probe")
        return await real_probe(n)
    amy.model_manager.probe_think_mode = _watch_probe

    async def _cb(text):
        seen.append(text)
        order.append("progress")

    async def _sw():
        out = await amy.model_manager.switch("big:4b", _cb)
        await amy.model_manager.warmup_task
        return out
    out = _asyncio.run(_sw())
    del amy.model_manager.probe_think_mode
    assert seen == [_sp("switching", "big:4b", "old:1"), _sp("loading", "big:4b")], seen
    assert order == ["progress", "progress", "probe"], \
        "both stages must be shown before the probe starts: %r" % order
    assert "Model switched to `big:4b`" in out and "Warming" not in out, out

    # no progress for the no-name, not-found and unreachable answers
    seen.clear()
    assert "Current model" in _asyncio.run(amy.model_manager.switch("", _cb))
    assert "not found" in _asyncio.run(amy.model_manager.switch("nope:0", _cb))
    amy.ollama.list = lambda: (_ for _ in ()).throw(ConnectionError("down"))
    assert "Could not reach" in _asyncio.run(amy.model_manager.switch("big:4b", _cb))
    assert seen == [], "answers that are not a switch must not show progress: %r" % seen

    # a progress callback that blows up must not break the switch
    _pg_setup()

    async def _bad_cb(text):
        raise RuntimeError("edit failed")
    out = _asyncio.run(amy.model_manager.switch("big:4b", _bad_cb))
    assert "Model switched to `big:4b`" in out and amy.model_manager.current == "big:4b"
    print("switch(progress): OK (in order, before the probe, silent for non-switches, never fatal)")

    # slash_model end to end
    import datetime as _dt
    import threading as _threading
    import discord as _discord
    import aiohttp as _aiohttp
    _gone = _discord.HTTPException(type("R", (), {"status": 404, "reason": "x"})(), "gone")

    async def _run_slash(name, warm_fails=False, delay=0.0, edit_raises=None, edit_after=0,
                         gate=None, on_edit=None, age=0.0):
        _pg_setup(warm_fails, delay, gate)
        _who = _FakeMember(1)
        it = _FakeInteraction(_who, _FakeGuild(1, _who))
        it.edit_raises, it.edit_raises_after, it.on_edit = edit_raises, edit_after, on_edit
        it.created_at = _discord.utils.utcnow() - _dt.timedelta(seconds=age)
        try:
            await amy.slash_model.callback(it, name)
        finally:
            if gate is not None:
                gate.set()          # never leave a warm-up thread waiting
        return it
    amy.model_manager.warmup_task = None
    it = _asyncio.run(_run_slash("big:4b"))
    base = "\U0001F9E0 Model switched to `big:4b`"
    e = it.original_edits
    assert e[0] == _sp("switching", "big:4b", "old:1"), e
    assert e[1] == _sp("loading", "big:4b"), e
    assert e[2] == base + "\n⏳ Warming up...", e
    assert e[3].startswith(base + "\n✅ Ready (loaded in ") and e[3].endswith("s)"), e
    assert len(e) == 4 and it.sent == [], "one message, edited in place: %r %r" % (e, it.sent)

    it = _asyncio.run(_run_slash("big:4b", warm_fails=True))
    assert it.original_edits[-1] == base + "\n⚠️ Couldn't preload it; the first reply will be slower", \
        it.original_edits
    assert "Ready" not in "".join(it.original_edits)

    # the plain answers stay one ordinary message
    it = _asyncio.run(_run_slash(""))
    assert it.original_edits == [] and "Current model" in it.sent[0].content, (it.original_edits, it.sent)
    it = _asyncio.run(_run_slash("nope:0"))
    assert it.original_edits == [] and "not found" in it.sent[0].content

    # every edit failing, whatever the error: the answer still arrives as the normal reply
    for _exc in (_gone, _asyncio.TimeoutError(), _aiohttp.ClientError("reset")):
        it = _asyncio.run(_run_slash("big:4b", edit_raises=_exc))
        assert amy.model_manager.current == "big:4b"
        assert it.original_edits == [] and base in it.sent[0].content, \
            (type(_exc).__name__, it.original_edits, it.sent)

    # the first edits work, then they stop: the message is stuck on "Loading", so the RESULT
    # (with its reasoning note) must still reach the user, as a normal reply
    for _exc in (_gone, _asyncio.TimeoutError()):
        it = _asyncio.run(_run_slash("big:4b", edit_raises=_exc, edit_after=2))
        assert len(it.original_edits) == 2 and amy.model_manager.current == "big:4b", it.original_edits
        assert len(it.sent) == 1 and it.sent[0].content == base, \
            "the result must be delivered when edits fail after the first: %r" % it.sent
    # ... and when only the final (Ready) edit fails, nothing is sent twice
    it = _asyncio.run(_run_slash("big:4b", edit_raises=_gone, edit_after=3))
    assert len(it.original_edits) == 3 and it.sent == [], (it.original_edits, it.sent)

    # a second /model while the first is warming: no stale "Ready". The newer switch runs INSIDE
    # the edit that posts "Warming up...", i.e. after the first handler has its task but before
    # it waits; the gate keeps both warm-ups unfinished until then (no sleeps, no polling).
    async def _newer_switch(target_models, gate):
        async def hook(content):
            if content.endswith(amy.models.WARMING_LINE):
                for m in target_models:
                    await amy.model_manager.switch(m)
                gate.set()
        return hook
    for _later, _label in ((["other:2"], "another model"), (["other:2", "big:4b"], "the same model")):
        _g = _threading.Event()
        _hook = _asyncio.run(_newer_switch(_later, _g))
        it = _asyncio.run(_run_slash("big:4b", gate=_g, on_edit=_hook))
        assert it.original_edits[-1] == base + "\nℹ️ Another model was chosen meanwhile.", \
            (_label, it.original_edits[-1])

    # the elapsed time is the real warm-up time, not a placeholder (a lower bound: never flaky)
    it = _asyncio.run(_run_slash("big:4b", delay=0.3))
    _secs = float(it.original_edits[-1].split("loaded in ")[1].rstrip("s)"))
    assert _secs >= 0.3, "the Ready line must show the warm-up's own duration: %r" % it.original_edits[-1]

    # the wait for Ready is bounded by the interaction token, then says "still loading"
    assert amy.models.wait_budget(0) == amy.models.WARM_WAIT_TIMEOUT
    assert amy.models.wait_budget(amy.models.INTERACTION_TOKEN_LIFE - 100) == 100
    assert amy.models.wait_budget(amy.models.INTERACTION_TOKEN_LIFE + 5) == 0.0
    _g = _threading.Event()

    async def _release_at_end(content):
        if content.endswith(amy.models.WARM_TIMEOUT_LINE):
            _g.set()
    it = _asyncio.run(_run_slash("big:4b", gate=_g, on_edit=_release_at_end,
                                 age=amy.models.INTERACTION_TOKEN_LIFE + 5))
    assert it.original_edits[-1] == base + "\n" + amy.models.WARM_TIMEOUT_LINE, it.original_edits[-1]

    # wait_ready itself is bounded, and giving up does not cancel the load
    async def _bounded():
        _g2 = _threading.Event()
        _pg_setup(gate=_g2)
        await amy.model_manager.switch("big:4b")
        task = amy.model_manager.warmup_task
        line = await amy.model_manager.wait_ready("big:4b", task, timeout=0.05)
        assert line == amy.models.WARM_TIMEOUT_LINE, line
        _g2.set()
        assert await task is True and not task.cancelled(), "a timed-out wait must not cancel the load"
    _asyncio.run(_bounded())
    print("slash_model progress: OK (stages, Ready, failed warm-up, plain answers, failed edits, newer switch)")
except BaseException as _pg_err:    # any failure (even a CancelledError) in the block above, so the runner sees a FAIL line
    print("FAIL /model progress: %s" % (_pg_err,))
    raise
finally:
    (amy.ollama.chat, amy.ollama.list, amy.model_manager.think_default,
     amy.model_manager.current, amy.model_manager.warmup_task) = _pg_saved
    amy.model_manager.__dict__.pop("probe_think_mode", None)

# ---- a chat reply uses the ACTIVE model and that model's reasoning mode ----------------
# The per-model think setting is the rule that keeps qwen3:4b from pasting its reasoning into
# Discord, but nothing exercised the one place it's applied: chat_streaming's call to
# ollama.chat. Drive a whole reply against a fake stream and look at what was sent.
class _FakeMsg:
    def __init__(self):
        self.edits = []
        self.channel = self

    async def edit(self, content=None, **kw):
        self.edits.append(content)

    async def send(self, content=None, **kw):
        return self


_chat_calls = []


def _fake_stream(**kw):
    _chat_calls.append(kw)
    return iter([{"message": {"content": "Four."}, "done": True, "done_reason": "stop"}])


_saved_chat = (amy.ollama.chat, amy.model_manager.current, amy.WEB_SEARCH)
amy.ollama.chat = _fake_stream
amy.WEB_SEARCH = False                      # no tool pass; this is about the plain reply
try:
    amy.db.set_setting("think_mode:needs:auto", "auto")
    amy.model_manager.current = "needs:auto"
    _msg = _FakeMsg()
    _returned = _asyncio.run(amy.chat_streaming("what is 2+2", "srv", 4242, _msg))
    assert _returned == "Four.", \
        "chat_streaming must hand back what it said, so it can be spoken: %r" % (_returned,)
    assert _chat_calls and _chat_calls[-1]["model"] == "needs:auto",         "the reply must use the active model: %r" % (_chat_calls[-1:],)
    assert _chat_calls[-1]["think"] is None,         "a model recorded as 'auto' must be sent think=None, not the global default: %r"         % _chat_calls[-1]["think"]
    assert _chat_calls[-1]["keep_alive"] == amy.OLLAMA_KEEP_ALIVE
    assert _msg.edits[-1] == "Four.", "the reply reaches the message: %r" % _msg.edits[-1:]

    amy.model_manager.current = "never:probed"      # nothing recorded -> configured default
    _asyncio.run(amy.chat_streaming("again", "srv", 4242, _FakeMsg()))
    assert _chat_calls[-1]["model"] == "never:probed"
    assert _chat_calls[-1]["think"] is amy.think_value(amy.OLLAMA_THINK),         "an unprobed model falls back to OLLAMA_THINK: %r" % _chat_calls[-1]["think"]
    print("chat_streaming: OK (active model, its own reasoning mode, reply delivered)")
finally:
    amy.ollama.chat, amy.model_manager.current, amy.WEB_SEARCH = _saved_chat

# ---- chat_streaming end to end: tool round, empty answers, overflow, a dead Ollama -----------
# Only the plain reply was driven before; the second pass after a tool call, the empty-answer
# explanations and the error path were exercised by nothing.
import httpx as _httpx


class _Msg2(_FakeMsg):
    def __init__(self):
        super().__init__()
        self.sent = []
        self.first = self

    async def send(self, content=None, **kw):
        nxt = _Msg2()
        nxt.first = self.first
        self.first.sent.append(nxt)
        return nxt


def _drive(script, user="q", search=False, chan=4343, people_note=""):
    """Run chat_streaming over scripted streams (one list of chunks, or an exception, per pass)."""
    calls = []

    def fake_chat(**kw):
        calls.append(kw)
        step = script[len(calls) - 1]
        if isinstance(step, Exception):
            raise step
        return iter(step)

    saved = (amy.ollama.chat, amy.WEB_SEARCH)
    amy.ollama.chat, amy.WEB_SEARCH = fake_chat, search
    try:
        msg = _Msg2()
        out = _asyncio.run(amy.chat_streaming(user, "srv", chan, msg, people_note=people_note))
    finally:
        amy.ollama.chat, amy.WEB_SEARCH = saved
    return out, msg, calls


def _chunk(content="", reason=None, tool_calls=None):
    m = {"content": content}
    if tool_calls:
        m["tool_calls"] = tool_calls
    c = {"message": m}
    if reason:
        c["done_reason"] = reason
    return c


# empty answer, token ceiling vs ordinary stop
_out, _m, _ = _drive([[_chunk("", "length")]])
assert _out == amy.llm.OUT_OF_ROOM_MESSAGE and _m.edits[-1] == _out, "FAIL length: %r" % _m.edits[-1:]
_out, _m, _ = _drive([[_chunk("<think>hm</think>", "stop")]])
assert _out == amy.llm.NO_ANSWER_MESSAGE, "FAIL stop: %r" % _out
# overflow: a long reply is split over several messages, nothing lost
_long = "word " * 900
_out, _m, _ = _drive([[_chunk(_long, "stop")]])
assert len(_m.sent) >= 2 and _m.edits[-1] != "", "FAIL overflow: %d extra messages" % len(_m.sent)
_pages = [_m.edits[-1]] + [s.edits[-1] for s in _m.sent]
assert "".join(_pages) == _out and all(len(p) <= 2000 for p in _pages), "FAIL overflow pages"
# Ollama unreachable: the apology, nothing stored for the unanswered question, None returned
_out, _m, _ = _drive([_httpx.ConnectError("down")], user="lost question", chan=4344)
assert _out is None and _m.edits[-1] == amy.CHAT_ERROR_MESSAGE, "FAIL connect error: %r" % _m.edits
assert all(x["content"] != "lost question" for x in amy.db.get_messages("srv", 4344, limit=50)), \
    "FAIL error path must pop the stored question"

import threading


def _overlap(second_fails):
    second_done = threading.Event()

    def fake_chat(**kw):
        if kw["messages"][-1]["content"] == "first question":
            assert second_done.wait(20), "the second reply never finished"
            raise _httpx.ConnectError("down")
        if second_fails:
            raise _httpx.ConnectError("down")
        return iter([_chunk("second answer", "stop")])

    async def second():
        try:
            return await amy.chat_streaming("second question", "srv", 4346, _Msg2())
        finally:
            second_done.set()

    async def both():
        return await _asyncio.gather(amy.chat_streaming("first question", "srv", 4346, _Msg2()), second())

    amy.db.clear_channel("srv", 4346)
    amy.db.store_message("srv", 4346, "user", "earlier question")
    amy.db.store_message("srv", 4346, "assistant", "earlier answer")
    saved = (amy.ollama.chat, amy.WEB_SEARCH)
    amy.ollama.chat, amy.WEB_SEARCH = fake_chat, False
    try:
        replies = _asyncio.run(both())
    finally:
        amy.ollama.chat, amy.WEB_SEARCH = saved
    return replies, [x["content"] for x in amy.db.get_messages("srv", 4346, limit=50)]


_replies, _kept = _overlap(second_fails=False)
assert _replies == [None, "second answer"], "FAIL overlap: %r" % (_replies,)
assert _kept == ["earlier question", "earlier answer", "second question", "second answer"], \
    "FAIL a failed reply must remove its own question only: %r" % _kept
_replies, _kept = _overlap(second_fails=True)
assert _replies == [None, None] and _kept == ["earlier question", "earlier answer"], \
    "FAIL two failed replies must remove their two questions: %r %r" % (_replies, _kept)
print("overlapping replies: OK (a failed one removes its own question only)")

# ---- Closed event loop mid-reply (live 2026-12-05) -----------------------------------------
# Amy stopped mid-reply: the streaming thread hit "Event loop is closed",
# logged it as "Streaming error" with a traceback at ERROR, and its finally raised again. Now
# the thread stops pulling the stream and returns quietly. The loop proxy refuses everything
# after the 2nd chunk, as a closed loop would, and hands the consumer one sentinel so this
# test can finish (in a real shutdown nobody is waiting).
import logging as _logging


class _ClosingLoop:
    def __init__(self, real):
        self.real, self.closed, self.unblocked = real, False, False

    def is_closed(self):
        return self.closed

    def call_soon_threadsafe(self, cb, *args):
        if self.closed:
            if not self.unblocked:
                self.unblocked = True
                self.real.call_soon_threadsafe(cb, None)
            raise RuntimeError("Event loop is closed")
        return self.real.call_soon_threadsafe(cb, *args)

    def __getattr__(self, name):
        return getattr(self.real, name)


_pulled = []
_proxy_box = {}


def _closing_stream():
    for i in range(5):
        _pulled.append(i)
        if i == 2:
            _proxy_box["loop"].closed = True    # Amy shut down while this chunk was generated
        yield _chunk("part%d " % i)


class _Errors(_logging.Handler):
    def __init__(self):
        super().__init__(_logging.ERROR)
        self.records = []

    def emit(self, record):
        self.records.append(record)


_errs = _Errors()
_amy_log = _logging.getLogger("amy")
_amy_log.addHandler(_errs)
_real_grl = amy.asyncio.get_running_loop


def _proxy_loop():
    _proxy_box["loop"] = _ClosingLoop(_real_grl())
    return _proxy_box["loop"]


amy.asyncio.get_running_loop = _proxy_loop
try:
    try:
        _drive([_closing_stream()], user="shutdown question", chan=4360)   # own channel: no shared history
        _raised = None
    except RuntimeError as e:      # the old worker's re-raise surfaced through `await future`
        _raised = e
finally:
    amy.asyncio.get_running_loop = _real_grl
    _amy_log.removeHandler(_errs)
assert _raised is None, "FAIL closed loop: the worker raised %r" % _raised
assert not _errs.records, "FAIL closed loop logged at ERROR: %r" % [r.getMessage() for r in _errs.records]
assert _pulled == [0, 1, 2], "FAIL closed loop: the worker kept pulling the stream: %r" % _pulled
print("closed event loop mid-reply: OK (quiet, stream dropped)")
# tool call: pass one asks for a search, pass two (no tools) answers with the results appended
_searched = []


async def _fake_search(query, recency=None, with_content=True):
    _searched.append(query)
    return [amy.websearch.SearchResult("T", "https://example.com/a", "S")]


async def _fake_enrich(results):
    return None


_saved_ws = (amy.websearch.search, amy.websearch.enrich)
amy.websearch.search, amy.websearch.enrich = _fake_search, _fake_enrich
try:
    _tc = [{"function": {"name": "web_search", "arguments": {"query": "weather Hue"}}}]
    _out, _m, _calls = _drive([[_chunk("", None, _tc)], [_chunk("It is sunny.", "stop")]],
                              user="weather?", search=True, chan=4345)
finally:
    amy.websearch.search, amy.websearch.enrich = _saved_ws
assert _searched == ["weather Hue"], "FAIL tool call must run the search: %r" % _searched
assert len(_calls) == 2, "FAIL second pass missing after a tool call: %d passes" % len(_calls)
assert "tools" in _calls[0] and "tools" not in _calls[1], "FAIL tools offered on pass two"
assert _calls[1]["messages"][-1]["role"] == "tool" and \
    _calls[1]["messages"][-1]["tool_name"] == "web_search"
assert _out == "It is sunny." and _m.edits[-1] == "It is sunny.", "FAIL answer: %r" % _out
print("chat_streaming end to end: OK (empty answers, overflow, connect error, tool round)")

# ---- P1: a stream that ends inside an open <think> block never leaks the reasoning -----------
_out, _m, _ = _drive([[_chunk("<think>secret reasoning", "length")]], chan=4346)
assert _out == amy.llm.OUT_OF_ROOM_MESSAGE, "FAIL open think + length: %r" % _out
assert "secret" not in _m.edits[-1], "FAIL open think leaked to Discord: %r" % _m.edits[-1]
assert all("secret" not in x["content"] for x in amy.db.get_messages("srv", 4346, limit=50)), \
    "FAIL open think leaked into the stored history"

# ---- P2: the second pass pages from the start of its own answer ------------------------------
_tc2 = [{"function": {"name": "web_search", "arguments": {"query": "long one"}}}]
_pass1 = "alpha " * 400                               # ~2400 visible chars: one page is finalized
_saved_ws = (amy.websearch.search, amy.websearch.enrich)
_saved_iv = amy.STREAM_EDIT_INTERVAL
amy.websearch.search, amy.websearch.enrich = _fake_search, _fake_enrich
amy.STREAM_EDIT_INTERVAL = 0                          # flush pages while pass one streams
try:
    _out, _m, _ = _drive([[_chunk(_pass1[:1500]), _chunk(_pass1[1500:]), _chunk("", None, _tc2)],
                          [_chunk("Short answer.", "stop")]],
                         user="long?", search=True, chan=4347)
finally:
    amy.websearch.search, amy.websearch.enrich = _saved_ws
    amy.STREAM_EDIT_INTERVAL = _saved_iv
assert _out == "Short answer.", "FAIL pass two answer: %r" % _out
assert len(_m.sent) >= 1, "FAIL pass one should have finalized a page"
assert _m.sent[-1].edits[-1] == "Short answer.", \
    "FAIL pass two answer truncated by the stale committed_len: %r" % _m.sent[-1].edits[-1:]


# ---- P3: a page that cannot be sent (rate limit, permissions) must not escape chat_streaming --
class _Resp:
    status = 403
    reason = "Forbidden"


class _NoSendMsg(_FakeMsg):
    async def send(self, content=None, **kw):
        raise _dc.HTTPException(_Resp(), "no permission")


def _drive_nosend(script, user, chan):
    calls = []

    def fake_chat(**kw):
        calls.append(kw)
        step = script[len(calls) - 1]
        if isinstance(step, Exception):
            raise step
        return iter(step)

    saved = (amy.ollama.chat, amy.WEB_SEARCH)
    amy.ollama.chat, amy.WEB_SEARCH = fake_chat, False
    try:
        msg = _NoSendMsg()
        out = _asyncio.run(amy.chat_streaming(user, "srv", chan, msg))
    finally:
        amy.ollama.chat, amy.WEB_SEARCH = saved
    return out, msg


# complete reply: stays stored and is returned; first page was finalized, nothing overwrote it
_out, _m = _drive_nosend([[_chunk(_long, "stop")]], "paged", 4348)
assert _out is not None and len(_out) > 2000, "FAIL complete reply must still be returned: %r" % (_out,)
assert _m.edits[-1] == _out[:len(_m.edits[-1])], "FAIL finished page must not be overwritten"
assert any(x["content"] == _out for x in amy.db.get_messages("srv", 4348, limit=50)), \
    "FAIL complete reply must stay stored"
# stream cut after the failed page: question popped, None returned
def _cut_stream():
    yield _chunk("word " * 300)
    yield _chunk("word " * 300)         # edit interval is 0 below, so a page flushes mid-stream
    raise _httpx.ConnectError("down")


_saved_iv = amy.STREAM_EDIT_INTERVAL
amy.STREAM_EDIT_INTERVAL = 0
try:
    _out, _m = _drive_nosend([_cut_stream()], "cut question", 4349)
finally:
    amy.STREAM_EDIT_INTERVAL = _saved_iv
assert _out is None, "FAIL cut stream must return None: %r" % (_out,)
assert all(x["content"] != "cut question" for x in amy.db.get_messages("srv", 4349, limit=50)), \
    "FAIL cut stream must pop the stored question"
print("chat_streaming P1-P3: OK (open think, second-pass window, unsendable page)")


# ---- a reply cut short by anything but Ollama must not leave its question behind -------------
import aiohttp as _aiohttp


def _reply_with(edit, chan, question="q", replies=(("fine", "stop"),)):
    class _Msg(_FakeMsg):
        async def edit(self, content=None, **kw):
            await edit(content)
            await super().edit(content=content, **kw)
    saved = (amy.ollama.chat, amy.WEB_SEARCH, amy.STREAM_EDIT_INTERVAL)
    amy.ollama.chat, amy.WEB_SEARCH, amy.STREAM_EDIT_INTERVAL = (
        lambda **kw: iter([_chunk(*r) for r in replies])), False, 0
    msg = _Msg()
    try:
        out = _asyncio.run(amy.chat_streaming(question, "srv", chan, msg))
    except (RuntimeError, OSError, _aiohttp.ClientError, _asyncio.TimeoutError, _asyncio.CancelledError) as e:
        out = e
    finally:
        amy.ollama.chat, amy.WEB_SEARCH, amy.STREAM_EDIT_INTERVAL = saved
    return out, [x["content"] for x in amy.db.get_messages("srv", chan, limit=50)]


for _n, _exc in enumerate((RuntimeError("bug"), _asyncio.CancelledError())):
    async def _breaks(content, _exc=_exc):
        raise _exc
    _out, _kept = _reply_with(_breaks, 7360 + _n)
    assert _out is _exc and "q" not in _kept, "FAIL %r left its question in the history: %r" % (_exc, _kept)

_blips = [OSError("network down"), _asyncio.TimeoutError(), _aiohttp.ServerDisconnectedError()]


async def _blip(content):
    if _blips:
        raise _blips.pop(0)
_out, _kept = _reply_with(_blip, 7363, replies=(("one ",), ("two ",), ("three", "stop")))
assert _out == "one two three" and _kept == ["q", "one two three"], \
    "FAIL a network blip during an edit must not end the reply: %r %r" % (_out, _kept)


_forgotten = []


async def _forgets(content):
    if not _forgotten:
        amy.db.clear_channel("srv", 7364)
    _forgotten.append(content)
_out, _kept = _reply_with(_forgets, 7364)
assert _out == "fine" and _kept == [], "FAIL /forget during a reply must not leave its answer: %r" % _kept

_seen_at_error = []


async def _reads_history(content):
    if content == amy.CHAT_ERROR_MESSAGE:
        _seen_at_error.extend(amy.db.get_messages("srv", 7365))
        raise _aiohttp.ServerDisconnectedError()


def _dead_ollama(**kw):
    raise _httpx.ConnectError("down")
_saved_chat, amy.ollama.chat = amy.ollama.chat, _dead_ollama


class _ErrMsg(_FakeMsg):
    async def edit(self, content=None, **kw):
        await _reads_history(content)
_saved_ws, amy.WEB_SEARCH, _erred = amy.WEB_SEARCH, False, None
try:
    _out = _asyncio.run(amy.chat_streaming("q", "srv", 7365, _ErrMsg()))
except _aiohttp.ClientError as e:
    _out = e
finally:
    amy.ollama.chat, amy.WEB_SEARCH = _saved_chat, _saved_ws
assert _seen_at_error == [], "FAIL another reply can read the failed question: %r" % _seen_at_error
assert _out is None, "FAIL showing the error must survive a network blip: %r" % (_out,)
print("chat_streaming: OK (question removed on any exception, blips survived, /forget respected)")

# ---- the error after a finished page is a NEW message, never an overwrite (paging_broken) -----
class _NoSendRecording(_NoSendMsg):
    def __init__(self):
        super().__init__()
        self.send_attempts = []

    async def send(self, content=None, **kw):
        self.send_attempts.append(content)
        raise _dc.HTTPException(_Resp(), "no permission")


def _cut_after_page():
    yield _chunk("word " * 300)
    yield _chunk("word " * 300)
    raise _httpx.ConnectError("down")


_saved_iv, _saved_chat, _saved_ws2 = amy.STREAM_EDIT_INTERVAL, amy.ollama.chat, amy.WEB_SEARCH
amy.STREAM_EDIT_INTERVAL = 0
amy.ollama.chat, amy.WEB_SEARCH = (lambda **kw: _cut_after_page()), False
try:
    _rec = _NoSendRecording()
    _out = _asyncio.run(amy.chat_streaming("cut again", "srv", 4351, _rec))
finally:
    amy.STREAM_EDIT_INTERVAL, amy.ollama.chat, amy.WEB_SEARCH = _saved_iv, _saved_chat, _saved_ws2
assert _out is None, "FAIL cut stream must return None: %r" % (_out,)
assert _rec.send_attempts[-1] == amy.CHAT_ERROR_MESSAGE, \
    "FAIL error after a finished page must be sent as a new message: %r" % _rec.send_attempts
assert amy.CHAT_ERROR_MESSAGE not in _rec.edits, "FAIL the finished page was overwritten with the error"

# ---- edit throttle: live edits at most once per STREAM_EDIT_INTERVAL --------------------------
def _live_edits(interval):
    saved = amy.STREAM_EDIT_INTERVAL
    amy.STREAM_EDIT_INTERVAL = interval
    try:
        _o, m, _c = _drive([[_chunk("a "), _chunk("b "), _chunk("c "), _chunk("d", None), _chunk("", "stop")]],
                           chan=4352)
    finally:
        amy.STREAM_EDIT_INTERVAL = saved
    return [e for e in m.edits if e.endswith("▌")]


assert len(_live_edits(0)) >= 3, "FAIL with no throttle every chunk edits the live message"
assert _live_edits(3600) == [], "FAIL the edit throttle: no live edit before STREAM_EDIT_INTERVAL has passed"

# ---- the second pass starts clean: pass one's stop reason must not explain pass two's answer ---
_tc3 = [{"function": {"name": "web_search", "arguments": {"query": "q3"}}}]
_saved_ws = (amy.websearch.search, amy.websearch.enrich)
amy.websearch.search, amy.websearch.enrich = _fake_search, _fake_enrich
try:
    _out, _m, _ = _drive([[_chunk("", "length", _tc3)], [_chunk("")]], user="q3", search=True, chan=4353)
finally:
    amy.websearch.search, amy.websearch.enrich = _saved_ws
assert _out == amy.llm.NO_ANSWER_MESSAGE, \
    "FAIL pass one's 'length' must not carry into an empty second pass: %r" % (_out,)

# ---- a stream that failed after asking for a tool runs no search -----------------------------
def _tool_then_down():
    yield _chunk("", None, _tc3)
    raise _httpx.ConnectError("down")


_searched.clear()
amy.websearch.search, amy.websearch.enrich = _fake_search, _fake_enrich
try:
    _out, _m, _calls = _drive([_tool_then_down()], user="q4", search=True, chan=4354)
finally:
    amy.websearch.search, amy.websearch.enrich = _saved_ws
assert _out is None and _searched == [] and len(_calls) == 1, \
    "FAIL an errored pass must not run its tool call: %r %r" % (_out, _searched)

# ---- a failure that escapes the worker thread is re-raised, not lost ("await future") ---------
_real_ptl = amy.llm.post_to_loop


def _ptl_raises_on_sentinel(loop, fn, arg):
    ok = _real_ptl(loop, fn, arg)
    if arg is None:
        raise ValueError("escaped the worker")
    return ok


amy.llm.post_to_loop = _ptl_raises_on_sentinel
try:
    try:
        _drive([[_chunk("x", "stop")]], user="q5", chan=4355)
        _escaped_exc = None
    except ValueError as e:
        _escaped_exc = e
finally:
    amy.llm.post_to_loop = _real_ptl
assert _escaped_exc is not None, "FAIL an exception that escapes the worker thread must be re-raised"
print("chat_streaming: OK (error after a finished page is a new message, edit throttle, clean second pass)")

# ---- on_message: only conversation reaches chat (seen live 2026-11-02) ----------------------
# Discord's "X joined the server" system message (new_member, empty content, authored by the
# new member) used to count against that member's rate limit, get a "Thinking..." reply and be
# sent to the model as an empty question.
class _Author:
    def __init__(self, uid, bot=False):
        self.id, self.bot = uid, bot


_ME_ID, _MY_ROLE_ID, _BOB_ID = 480000000000000001, 480000000000000002, 480207264347717650
_CAROL_ID, _DAN_ID = 480000000000000003, 480000000000000004


class _Named:
    def __init__(self, id, name, status="online", voice=None, bot=False):
        self.id, self.name, self.display_name = id, name, name
        self.status, self.bot = status, bot
        self.guild_permissions = type("GP", (), {"administrator": False})()
        self.roles: list = []
        self.voice = _Named(0, "vs") if voice else None
        if voice:
            chan = _Named(0, voice.lstrip("!"))
            # a leading "!" marks a channel the asker (777) cannot view
            chan.permissions_for = lambda who, hidden=voice.startswith("!"): (  # type: ignore
                type("P", (), {"view_channel": not hidden})())
            self.voice.channel = chan                   # type: ignore[attr-defined]


class _Guild:
    """Just what on_message reads: Amy's bot role and name lookups."""
    id = 4242
    owner_id = 1                    # nobody in the tests: speakers are plain, rate-limited members
    self_role = _Named(_MY_ROLE_ID, "Amy")

    def get_member(self, i):
        if i == _BOB_ID:
            return _Named(i, "Bob", status="dnd", voice="General")
        if i == _DAN_ID:
            return _Named(i, "Dan", status="online", voice="!Staff")
        if i == 777:                                # the asker in the people-note tests
            return _Named(i, "Asker")
        return None                                 # incl. _CAROL_ID: not cached

    def get_role(self, i):
        return None

    def get_channel(self, i):
        return None                 # like discord.py 2.7: no threads here

    def get_channel_or_thread(self, i):
        return _Named(i, "side-thread") if i == 555 else None


class _Ref:
    def __init__(self, author_id, kind="cached"):
        self.resolved = None
        self.cached_message = None
        if kind == "cached":
            self.cached_message = _Named(0, "replied-to")
            self.cached_message.author = _Author(author_id)     # type: ignore[attr-defined]
        elif kind == "resolved":                # a real Message, as Discord resolves a reply
            self.resolved = object.__new__(_dc.Message)
            self.resolved.author = _Author(author_id)           # type: ignore[assignment]
        elif kind == "deleted":                 # DeletedReferencedMessage-like: no .author
            self.resolved = type("DeletedReferencedMessage", (), {})()


class _InMsg:
    _next_id = 9_000_000

    def __init__(self, content, mtype=_dc.MessageType.default, author=None, guild=None,
                 mentions=(), role_ids=(), reply_to=None, raw=None):
        _InMsg._next_id += 1
        self.id, self.content, self.type = _InMsg._next_id, content, mtype
        self.author = author or _Author(777)
        self.guild = guild
        self.channel = _Author(5150)
        _names = {_BOB_ID: "Bob", _CAROL_ID: "Carol", _DAN_ID: "Dan"}
        # status "offline": what a payload Member (no presence data) would claim
        self.mentions = [_Named(i, _names.get(i, "Amy"), status="offline") for i in mentions]
        self.raw_mentions = list(mentions) if raw is None else list(raw)
        self.raw_role_mentions = list(role_ids)
        if isinstance(reply_to, tuple):         # (author id, reference kind)
            self.reference = _Ref(*reply_to)
        else:
            self.reference = _Ref(reply_to) if reply_to else None
        self.replies = []

    def is_system(self):
        return _dc.Message.is_system(self)      # discord.py's own rule, on our fake's .type

    async def reply(self, content=None, **kw):
        self.replies.append(content)
        return _FakeMsg()


def _drive_on_message(m, notes=None):
    seen = []
    notes = [] if notes is None else notes

    async def fake_chat(text, server_id, channel_id, thinking, people_note=""):
        seen.append(text)
        notes.append(people_note)
        return None

    saved = (amy.chat_streaming, amy.bot_enabled)
    amy.chat_streaming, amy.bot_enabled = fake_chat, True
    amy.rate_limit_store.clear()
    saved_user = amy.bot._connection.user
    amy.bot._connection.user = _Named(_ME_ID, "Amy")        # type: ignore[assignment]
    try:
        _asyncio.run(amy.on_message(m))     # type: ignore[arg-type]
    finally:
        amy.chat_streaming, amy.bot_enabled = saved
        amy.bot._connection.user = saved_user
    hits = len(amy.rate_limit_store.get(m.author.id, []))
    amy.rate_limit_store.clear()
    return seen, hits


_cases = [
    ("system join message", _InMsg("", _dc.MessageType.new_member), False),
    ("system join message with text", _InMsg("hi", _dc.MessageType.new_member), False),
    ("another bot", _InMsg("hello", author=_Author(888, bot=True)), False),
    ("whitespace only", _InMsg("  \n "), False),
    ("sticker/image only (empty)", _InMsg(""), False),
    ("normal message", _InMsg("hello Amy"), True),
    ("reply with text", _InMsg("and you?", _dc.MessageType.reply), True),
]
for _label, _m, _chats in _cases:
    _seen, _hits = _drive_on_message(_m)
    assert bool(_seen) is _chats, "FAIL on_message %s: chat called=%r" % (_label, _seen)
    assert bool(_m.replies) is _chats, "FAIL on_message %s: replies=%r" % (_label, _m.replies)
    assert _hits == (1 if _chats else 0), "FAIL on_message %s: rate-limit hits=%d" % (_label, _hits)
print("on_message: OK (system, bot and text-less messages ignored; normal and reply chat)")

# ---- on_message: only messages addressed to Amy (seen live 2026-11-02) -----------------------
# A message tagging ANOTHER user was answered, and the model saw the raw <@id> and invented a
# "/say UserID:Text" command format. In a server she answers a tag, her bot role, or a reply to
# her; a DM is always for her. The text she gets has her own tag removed and others readable.
_G = _Guild()
_addr_cases = [
    ("tags another user only", _InMsg("<@%d> are you coming?" % _BOB_ID, guild=_G,
                                      mentions=[_BOB_ID]), None),
    ("@everyone only", _InMsg("@everyone dinner", guild=_G), None),
    ("plain server message", _InMsg("hello Amy", guild=_G), None),
    ("reply to someone else", _InMsg("agreed", _dc.MessageType.reply, guild=_G,
                                     reply_to=_BOB_ID), None),
    ("tags a role that is not hers", _InMsg("<@&999> hi", guild=_G, role_ids=[999]), None),
    ("tag <@id>", _InMsg("<@%d> hello" % _ME_ID, guild=_G, mentions=[_ME_ID]), "hello"),
    ("tag <@!id>", _InMsg("hello <@!%d>" % _ME_ID, guild=_G, mentions=[_ME_ID]), "hello"),
    ("tags Amy and another user", _InMsg("<@%d> ask <@%d>" % (_ME_ID, _BOB_ID), guild=_G,
                                         mentions=[_ME_ID, _BOB_ID]), "ask @Bob"),
    ("tags her role", _InMsg("<@&%d> hello" % _MY_ROLE_ID, guild=_G,
                             role_ids=[_MY_ROLE_ID]), "hello"),
    ("reply to Amy, no tag", _InMsg("and you?", _dc.MessageType.reply, guild=_G,
                                    reply_to=_ME_ID), "and you?"),
    ("reply to Amy, resolved Message", _InMsg("and you?", _dc.MessageType.reply, guild=_G,
                                              reply_to=(_ME_ID, "resolved")), "and you?"),
    ("reply to someone else, resolved Message", _InMsg("agreed", _dc.MessageType.reply, guild=_G,
                                                       reply_to=(_BOB_ID, "resolved")), None),
    ("reply to a deleted message", _InMsg("agreed", _dc.MessageType.reply, guild=_G,
                                          reply_to=(_ME_ID, "deleted")), None),
    ("reply with nothing resolved", _InMsg("agreed", _dc.MessageType.reply, guild=_G,
                                           reply_to=(_ME_ID, "none")), None),
    ("thread mention is named", _InMsg("<@%d> look in <#555>" % _ME_ID, guild=_G,
                                       mentions=[_ME_ID]), "look in #side-thread"),
    ("DM without a tag", _InMsg("hi there"), "hi there"),
    ("bare tag", _InMsg("<@%d>" % _ME_ID, guild=_G, mentions=[_ME_ID]), None),
    ("bare tag plus her role", _InMsg("<@%d> <@&%d>" % (_ME_ID, _MY_ROLE_ID), guild=_G,
                                      mentions=[_ME_ID], role_ids=[_MY_ROLE_ID]), None),
]
for _label, _m, _want in _addr_cases:
    _seen, _hits = _drive_on_message(_m)
    assert _seen == ([_want] if _want else []), "FAIL addressed %s: chat got %r" % (_label, _seen)
    assert all("<@" not in t for t in _seen), "FAIL addressed %s: raw mention reached chat" % _label
    assert bool(_m.replies) is bool(_want), "FAIL addressed %s: replies=%r" % (_label, _m.replies)
    assert _hits == (1 if _want else 0), "FAIL addressed %s: rate-limit hits=%d" % (_label, _hits)
print("on_message: OK (only tags, her role, replies to her and DMs are answered; text cleaned)")

# ---- tagged members: their status reaches the model, per turn only (seen live 2026-11-02) ----
# "@Amy is @Soraino online?" made the model web-search "@Soraino online" and describe a GitHub
# account: it didn't know the name was a member of this server, and Amy couldn't see presence.
_notes = []
_m = _InMsg("<@%d> is <@%d> online?" % (_ME_ID, _BOB_ID), guild=_G, mentions=[_ME_ID, _BOB_ID])
_seen, _ = _drive_on_message(_m, _notes)
assert _seen == ["is @Bob online?"] and len(_notes) == 1, "FAIL people note: chat got %r" % (_seen,)
assert '"@Bob": do not disturb, in the voice channel General' in _notes[0], \
    "FAIL people note must name the member with status and voice: %r" % _notes[0]
assert "@Amy" not in _notes[0], "FAIL people note must exclude Amy herself: %r" % _notes[0]
# a voice channel the asker cannot view is not named
_notes = []
_drive_on_message(_InMsg("<@%d> is <@%d> around?" % (_ME_ID, _DAN_ID), guild=_G,
                         mentions=[_ME_ID, _DAN_ID]), _notes)
assert _notes, "FAIL no note for Dan"
assert '"@Dan": online, in a voice channel' in _notes[0] and "Staff" not in _notes[0], \
    "FAIL a channel the asker can't view must not be named: %r" % _notes
# a member the guild has not cached: the payload's "offline" is no data, so status unknown
_notes = []
_drive_on_message(_InMsg("<@%d> is <@%d> there?" % (_ME_ID, _CAROL_ID), guild=_G,
                         mentions=[_ME_ID, _CAROL_ID]), _notes)
assert _notes and '"@Carol": status unknown' in _notes[0], \
    "FAIL an uncached member must read as unknown, not offline: %r" % _notes
# only people tagged in the text: a reply-ping (in mentions, not raw_mentions) adds nobody; once each
_notes = []
_drive_on_message(_InMsg("<@%d> <@%d> <@%d> hi" % (_ME_ID, _BOB_ID, _BOB_ID), guild=_G,
                         mentions=[_ME_ID, _BOB_ID, _DAN_ID], raw=[_ME_ID, _BOB_ID, _BOB_ID]), _notes)
assert _notes and _notes[0].count('"@Bob"') == 1 and "Dan" not in _notes[0], \
    "FAIL reply-ping must not be listed and a repeated tag counts once: %r" % _notes
_notes = []
_drive_on_message(_InMsg("<@%d> hello" % _ME_ID, guild=_G, mentions=[_ME_ID]), _notes)
assert _notes == [""], "FAIL no tagged member must give no note: %r" % (_notes,)
_notes = []
_drive_on_message(_InMsg("is <@%d> there?" % _BOB_ID, mentions=[_BOB_ID]), _notes)    # DM
assert _notes and '"@Bob": status unknown' in _notes[0], "FAIL DM status must be unknown: %r" % (_notes,)

# ---- Vietnamese question -> "answer in Vietnamese" note on the turn (live 2026-12-05) -------
# The prompt's Language rule wasn't enough for qwen3.5:2b: it answered Vietnamese questions in
# English (copying the English history) and switched only when told so in the message itself.
_VI_NOTE = amy.llm.VIETNAMESE_REPLY_NOTE
for _label, _text, _want in [
    ("Vietnamese question", "<@%d> Hôm nay bạn thấy thế nào?" % _ME_ID, True),
    ("short Vietnamese", "<@%d> Bạn là ai?" % _ME_ID, True),
    ("English question", "<@%d> How are you today?" % _ME_ID, False),
    ("English with one Vietnamese word", "<@%d> Is Phở a soup?" % _ME_ID, False),
    ("unaccented Vietnamese (not detected)", "<@%d> Ban la ai?" % _ME_ID, False),
]:
    _notes = []
    _drive_on_message(_InMsg(_text, guild=_G, mentions=[_ME_ID]), _notes)
    assert len(_notes) == 1, "FAIL language note %s: chat not called" % _label
    assert (_VI_NOTE in _notes[0]) is _want, "FAIL language note %s: %r" % (_label, _notes[0])
    if not _want:
        assert _notes[0] == "", "FAIL language note %s: unexpected note %r" % (_label, _notes[0])
# both notes together: the people note and the language note, separated by a blank line
_notes = []
_drive_on_message(_InMsg("<@%d> <@%d> có online không?" % (_ME_ID, _BOB_ID), guild=_G,
                         mentions=[_ME_ID, _BOB_ID]), _notes)
assert _notes and '"@Bob"' in _notes[0] and _notes[0].endswith("\n\n" + _VI_NOTE), \
    "FAIL people note and language note must both ride on the turn: %r" % (_notes,)
# Live the same day: right after a Vietnamese reply, an English question was answered in
# Vietnamese (copied from that reply). An English question after a Vietnamese reply gets the
# English note; after an English reply it gets none (unaccented Vietnamese reads as English and
# must not be pushed to English every turn).
_EN_NOTE = amy.llm.ENGLISH_REPLY_NOTE
for _label, _prev, _text, _want in [
    ("English after a Vietnamese reply", "Hôm nay trời đẹp, bạn có muốn nghe nhạc không?",
     "<@%d> What time is it?" % _ME_ID, _EN_NOTE),
    ("English after an English reply", "It is sunny today.",
     "<@%d> What time is it?" % _ME_ID, ""),
    ("Vietnamese after a Vietnamese reply", "Hôm nay trời đẹp, bạn có muốn nghe nhạc không?",
     "<@%d> Bây giờ là mấy giờ?" % _ME_ID, _VI_NOTE),
    ("unaccented Vietnamese after an English reply", "It is sunny today.",
     "<@%d> Ban la ai?" % _ME_ID, ""),
    ("Russian after a Vietnamese reply", "Hôm nay trời đẹp, bạn có muốn nghe nhạc không?",
     "<@%d> Привет, как дела?" % _ME_ID, ""),
    # review 2026-12-05: is_english alone pushed these to English
    ("unaccented Vietnamese after a Vietnamese reply", "Hôm nay trời đẹp, bạn có muốn nghe nhạc không?",
     "<@%d> ban co the mo nhac khong?" % _ME_ID, ""),
    ("an emoji after a Vietnamese reply", "Hôm nay trời đẹp, bạn có muốn nghe nhạc không?",
     "<@%d> \U0001f602" % _ME_ID, ""),
]:
    amy.db.store_message(_G.id, 5150, "user", "earlier question")
    amy.db.store_message(_G.id, 5150, "assistant", _prev)
    _notes = []
    _drive_on_message(_InMsg(_text, guild=_G, mentions=[_ME_ID]), _notes)
    assert _notes == [_want], "FAIL language note %s: %r" % (_label, _notes)
print("language note: OK (Vietnamese questions ask for Vietnamese; English after a Vietnamese reply asks for English)")

# chat_streaming appends the note to the model's copy of this turn's user message (and so the
# tool round) only
_got_convos = []


class _NoteStream:
    def __init__(self):
        self.it = iter([{"message": {"content": "ok", "tool_calls": None}, "done_reason": "stop"}])

    def __iter__(self):
        return self

    def __next__(self):
        return next(self.it)


_saved_chat = amy.ollama.chat
amy.ollama.chat = lambda **kw: (_got_convos.append(kw["messages"]), _NoteStream())[1]  # type: ignore
try:
    _asyncio.run(amy.chat_streaming("is @Bob online?", "srv", 4350, _FakeMsg(),
                                    people_note="NOTE-TEXT"))
finally:
    amy.ollama.chat = _saved_chat
def _last_user(convo):
    return [x for x in convo if x["role"] == "user"][-1]["content"]


# On the current USER turn, not the system message: a tiny model copied its own earlier wrong
# answer from the history over a system note (seen live 2026-11-02).
assert _got_convos and _last_user(_got_convos[0]) == "is @Bob online?\n\nNOTE-TEXT", \
    "FAIL note must follow the current user turn: %r" % (_got_convos[:1],)
assert "NOTE-TEXT" not in _got_convos[0][0]["content"], "FAIL note must not be in the system message"
assert [x["content"] for x in amy.db.get_messages("srv", 4350, limit=50) if x["role"] == "user"] \
    == ["is @Bob online?"], "FAIL the status note must not be stored in the history"
# ... and the tool-call follow-up round keeps it too (messages are rebuilt after the search)
_saved_ws = (amy.websearch.search, amy.websearch.enrich)
amy.websearch.search, amy.websearch.enrich = _fake_search, _fake_enrich
try:
    _tc3 = [{"function": {"name": "web_search", "arguments": {"query": "Bob"}}}]
    _out, _m, _calls = _drive([[_chunk("", None, _tc3)], [_chunk("He is on dnd.", "stop")]],
                              user="is @Bob online?", search=True, chan=4351,
                              people_note="NOTE-TEXT")
finally:
    amy.websearch.search, amy.websearch.enrich = _saved_ws
assert len(_calls) == 2, "FAIL note tool round: %d passes" % len(_calls)
for _i in (0, 1):
    assert _last_user(_calls[_i]["messages"]).endswith("\n\nNOTE-TEXT"), \
        "FAIL pass %d user turn lost the people note" % (_i + 1)
    assert "NOTE-TEXT" not in _calls[_i]["messages"][0]["content"], \
        "FAIL pass %d put the people note in the system message" % (_i + 1)
print("people note: OK (named with status, per turn, not stored, kept in the tool round)")

_db_threads = []
amy.db.conn.set_trace_callback(lambda sql: _db_threads.append(threading.current_thread()))
try:
    _drive([[_chunk("Hi.", "stop")]], chan=4361)
finally:
    amy.db.conn.set_trace_callback(None)
assert _db_threads and set(_db_threads) == {threading.main_thread()}, \
    "FAIL a chat reply used the database off the event loop: %s" % set(_db_threads)
print("chat reply: OK (every database call on the event loop's thread)")

_prune_threads = []
_real_prune = amy.db.prune_old_messages


def _spy_prune(days):
    _prune_threads.append(threading.current_thread())
    return _real_prune(days)


amy.db.store_message(1, 4360, "user", "fresh")
amy.db.store_message(1, 4360, "user", "stale")
amy.db.conn.execute("UPDATE messages SET timestamp = datetime('now', ?) WHERE content = 'stale'",
                    ("-%d days" % (amy.DB_PRUNE_DAYS + 1),))
amy.db.conn.commit()
amy.db.prune_old_messages = _spy_prune
try:
    _asyncio.run(amy.prune_old_messages_task.coro())
finally:
    amy.db.prune_old_messages = _real_prune
assert _prune_threads == [threading.main_thread()], \
    "FAIL pruning left the event loop's thread: %s" % _prune_threads
assert [m["content"] for m in amy.db.get_messages(1, 4360)] == ["fresh"], "FAIL pruning kept or dropped the wrong message"
print("prune task: OK (on the event loop's thread, only old messages go)")

print()
print("ALL REGRESSION TESTS PASSED")
