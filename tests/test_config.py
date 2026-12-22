"""
Reading settings from .env: parsing, bad values, and the order things load in.

The parsers in config.py are pure and tested directly. The loading behaviour is tested by
freshly importing the bot per scenario (tests/_config_probe.py: one worker process, the bot
module re-executed with a clean environment each time), because the bot reads its settings
at import time - which is exactly where the bug lived: database.py read HISTORY_LIMIT before
the bot had loaded .env, so the setting never worked.
"""
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJ)
os.chdir(PROJ)

import config

from _check import check, finish


# ---- pure parsers ----------------------------------------------------------------------
print("=== parse_int ===")
for raw, want, warns in [(None, 10, False), ("", 10, False), ("  ", 10, False), ("4", 4, False),
                         (" 25 ", 25, False), ("abc", 10, True), ("4.5", 10, True),
                         ("1", 2, True), ("-3", 2, True)]:
    value, problem = config.parse_int("HISTORY_LIMIT", raw, default=10, minimum=2)
    check("%-6r -> %d%s" % (raw, want, " (warns)" if warns else ""),
          value == want and bool(problem) == warns, (value, problem))
_, msg = config.parse_int("HISTORY_LIMIT", "abc", default=10, minimum=2)
check("the warning names the setting and the fallback", "HISTORY_LIMIT" in msg and "10" in msg, msg)

print()
print("=== resolve_bool: server value, else bot-wide, else default ===")
rb = config.resolve_bool
check("the server's value wins", rb("false", "true", True) is False and rb("true", "false", False) is True)
check("no server value -> the bot-wide one", rb(None, "false", True) is False
      and rb(None, "true", False) is True)
check("neither -> the default", rb(None, None, True) is True and rb(None, None, False) is False)
check("an invalid server value falls to the bot-wide one", rb("banana", "false", True) is False)
check("an invalid bot-wide value falls to the default", rb(None, "banana", False) is False
      and rb("banana", "banana", True) is True)
check("a blank value counts as not set", rb("", "false", True) is False and rb("  ", None, False) is False)
check("the same words as the .env parser", rb("on", None, False) is True and rb("NO", None, True) is False)

print("=== parse_bool ===")
for raw, want, warns in [(None, True, False), ("", True, False), ("true", True, False),
                         ("True", True, False), ("1", True, False), ("yes", True, False),
                         ("on", True, False), ("false", False, False), ("0", False, False),
                         ("no", False, False), ("OFF", False, False), ("ture", True, True),
                         ("enabled", True, True)]:
    value, problem = config.parse_bool("WEB_SEARCH", raw, default=True)
    check("%-9r -> %s%s" % (raw, want, " (warns)" if warns else ""),
          value is want and bool(problem) == warns, (value, problem))

print()
print("=== parse_float ===")
for raw, want, warns in [(None, 1.0, False), ("", 1.0, False), ("1.25", 1.25, False),
                         (" 0.8 ", 0.8, False), ("fast", 1.0, True), ("nan", 1.0, True),
                         ("0.1", 0.5, True), ("9", 2.0, True)]:
    value, problem = config.parse_float("TTS_SPEED", raw, default=1.0, minimum=0.5, maximum=2.0)
    check("%-6r -> %s%s" % (raw, want, " (warns)" if warns else ""),
          value == want and bool(problem) == warns, (value, problem))
print()
print("=== shadowed_settings ===")
before = {"OLLAMA_KEEP_ALIVE": "5m", "PATH": "x", "SAME": "1"}
in_file = {"OLLAMA_KEEP_ALIVE": "30m", "SAME": "1", "ONLY_FILE": "v", "BLANK": None}
check("names a setting the system environment overrides",
      config.shadowed_settings(before, in_file) == ["OLLAMA_KEEP_ALIVE"],
      config.shadowed_settings(before, in_file))
check("identical values are not reported", "SAME" not in config.shadowed_settings(before, in_file))
check("nothing set twice -> nothing reported", config.shadowed_settings({}, in_file) == [])


# ---- loading, end to end ----------------------------------------------------------------
from _config_probe import probe   # one worker process, a fresh import of the bot per call

print()
print("=== HISTORY_LIMIT in .env is honoured ===")
# database.py used to read it at import - before the bot had loaded .env - so the bot
# always ran with the default 10 whatever .env said.
code, res, out = probe({"HISTORY_LIMIT": "4"})
check("the bot imports", code == 0 and res is not None, out[-300:])
if res:
    check("the bot uses HISTORY_LIMIT=4 from .env", res["HISTORY_LIMIT"] == 4, res)
    check("and so does the database's storage cap", res["db_max_messages"] == 4, res)

print()
print("=== bad values warn and fall back instead of crashing or silently misreading ===")
code, res, out = probe({"HISTORY_LIMIT": "abc", "DB_PRUNE_DAYS": "", "WEB_SEARCH": "ture",
                        "OLLAMA_THINK": "maybe"})
check("the bot still imports", code == 0 and res is not None, out[-400:])
if res:
    check("HISTORY_LIMIT=abc -> 10", res["HISTORY_LIMIT"] == 10 and res["db_max_messages"] == 10, res)
    check("DB_PRUNE_DAYS blank -> 30", res["DB_PRUNE_DAYS"] == 30, res)
    check("WEB_SEARCH=ture keeps search ON (the old parser silently turned it off)",
          res["WEB_SEARCH"] is True, res)
    check("OLLAMA_THINK=maybe -> false", res["OLLAMA_THINK"] == "false", res)
for name in ("HISTORY_LIMIT", "WEB_SEARCH", "OLLAMA_THINK"):
    check("a warning names %s" % name,
          any("[WARNING]" in l and name in l for l in out.splitlines()), out[-400:])

code, res, out = probe({"WEB_SEARCH": "off"})
check("WEB_SEARCH=off turns search off", res is not None and res["WEB_SEARCH"] is False, res)
code, res, out = probe({"WEB_SEARCH": "on"})
check("WEB_SEARCH=on keeps it on", res is not None and res["WEB_SEARCH"] is True, res)

print()
print("=== a setting shadowed by the system environment is reported ===")
# python-dotenv never overrides a variable that is already set, so a system-wide value
# silently wins. OLLAMA_KEEP_ALIVE is the realistic case: Ollama reads the same name.
code, res, out = probe({"OLLAMA_KEEP_ALIVE": "30m"}, extra_env={"OLLAMA_KEEP_ALIVE": "5m"})
check("the system value is the one in effect (documented precedence)",
      res is not None and res["OLLAMA_KEEP_ALIVE"] == "5m", res)
warning = [l for l in out.splitlines() if "[WARNING]" in l and "OLLAMA_KEEP_ALIVE" in l]
check("a warning names the shadowed setting", bool(warning), out[-400:])
check("without printing either value (it could be a token)",
      warning and "5m" not in warning[0] and "30m" not in warning[0], warning)

code, res, out = probe({"OLLAMA_KEEP_ALIVE": "30m"})
check("no warning when nothing is shadowed",
      not any("[WARNING]" in l and "OLLAMA_KEEP_ALIVE" in l for l in out.splitlines()))

print()
print("=== a database from a newer Amy stops startup with a clear message ===")
# An older checkout must refuse a database a newer one migrated, not read and write tables
# whose shape it doesn't know - and say so in one line, not a traceback.
import sqlite3
import tempfile
_newer = tempfile.mktemp(prefix="amy_test_newer_", suffix=".db")
_c = sqlite3.connect(_newer)
_c.execute("PRAGMA user_version = 99")
_c.close()
code, res, out = probe({}, extra_env={"AMY_DB_PATH": _newer})
check("a refused database is named by its setting, not its path",
      "AMY_DB_PATH" in out and os.path.basename(_newer) not in out, out[-300:])
check("the bot exits non-zero", code != 0 and res is None, (code, out[-300:]))
check("with one [ERROR] line naming the version",
      any("[ERROR]" in l and "schema version 99" in l for l in out.splitlines()), out[-400:])
check("and no traceback", "Traceback" not in out, out[-400:])
_c = sqlite3.connect(_newer)
check("the file is left at its version", _c.execute("PRAGMA user_version").fetchone()[0] == 99)
_c.close()
os.remove(_newer)

print()
print("=== startup warnings land in the log file, not just the console ===")
# Everything used to be print()ed, so a bad setting noticed overnight left no trace once the
# console closed. AMY_LOG_FILE points the bot's rotating log somewhere; check it's written.
_logfile = tempfile.mktemp(prefix="amy_test_", suffix=".log")
code, res, out = probe({"WEB_SEARCH": "ture", "DISCORD_TOKEN": "tok-should-never-be-logged"},
                       extra_env={"AMY_LOG_FILE": _logfile})
check("the bot imports", code == 0 and res is not None, out[-300:])
_text = open(_logfile, encoding="utf-8").read() if os.path.exists(_logfile) else ""
check("the WEB_SEARCH warning is in the file", "WEB_SEARCH" in _text and "WARNING" in _text,
      _text[-300:])
check("the console still shows it", any("[WARNING]" in l and "WEB_SEARCH" in l
                                        for l in out.splitlines()))
check("the token appears nowhere in the file", "tok-should-never-be-logged" not in _text)
import logging as _logging
for _h in _logging.getLogger().handlers:
    _h.close()
try:
    os.remove(_logfile)
except OSError:
    pass

print()
print("=== TTS settings, through a real import of the bot ===")
code, res, out = probe({})
check("TTS is off by default", res is not None and res["TTS"] is False and not res["speaker"], res)
check("...and nothing heavy is imported", res is not None and not res["torch_imported"], res)
code, res, out = probe({"TTS": "on", "AMY_VOICE": "af_heart:3,af_bella:1", "TTS_SPEED": "1.1",
                        "TTS_THREADS": "8"})
check("TTS=on creates the speaker", res is not None and res["speaker"] is True, res)
check("...with the blend, normalised", res is not None and res["AMY_VOICE"] ==
      [["af_heart", 0.75], ["af_bella", 0.25]], res and res["AMY_VOICE"])
check("...speed and threads", res is not None and res["TTS_SPEED"] == 1.1
      and res["TTS_THREADS"] == 8, res)
check("...and still imports neither PyTorch nor Kokoro at startup",
      res is not None and not res["torch_imported"], res)
code, res, out = probe({"TTS": "on"})
check("balance defaults: music 55% under her voice, voice at 0.75",
      res is not None and res["DUCK_LEVEL"] == 0.55 and res["VOICE_LEVEL"] == 0.75
      and res["speaker_level"] == 0.75, res and (res["DUCK_LEVEL"], res["VOICE_LEVEL"]))
code, res, out = probe({"TTS": "on", "DUCK_LEVEL": "0.7", "VOICE_LEVEL": "0.5"})
check("both levels are adjustable, and the voice level reaches the speaker",
      res is not None and res["DUCK_LEVEL"] == 0.7 and res["speaker_level"] == 0.5, res)
# /voice off is saved in the database and survives a restart
from database import ConversationDB as _DB
_saved_db = tempfile.mktemp(prefix="amy_test_voice_", suffix=".db")
_d = _DB(_saved_db)
_d.set_bool_setting("voice_enabled", False)
_d.conn.close()
code, res, out = probe({"TTS": "on"}, extra_env={"AMY_DB_PATH": _saved_db})
check("a saved /voice off is restored at startup", res is not None and res["voice_enabled"] is False,
      res and res["voice_enabled"])
check("...and logged, so the console says why she's quiet",
      any("voice is OFF" in l for l in out.splitlines()), out[-300:])
code, res, out = probe({"TTS": "on"})
check("a fresh database starts with the voice on", res is not None and res["voice_enabled"] is True)
code, res, out = probe({"TTS": "on", "AMY_VOICE": "jf_alpha"})
check("a non-English voice falls back to the default",
      res is not None and res["AMY_VOICE"] == [["af_heart", 0.4], ["af_bella", 0.6]],
      res and res["AMY_VOICE"])
check("...and says so at startup", any("[WARNING]" in l and "AMY_VOICE" in l
                                       for l in out.splitlines()), out[-300:])

print()
print("=== TTS_ENGINE and the Piper settings, through a real import of the bot ===")
code, res, out = probe({"TTS": "on"})
check("the engine defaults to Kokoro", res is not None and res["TTS_ENGINE"] == "kokoro"
      and res["engine"] == "Kokoro", res and (res["TTS_ENGINE"], res["engine"]))
code, res, out = probe({"TTS": "on", "TTS_ENGINE": "piper"})
check("TTS_ENGINE=piper builds the Piper engine", res is not None and res["engine"] == "Piper", res)
check("...with the chosen voice as its defaults (length 1.07, +1.5 st, voice EQ on)",
      res is not None and res["PIPER_LENGTH"] == 1.07 and res["PIPER_PITCH"] == 1.5
      and res["PIPER_SOFT"] is True and res["engine_settings"]["length"] == 1.07
      and res["engine_settings"]["pitch"] == 1.5 and res["engine_settings"]["soft"] is True, res)
check("...the cori voice in piper_model/ and the shared TTS_THREADS",
      res is not None and res["PIPER_VOICE"].endswith(os.path.join("piper_model", "en_GB-cori-medium.onnx"))
      and res["engine_settings"]["model_path"] == res["PIPER_VOICE"]
      and res["engine_settings"]["threads"] == 6, res and res["engine_settings"])
check("...and the startup log line names the engine once, not twice",
      any("Voice on: Piper en_GB-cori-medium" in l for l in out.splitlines())
      and not any("Piper, Piper" in l for l in out.splitlines()), out[-300:])
check("...described without anything Kokoro-specific",
      res is not None and res["voice_description"].startswith("Piper en_GB-cori-medium")
      and "af_" not in res["voice_description"] and "TTS_SPEED" not in res["voice_description"],
      res and res["voice_description"])
check("...and still imports neither PyTorch, Kokoro, Piper nor onnxruntime at startup",
      res is not None and not res["torch_imported"], res)
code, res, out = probe({"TTS": "on", "TTS_ENGINE": "piper", "PIPER_LENGTH": "1.3", "PIPER_PITCH": "-2",
                        "PIPER_SOFT": "off", "PIPER_VOICE": "voices/mine.onnx", "TTS_THREADS": "4"})
check("PIPER_LENGTH, PIPER_PITCH, PIPER_SOFT, PIPER_VOICE and TTS_THREADS reach the engine",
      res is not None and res["engine_settings"]["length"] == 1.3 and res["engine_settings"]["pitch"] == -2.0
      and res["engine_settings"]["soft"] is False and res["engine_settings"]["threads"] == 4
      and res["engine_settings"]["model_path"].endswith(os.path.join("voices", "mine.onnx"))
      and os.path.isabs(res["engine_settings"]["model_path"]), res and res["engine_settings"])
code, res, out = probe({"TTS": "on", "TTS_ENGINE": "piper"}, extra_env={"FFMPEG_PATH": sys.executable})
check("the FFmpeg the bot found is handed to the engine (speech.py can't import music.py)",
      res is not None and res["engine_settings"]["ffmpeg_given"] is True, res)
code, res, out = probe({"TTS": "on", "TTS_ENGINE": "piper", "PIPER_PITCH": "9", "PIPER_LENGTH": "0.1"})
check("the pitch is capped at +4 semitones and the length at 0.5",
      res is not None and res["PIPER_PITCH"] == 4.0 and res["PIPER_LENGTH"] == 0.5, res)
code, res, out = probe({"TTS": "on", "TTS_ENGINE": "piper", "PIPER_PITCH": "-9"})
check("...and the pitch at -4", res is not None and res["PIPER_PITCH"] == -4.0, res)
code, res, out = probe({"TTS": "on", "TTS_ENGINE": "pipr"})
check("a mistyped engine falls back to Kokoro",
      res is not None and res["TTS_ENGINE"] == "kokoro" and res["engine"] == "Kokoro", res)
check("...and says so at startup", any("[WARNING]" in l and "TTS_ENGINE" in l
                                       for l in out.splitlines()), out[-300:])
code, res, out = probe({"TTS": "on", "TTS_ENGINE": "piper", "PIPER_LENGTH": "9", "PIPER_PITCH": "fast",
                        "PIPER_SOFT": "maybe"})
check("bad Piper numbers are clamped or defaulted, never a crash",
      res is not None and res["PIPER_LENGTH"] == 2.0 and res["PIPER_PITCH"] == 1.5
      and res["PIPER_SOFT"] is True, res)
check("...each named in a warning", all(any("[WARNING]" in l and n in l for l in out.splitlines())
                                        for n in ("PIPER_LENGTH", "PIPER_PITCH", "PIPER_SOFT")), out[-400:])
code, res, out = probe({"TTS_ENGINE": "piper"})
check("TTS off -> no speaker, whatever the engine", res is not None and res["speaker"] is False
      and res["engine"] is None, res)

print()
print("=== TTS_ENGINE=elevenlabs and its settings, through a real import of the bot ===")
SECRET = "sk_probe_SECRET_9f8e7d"
code, res, out = probe({"TTS": "on"})
check("ElevenLabs is not built unless asked for", res is not None and res["elevenlabs"] is None, res)
code, res, out = probe({"TTS": "on", "TTS_ENGINE": "elevenlabs", "ELEVENLABS_API_KEY": SECRET,
                        "ELEVENLABS_VOICE_ID": "VoiceId_1"})
el = res and res["elevenlabs"]
check("TTS_ENGINE=elevenlabs builds the ElevenLabs engine with the key, voice and the default model",
      res is not None and res["engine"] == "ElevenLabs" and el and el["key_given"] is True
      and el["voice_id"] == "VoiceId_1" and el["model"] == "eleven_flash_v2_5", res)
check("...fallback Piper by default, a cache, no voice settings, and no fallback built at import",
      el and el["fallback"] == "piper" and el["fallback_kind"] == "PiperEngine" and el["has_cache"]
      and el["settings"] == {} and el["fallback_made"] is False, el)
check("...the key appears in no output and not in the description",
      SECRET not in out and res is not None and SECRET not in res["voice_description"]
      and res["voice_description"] == "ElevenLabs eleven_flash_v2_5 (fallback: piper)", res and res["voice_description"])
check("...and still imports no heavy package at startup", res is not None and not res["torch_imported"], res)
code, res, out = probe({"TTS": "on", "TTS_ENGINE": "elevenlabs", "ELEVENLABS_API_KEY": SECRET,
                        "ELEVENLABS_VOICE_ID": "abc", "ELEVENLABS_MODEL": "eleven_multilingual_v2",
                        "ELEVENLABS_FALLBACK": "kokoro", "ELEVENLABS_STABILITY": "0.3",
                        "ELEVENLABS_SPEED": "1.1"})
el = res and res["elevenlabs"]
check("model, fallback and voice settings reach the engine",
      el and el["model"] == "eleven_multilingual_v2" and el["fallback"] == "kokoro"
      and el["fallback_kind"] == "KokoroEngine" and el["settings"] == {"stability": 0.3, "speed": 1.1}, el)
code, res, out = probe({"TTS": "on", "TTS_ENGINE": "elevenlabs", "ELEVENLABS_API_KEY": SECRET,
                        "ELEVENLABS_VOICE_ID": "bad/id", "ELEVENLABS_MODEL": "no good",
                        "ELEVENLABS_FALLBACK": "espeak", "ELEVENLABS_STABILITY": "lots"})
el = res and res["elevenlabs"]
check("bad values warn by setting name and fall back, never a crash and never the key",
      res is not None and el and el["voice_id"] == "" and el["model"] == "eleven_flash_v2_5"
      and el["fallback"] == "piper" and el["settings"] == {}
      and all(any("[WARNING]" in l and n in l for l in out.splitlines())
              for n in ("ELEVENLABS_VOICE_ID", "ELEVENLABS_MODEL", "ELEVENLABS_FALLBACK", "ELEVENLABS_STABILITY"))
      and SECRET not in out, out[-500:])
code, res, out = probe({"TTS": "on", "TTS_ENGINE": "elevenlabs"})
check("no key or voice id at all still imports fine (the engine warns when it loads)",
      res is not None and res["elevenlabs"] and res["elevenlabs"]["key_given"] is False, out[-300:])
code, res, out = probe({"TTS_ENGINE": "elevenlabs", "ELEVENLABS_API_KEY": SECRET})
check("TTS off -> no speaker and no ElevenLabs engine, whatever the engine", res is not None
      and res["speaker"] is False and res["elevenlabs"] is None and SECRET not in out, res)

print()
print("=== the Vietnamese voice settings, through a real import of the bot ===")
VI_SECRET = "sk_probe_VI_SECRET_1a2b3c"
BASE = {"TTS": "on", "TTS_ENGINE": "elevenlabs", "ELEVENLABS_API_KEY": SECRET, "ELEVENLABS_VOICE_ID": "VoiceId_1"}
code, res, out = probe(BASE)
el = res and res["elevenlabs"]
check("no ELEVENLABS_VI_* settings: no Vietnamese voice (the main voice reads Vietnamese)",
      el and el["vi"] is None and el["vi_ignored"] == "", el)
code, res, out = probe({**BASE, "ELEVENLABS_VI_VOICE_ID": "ViVoice_2"})
el = res and res["elevenlabs"]
check("only ELEVENLABS_VI_VOICE_ID set: the engine gets the voice, and the main key and model",
      el and el["vi"] == {"voice_id": "ViVoice_2", "model": "eleven_flash_v2_5", "settings": {},
                          "key_given": True, "same_key": True}, el)
check("...the description says a Vietnamese voice is on, and shows no id or key",
      res is not None and res["voice_description"] == "ElevenLabs eleven_flash_v2_5 + Vietnamese voice (eleven_flash_v2_5) (fallback: piper)"
      and "ViVoice_2" not in res["voice_description"], res and res["voice_description"])
code, res, out = probe({**BASE, "ELEVENLABS_VI_VOICE_ID": "ViVoice_2", "ELEVENLABS_VI_API_KEY": VI_SECRET,
                        "ELEVENLABS_VI_MODEL": "eleven_v3"})
el = res and res["elevenlabs"]
check("its own key and model reach it, and neither key is in any output",
      el and el["vi"] == {"voice_id": "ViVoice_2", "model": "eleven_v3", "settings": {},
                          "key_given": True, "same_key": False}
      and VI_SECRET not in out and SECRET not in out, el)
code, res, out = probe({**BASE, "ELEVENLABS_VI_VOICE_ID": "ViVoice_2", "ELEVENLABS_SPEED": "1.05",
                        "ELEVENLABS_VI_STABILITY": "0.8", "ELEVENLABS_VI_SPEED": "1.0"})
el = res and res["elevenlabs"]
check("ELEVENLABS_VI_STABILITY/_SPEED reach the Vietnamese voice; ELEVENLABS_SPEED stays on the main one",
      el and el["vi"] and el["vi"]["settings"] == {"stability": 0.8, "speed": 1.0}
      and el["settings"] == {"speed": 1.05}, el)
check("make_engine hands the real saved-settings fetcher to the main and the Vietnamese voice",
      el and el["fetch_real"] is True and el["vi_fetch_real"] is True, el)
code, res, out = probe({**BASE, "ELEVENLABS_VI_SPEED": "0.92"})
check("ELEVENLABS_VI_* settings without ELEVENLABS_VI_VOICE_ID: a warning says they do nothing",
      any("[WARNING]" in l and "ELEVENLABS_VI_VOICE_ID is not" in l for l in out.splitlines()), out[-400:])
check("...and says where Vietnamese goes instead (the main voice, or the English line)",
      any("ELEVENLABS_VI_VOICE_ID is not" in l and "the main voice with the main settings" in l
          and "the English line" in l for l in out.splitlines()), out[-400:])
code, res, out = probe({**BASE, "ELEVENLABS_VI_VOICE_ID": "ViVoice_2", "ELEVENLABS_SPEED": "1.05",
                        "ELEVENLABS_VI_STABILITY": "0.6"})
check("the voice description shows the chosen settings of both voices",
      res is not None and res["voice_description"]
      == "ElevenLabs eleven_flash_v2_5 (speed 1.05) + Vietnamese voice (eleven_flash_v2_5, stability 0.6) (fallback: piper)"
      and not any("ELEVENLABS_VI_VOICE_ID is not" in l for l in out.splitlines()), res and res["voice_description"])
code, res, out = probe({**BASE, "ELEVENLABS_VI_VOICE_ID": "ViVoice_2", "ELEVENLABS_VI_STABILITY": "calm"})
el = res and res["elevenlabs"]
check("a bad ELEVENLABS_VI_STABILITY warns by its own name and is ignored",
      el and el["vi"] and el["vi"]["settings"] == {}
      and any("[WARNING]" in l and "ELEVENLABS_VI_STABILITY" in l for l in out.splitlines()), out[-400:])
code, res, out = probe({**BASE, "ELEVENLABS_VI_VOICE_ID": "bad/id", "ELEVENLABS_VI_MODEL": "no good"})
el = res and res["elevenlabs"]
check("a bad VI voice id or model warns by setting name and is dropped, never a crash",
      el and el["vi"] is None and all(any("[WARNING]" in l and n in l for l in out.splitlines())
                                      for n in ("ELEVENLABS_VI_VOICE_ID", "ELEVENLABS_VI_MODEL")), out[-400:])
code, res, out = probe({**BASE, "ELEVENLABS_VI_VOICE_ID": "ViVoice_2", "ELEVENLABS_VI_API_KEY": "sk bad key"})
el = res and res["elevenlabs"]
check("a VI key with a space turns the Vietnamese voice off with a warning, and its value is never printed",
      el and el["vi"] is None and "sk bad key" not in out
      and any("[WARNING]" in l and "ELEVENLABS_VI_API_KEY" in l for l in out.splitlines()), out[-400:])
code, res, out = probe({**BASE, "ELEVENLABS_VI_VOICE_ID": "ViVoice_2", "ELEVENLABS_VI_MODEL": "eleven_flash_v2"})
el = res and res["elevenlabs"]
check("an English-only VI model is kept out of use, with a warning naming it",
      el and el["vi"] is None and "eleven_flash_v2" in el["vi_ignored"], el)
check("...and /voice's description doesn't claim a Vietnamese voice that is ignored",
      res is not None and "Vietnamese" not in res["voice_description"], res and res["voice_description"])

print()
print("=== a value on the wrong .env line is named by its setting, never repeated ===")
import elevenlabs_tts as el_tts
import logs
import speech

FAKE = "sk_FAKE0123456789abcdef0123456789abcdef"


def leaks(*texts):
    return any(FAKE.lower() in str(t).lower() for t in texts if t)


PARSERS = [
    ("WEB_SEARCH", lambda: [config.parse_bool("WEB_SEARCH", FAKE, True)[1]]),
    ("HISTORY_LIMIT", lambda: [config.parse_int("HISTORY_LIMIT", FAKE, 10, 2)[1]]),
    ("TTS_SPEED", lambda: [config.parse_float("TTS_SPEED", FAKE, 1.0, 0.5, 2.0)[1]]),
    ("OLLAMA_KEEP_ALIVE", lambda: [config.parse_keep_alive("OLLAMA_KEEP_ALIVE", FAKE, "30m")[1]]),
    ("OLLAMA_MODEL", lambda: [config.parse_model_name("OLLAMA_MODEL", FAKE, "d")[1]]),
    ("ELEVENLABS_FALLBACK", lambda: [el_tts.parse_fallback(FAKE)[1]]),
    ("ELEVENLABS_MODEL", lambda: [el_tts.parse_model(FAKE)[1]]),
    ("ELEVENLABS_VI_MODEL", lambda: el_tts.parse_vi_settings("ViVoice_2", None, FAKE)[1]),
    ("ELEVENLABS_VI_API_KEY", lambda: el_tts.parse_vi_settings("ViVoice_2", FAKE + " x", None)[1]),
    ("ELEVENLABS_VOICE_ID", lambda: [el_tts.parse_voice_id(FAKE + " x")[1]]),
    ("ELEVENLABS_STABILITY", lambda: el_tts.parse_voice_settings(FAKE, None, None)[1]),
    ("TTS_ENGINE", lambda: [speech.parse_engine(FAKE)[1]]),
    ("AMY_VOICE", lambda: [speech.parse_voice_recipe(FAKE)[1]]),
    ("AMY_VOICE", lambda: [speech.parse_voice_recipe("af_heart:" + FAKE)[1]]),
    ("PIPER_VOICE", lambda: [speech.parse_piper_voice(FAKE)[1]]),
    ("AMY_LOG_FILE", lambda: [logs.setup_logging(os.path.join(PROJ, "no_such_dir", FAKE, "a.log"))]),
]
for name, call in PARSERS:
    said = [m for m in call() if m]
    check("%s: the message names the setting and not the value" % name,
          len(said) == 1 and name in said[0] and not leaks(*said), said)
logs.setup_logging("")

for name in ("ELEVENLABS_MODEL", "ELEVENLABS_VI_MODEL"):
    check("%s: an eleven_ id is kept" % name,
          el_tts.parse_model("eleven_v3") == ("eleven_v3", None)
          and el_tts.parse_vi_settings(None, None, "eleven_v3") == (("", "", "eleven_v3"), []))
check("a model id without the eleven_ prefix falls back",
      el_tts.parse_model("turbo_v2")[0] == el_tts.DEFAULT_MODEL
      and el_tts.parse_vi_settings(None, None, "turbo_v2")[0][2] == "")

for raw, sent in (("30m", "30m"), ("2h", "2h"), ("0", 0), ("-1", -1), ("-1m", "-1m"), ("1h30m", "1h30m"),
                  ("1.5h", "1.5h"), ("500ms", "500ms"), ("300", 300)):
    check("OLLAMA_KEEP_ALIVE=%s is kept" % raw,
          config.parse_keep_alive("OLLAMA_KEEP_ALIVE", " %s " % raw, "30m")
          == (sent, None))
check("OLLAMA_KEEP_ALIVE: text after a duration is refused",
      config.parse_keep_alive("OLLAMA_KEEP_ALIVE", "3mFAKE", "30m")[0] == "30m")
for raw in ("qwen3.5:2b", "llama3.1:8b-instruct-q4_K_M", "skywork:7b",
            "hf.co/bartowski/Llama-3.2-3B-Instruct-GGUF:Q4_K_M"):
    check("OLLAMA_MODEL=%s is kept" % raw,
          config.parse_model_name("OLLAMA_MODEL", " %s " % raw, "d") == (raw, None))
for raw in ("sk-FAKE-1", "f" * 24 + ".FAKE.x", "NAME=" + "f" * 24):
    said = config.parse_model_name("OLLAMA_MODEL", raw, "d")
    check("OLLAMA_MODEL shaped like a secret (%s...) is refused" % raw[:3],
          said[0] == "d" and "OLLAMA_MODEL" in (said[1] or "") and raw not in (said[1] or ""), said)
check("OLLAMA_MODEL blank -> the default, quietly", config.parse_model_name("OLLAMA_MODEL", " ", "d") == ("d", None))
check("PIPER_VOICE: an upper-case .ONNX file is kept", speech.parse_piper_voice("C:/v/a.ONNX")[1] is None)
check("OLLAMA_KEEP_ALIVE blank -> the default, quietly",
      config.parse_keep_alive("OLLAMA_KEEP_ALIVE", " ", "30m") == ("30m", None))

EVERY = {n: FAKE for n in (
    "DB_PRUNE_DAYS", "HISTORY_LIMIT", "WEB_SEARCH", "OLLAMA_THINK", "OLLAMA_KEEP_ALIVE", "OLLAMA_MODEL", "GUILD_ID",
    "MUSIC_DIR", "FFMPEG_PATH", "TTS_SPEED", "TTS_THREADS", "AMY_VOICE", "PIPER_VOICE", "PIPER_LENGTH",
    "PIPER_PITCH", "PIPER_SOFT", "ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID", "ELEVENLABS_MODEL",
    "ELEVENLABS_FALLBACK", "ELEVENLABS_STABILITY", "ELEVENLABS_SIMILARITY", "ELEVENLABS_SPEED",
    "ELEVENLABS_VI_API_KEY", "ELEVENLABS_VI_MODEL", "ELEVENLABS_VI_STABILITY",
    "ELEVENLABS_VI_SIMILARITY", "ELEVENLABS_VI_SPEED", "DUCK_LEVEL", "VOICE_LEVEL")}
EVERY.update({"TTS": "on", "TTS_ENGINE": "elevenlabs", "ELEVENLABS_VI_VOICE_ID": "ViVoice_2"})
code, res, out = probe(EVERY)
el = res and res["elevenlabs"]
check("with the value on every line, the bot starts and prints it nowhere",
      code == 0 and res is not None and "[WARNING]" in out and not leaks(out), out[-600:])
check("...and the chat model and keep-alive fall back",
      res and (res["DEFAULT_MODEL"], res["OLLAMA_KEEP_ALIVE"]) == ("qwen3.5:2b", "30m"), res and res["OLLAMA_KEEP_ALIVE"])
check("...nor in the voice description or the engines' repr",
      el and el["vi"] and not leaks(res["voice_description"], el["repr"], el["vi_repr"]),
      res and (res["voice_description"], el and el["repr"], el and el["vi_repr"]))
for label, settings in (("piper", {"TTS": "on", "TTS_ENGINE": "piper", "PIPER_VOICE": FAKE}),
                        ("engine", {"TTS": "on", "TTS_ENGINE": FAKE})):
    code, res, out = probe(settings)
    check("%s scenario: not printed and not in the voice description" % label,
          code == 0 and res is not None and not leaks(out, res["voice_description"]),
          res and (res["voice_description"], out[-300:]))

finish("ALL CONFIG TESTS PASSED")
