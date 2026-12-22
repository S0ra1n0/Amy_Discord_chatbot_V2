"""
The optional ElevenLabs engine (elevenlabs_tts.py), with a fake HTTP layer: no network, no key,
no TTS install. A real local HTTP server (127.0.0.1 only) checks the default urllib layer.

Covers: settings parsing; a success; exactly what is sent; the key never in any log line; every
failure kind falls back and still speaks; cool-downs (quota 1 h, rate 1 min, transient 30 s, a
refused key until restart) and recovery; missing settings -> one warning and the fallback; the
fallback created lazily, once, and closed; the replay cache (hits, caps, corrupt files, atomic
writes); none of Piper's processing touching ElevenLabs audio; the source rules.
"""
import ast
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
import os
import shutil
import struct
import sys
import tempfile
import threading
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)

import elevenlabs_tts as el
import speech
from _check import check, finish

KEY = "sk_SECRETKEY_abc123XYZ"
VOICE = "Voice_ID-123"
PCM = b"\x01\x02" * 2400                       # 0.1 s at 24 kHz
FALLBACK_PCM = b"\x05\x00" * 2205              # 0.1 s at 22.05 kHz, what a Piper-like fallback gives


class Records(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        text = record.getMessage()
        if record.exc_info:
            text += " " + repr(record.exc_info[1])
        self.records.append((record.levelno, text))

    def warnings(self):
        return [m for lvl, m in self.records if lvl >= logging.WARNING]

    def everything(self):
        return " ".join(m for _, m in self.records)

    def clear(self):
        self.records.clear()


records = Records()
for name in ("amy.elevenlabs", "amy.speech"):
    lg = logging.getLogger(name)
    lg.addHandler(records)
    lg.setLevel(logging.DEBUG)
    lg.propagate = False


class FakeHttp:
    """Plays back a script of (status, body) or exceptions; the last item repeats."""

    def __init__(self, *script):
        self.script = list(script) or [(200, PCM)]
        self.calls = []

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, dict(headers), body, timeout))
        item = self.script[min(len(self.calls), len(self.script)) - 1]
        if isinstance(item, BaseException):
            raise item
        if len(item) == 2:          # (status, body): a success is audio, an error is JSON
            item = (item[0], item[1], "audio/pcm" if item[0] == 200 else "application/json")
        return item


class FakeFallback(speech.SpeechEngine):
    name = "FakeFallback"
    rate = 22050

    def __init__(self, fail_load=None):
        self.fail_load = fail_load
        self.loads = 0
        self.closed = 0
        self.spoken = []

    def load(self):
        self.loads += 1
        if self.fail_load:
            raise speech.SpeechUnavailable(self.fail_load)

    def synthesize(self, text):
        self.spoken.append(text)
        return FALLBACK_PCM

    def close(self):
        self.closed += 1


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def build(http=None, key=KEY, voice=VOICE, model=el.DEFAULT_MODEL, cache=None, settings=None,
          fallback_engine=None, clock=None):
    """(engine, fake http, list of fallbacks made, clock)."""
    made = []
    clock = clock or Clock()
    http = http if http is not None else FakeHttp()

    def make():
        fb = fallback_engine or FakeFallback()
        made.append(fb)
        return fb

    eng = el.ElevenLabsEngine(key, voice, model=model, fallback="piper", make_fallback=make,
                              voice_settings=settings, cache=cache, http=http, clock=clock)
    eng.load()
    return eng, http, made, clock


FALLBACK_OUT = speech.resample_mono(FALLBACK_PCM, 22050, 24000)

# ======================================================================================
print("=== settings ===")
check("TTS_ENGINE accepts elevenlabs", speech.parse_engine(" ElevenLabs ") == ("elevenlabs", None)
      and "elevenlabs" in speech.ENGINES)
check("...and Kokoro stays the default", speech.parse_engine(None) == ("kokoro", None))
check("voice id: blank -> '', no problem", el.parse_voice_id(None) == ("", None) and el.parse_voice_id(" ") == ("", None))
check("voice id: kept", el.parse_voice_id(" abc_DEF-123 ") == ("abc_DEF-123", None))
v, p = el.parse_voice_id("a/b?x=1")
check("voice id with URL characters is refused (it goes into a URL) and the setting is named",
      v == "" and p is not None and "ELEVENLABS_VOICE_ID" in p and "a/b" not in p, (v, p))
check("model: blank -> the default, flash v2.5", el.parse_model("") == (el.DEFAULT_MODEL, None)
      and el.DEFAULT_MODEL == "eleven_flash_v2_5")
check("model: kept", el.parse_model("eleven_multilingual_v2") == ("eleven_multilingual_v2", None))
m, p = el.parse_model("bad model!")
check("model: junk -> default and a warning naming the setting", m == el.DEFAULT_MODEL and p and "ELEVENLABS_MODEL" in p, (m, p))
check("fallback: default piper, kokoro allowed, any case",
      el.parse_fallback(None) == ("piper", None) and el.parse_fallback(" Kokoro ") == ("kokoro", None))
f, p = el.parse_fallback("espeak")
check("fallback: unknown -> piper and a warning", f == "piper" and p and "ELEVENLABS_FALLBACK" in p, (f, p))
check("voice settings: all blank -> nothing is sent", el.parse_voice_settings(None, "", " ") == ({}, []))
s, probs = el.parse_voice_settings("0.4", "0.9", "1.1")
check("voice settings: values map to the API's names", s == {"stability": 0.4, "similarity_boost": 0.9, "speed": 1.1} and not probs, (s, probs))
s, probs = el.parse_voice_settings("2", "abc", "5")
check("voice settings: clamped or ignored, each problem named",
      s == {"stability": 1.0, "speed": 1.2} and len(probs) == 3
      and "ELEVENLABS_SIMILARITY" in probs[1] and "ignoring" in probs[1], (s, probs))
s, probs = el.parse_voice_settings("0.8", "", "abc", prefix="ELEVENLABS_VI_")
check("voice settings with the VI prefix: problems name ELEVENLABS_VI_*, not the main settings",
      s == {"stability": 0.8} and len(probs) == 1 and "ELEVENLABS_VI_SPEED" in probs[0], (s, probs))
s, probs = el.parse_voice_settings("calm", "x", "", prefix="ELEVENLABS_VI_")
check("...every setting's problem carries the VI prefix",
      s == {} and len(probs) == 2 and "ELEVENLABS_VI_STABILITY" in probs[0]
      and "ELEVENLABS_VI_SIMILARITY" in probs[1], (s, probs))
check("credit rates: flash and turbo 0.5, multilingual 1, unknown None",
      el.credit_rate("eleven_flash_v2_5") == 0.5 and el.credit_rate("eleven_turbo_v2_5") == 0.5
      and el.credit_rate("eleven_multilingual_v2") == 1.0 and el.credit_rate("eleven_v4") is None)

# ======================================================================================
print()
print("=== a success ===")
records.clear()
eng, http, made, clock = build()
out = eng.synthesize("Hello there, friend.")
check("returns the audio exactly as ElevenLabs sent it", out == PCM, len(out))
check("...at 24 kHz, the rate asked for", eng.rate == 24000 and el.OUTPUT_FORMAT == "pcm_24000")
check("one request, to the text-to-speech endpoint of this voice, raw PCM",
      len(http.calls) == 1 and http.calls[0][0]
      == "https://api.elevenlabs.io/v1/text-to-speech/" + VOICE + "?output_format=pcm_24000", http.calls[0][0])
check("the request has a timeout of about 15 s", http.calls[0][3] == 15.0, http.calls[0][3])
check("the fallback was never created", made == [])
check("the characters sent are counted", eng.chars_sent == len("Hello there, friend.") and eng.attempts == 1 and eng.successes == 1)
check("an odd trailing byte is dropped, not played",
      build(FakeHttp((200, PCM + b"\x09")))[0].synthesize("Odd length reply.") == PCM)
check("empty text makes no request", (eng.synthesize("   "), len(http.calls)) == (b"", 1))
check("nothing is logged above INFO on a success", records.warnings() == [], records.warnings())
try:
    el.ElevenLabsEngine(KEY, VOICE).synthesize("x")
    unloaded = False
except speech.SpeechUnavailable:
    unloaded = True
check("an engine that was never loaded refuses", unloaded)

# ======================================================================================
print()
print("=== exactly what is sent ===")
h = http.calls[0][1]
check("headers are only the key, the content type and the agent name",
      set(h) == {"xi-api-key", "Content-Type", "User-Agent"} and h["xi-api-key"] == KEY
      and h["Content-Type"] == "application/json", sorted(h))
body = json.loads(http.calls[0][2])
check("the body is only Amy's text and the model id", body == {"text": "Hello there, friend.", "model_id": "eleven_flash_v2_5"}, body)
check("the key is not in the URL or the body", KEY not in http.calls[0][0] and KEY.encode() not in http.calls[0][2])
eng2, http2, _, _ = build(settings={"stability": 0.4, "speed": 1.1})
eng2.synthesize("With settings.")
check("chosen voice settings are added under voice_settings, nothing else",
      json.loads(http2.calls[0][2]) == {"text": "With settings.", "model_id": "eleven_flash_v2_5",
                                        "voice_settings": {"stability": 0.4, "speed": 1.1}})
check("the engine's repr does not show the key", KEY not in repr(eng) and KEY not in str(eng))

# ======================================================================================
print()
print("=== every failure kind falls back and still speaks ===")
FAILURES = {
    "a server error (500)": (500, b'{"detail": {"message": "boom"}}'),
    "an unavailable service (503)": (503, b""),
    "a rejected key (401)": (401, b'{"detail": {"code": "invalid_api_key", "status": "invalid_api_key"}}'),
    "a forbidden voice (403)": (403, b""),
    "an unknown voice (404)": (404, b'{"detail": {"status": "voice_not_found"}}'),
    "payment required (402)": (402, b'{"detail": {"code": "insufficient_credits"}}'),
    "quota under 401": (401, b'{"detail": {"status": "quota_exceeded", "message": "..."}}'),
    "too many requests (429)": (429, b'{"detail": {"code": "system_busy"}}'),
    "a bad request (400)": (400, b'{"detail": {"code": "invalid_parameters"}}'),
    "a validation error (422)": (422, b'{"detail": [{"msg": "x"}]}'),
    "a redirect (302)": (302, b""),
    "an empty success": (200, b""),
    "a one-byte success": (200, b"\x01"),
    "a timeout": TimeoutError("timed out " + KEY),
    "no network": ConnectionError("unreachable " + KEY),
    "a reset": OSError("reset " + KEY),
}
for label, item in FAILURES.items():
    eng, http, made, clock = build(FakeHttp(item))
    out = eng.synthesize("A line to say.")
    check(f"{label}: the fallback speaks it", out == FALLBACK_OUT and made[0].spoken == ["A line to say."], (len(out), made and made[0].spoken))
check("...a reply that is 'too large' falls back too",
      build(FakeHttp((200, b"\x00\x00" * (el.MAX_RESPONSE_BYTES // 2 + 1))))[0].synthesize("Big one.") == FALLBACK_OUT)
check("fallback audio is resampled to the engine's 24 kHz",
      len(FALLBACK_OUT) == len(speech.resample_mono(FALLBACK_PCM, 22050, 24000)) and abs(len(FALLBACK_OUT) - len(FALLBACK_PCM) * 24000 // 22050) < 8
      and FALLBACK_OUT != FALLBACK_PCM)

# ======================================================================================
print()
print("=== the key is in no log line ===")
records.clear()
for label, item in FAILURES.items():
    eng, http, made, clock = build(FakeHttp(item))
    eng.synthesize("Secret check line.")
    eng.status_line()
    eng.close()
logtext = records.everything()
check("no failure kind put the key into the log", KEY not in logtext and "SECRETKEY" not in logtext, logtext[:200])
check("...nor the text of the exception (only its type)", "unreachable" not in logtext and "timed out" not in logtext)
check("...nor the response body", "boom" not in logtext)
check("...but the log does say what happened (status and code)",
      "HTTP 401, invalid_api_key" in logtext and "HTTP 402, insufficient_credits" in logtext and "HTTP 500" in logtext, logtext[:300])
check("...and never the sentence", "Secret check line" not in logtext)
check("a failure's status line is free of the key too", KEY not in eng.status_line())

# ======================================================================================
print()
print("=== cool-downs and recovery ===")
CL = el.classify_response
check("classify: credits used up is 'quota' by status 402, by the code, and by the code even under 401",
      CL(402, b"")[0] == "quota" and CL(400, b'{"detail": {"code": "insufficient_credits"}}')[0] == "quota"
      and CL(401, b'{"detail": {"status": "quota_exceeded"}}') == ("quota", "quota_exceeded"))
check("classify: a refused key, voice or plan (401, 403, 404) is 'config'; invalid_api_key keeps its code",
      CL(401, b'{"detail": {"code": "invalid_api_key"}}') == ("config", "invalid_api_key")
      and CL(403, b"")[0] == "config" and CL(404, b"")[0] == "config")
check("classify: 429 is 'rate'; 5xx and 408 'transient'; other 4xx and redirects 'request'",
      CL(429, b"")[0] == "rate" and CL(500, b"")[0] == "transient" and CL(503, b"")[0] == "transient"
      and CL(408, b"")[0] == "transient" and CL(400, b"")[0] == "request" and CL(422, b"[]")[0] == "request"
      and CL(302, b"")[0] == "request")
check("error_code is lower-case letters, digits and underscore only, at most 40 characters, from any shape of body",
      el.error_code(b'{"detail": {"code": "Weird CODE!!\\n' + b"x" * 80 + b'"}}') == "weird_code" + "x" * 30
      and el.error_code(b"<html>") == "" and el.error_code(b'{"detail": "Quota Exceeded"}') == "quota_exceeded"
      and el.error_code(b'{"detail": [1]}') == "" and el.error_code(b"insufficient_credits here") == "insufficient_credits")
records.clear()
eng, http, made, clock = build(FakeHttp((401, b'{"detail": {"status": "quota_exceeded"}}'), (200, PCM)))
eng.synthesize("Quota hidden under 401.")
clock.t += 3000
eng.synthesize("Still inside the hour.")
check("quota under 401 pauses for an hour (not until restart) and is described as credits used up",
      len(http.calls) == 1 and "credits used up" in eng.status_line() and "ELEVENLABS_API_KEY" not in " ".join(records.warnings()), (len(http.calls), records.warnings()))
clock.t += 700
check("...and ElevenLabs is tried again after it", eng.synthesize("After the hour.") == PCM)
records.clear()
eng, http, made, clock = build(FakeHttp((402, b'{"detail": {"code": "insufficient_credits"}}'), (200, PCM)))
a = eng.synthesize("First after quota.")
n = len(http.calls)
b = eng.synthesize("Second line.")
c = eng.synthesize("Third line.")
check("quota: the first line falls back", a == FALLBACK_OUT)
check("...and the next ones don't call ElevenLabs at all", len(http.calls) == n == 1 and b == c == FALLBACK_OUT, len(http.calls))
check("...with ONE warning, not one per line", len(records.warnings()) == 1 and "credits used up" in records.warnings()[0], records.warnings())
check("...the status line says so", "credits used up" in eng.status_line() and "min" in eng.status_line(), eng.status_line())
clock.t += el.QUOTA_COOLDOWN - 5
eng.synthesize("Still waiting.")
check("quota: still cooling just before the hour is up", len(http.calls) == 1)
clock.t += 10
d = eng.synthesize("After the hour.")
check("quota: after an hour ElevenLabs is tried again and used when it works",
      len(http.calls) == 2 and d == PCM and "working" in eng.status_line(), (len(http.calls), eng.status_line()))
check("...and the recovery is logged", "working again" in records.everything())

records.clear()
eng, http, made, clock = build(FakeHttp((401, b'{"detail": {"code": "invalid_api_key"}}'), (200, PCM)))
eng.synthesize("One.")
clock.t += 10 * 24 * 3600
eng.synthesize("Ten days later.")
check("a refused key: no retry, however long it waits (until restart)",
      len(http.calls) == 1 and len(records.warnings()) == 1 and "ELEVENLABS_API_KEY" in records.warnings()[0], (len(http.calls), records.warnings()))
check("...the status line says until restart", "until restart" in eng.status_line(), eng.status_line())

eng, http, made, clock = build(FakeHttp((429, b""), (200, PCM)))
eng.synthesize("A.")
eng.synthesize("B.")
clock.t += el.RATE_COOLDOWN + 1
check("429: a one minute pause, then it tries again",
      len(http.calls) == 1 and eng.synthesize("C.") == PCM and len(http.calls) == 2)

eng, http, made, clock = build(FakeHttp(TimeoutError(), (200, PCM)))
eng.synthesize("A.")
eng.synthesize("B.")
check("a timeout: later lines don't each wait 15 s (30 s pause)", len(http.calls) == 1)
clock.t += el.TRANSIENT_COOLDOWN + 1
check("...then it tries again", eng.synthesize("C.") == PCM and len(http.calls) == 2)

records.clear()
eng, http, made, clock = build(FakeHttp((400, b'{"detail": {"code": "invalid_parameters"}}')))
eng.synthesize("A line.")
eng.synthesize("Another line.")
check("a bad single request has no cool-down", len(http.calls) == 2)

records.clear()
eng, http, made, clock = build(FakeHttp((503, b"")))
for i in range(4):
    eng.synthesize(f"Line {i}.")
    clock.t += el.TRANSIENT_MAX + 1
check("the same failure again and again warns once (the repeats are DEBUG)", len(records.warnings()) == 1, records.warnings())

records.clear()
eng, http, made, clock = build(FakeHttp((402, b""), (402, b""), (402, b"")))
for i in range(3):
    eng.synthesize(f"Line {i}.")
    clock.t += el.QUOTA_COOLDOWN + 1
check("quota still empty each hour: one WARNING, then an INFO per hour",
      len(records.warnings()) == 1 and sum(1 for lvl, _ in records.records if lvl == logging.INFO and "refused" in _) == 2,
      records.records)

# ======================================================================================
print()
print("=== missing settings ===")
records.clear()
eng, http, made, clock = build(key="")
check("no key: load logs ONE warning naming the setting, and loads the fallback now",
      len(records.warnings()) == 1 and "ELEVENLABS_API_KEY" in records.warnings()[0]
      and "VOICE_ID" not in records.warnings()[0] and len(made) == 1 and made[0].loads == 1, (records.warnings(), len(made)))
for i in range(3):
    out = eng.synthesize(f"Line number {i}.")
check("...every line is spoken by the fallback, ElevenLabs is never called, no more warnings",
      out == FALLBACK_OUT and http.calls == [] and len(records.warnings()) == 1 and len(made[0].spoken) == 3)
check("...the status line names the missing setting", "ELEVENLABS_API_KEY not set" in eng.status_line(), eng.status_line())
records.clear()
eng, http, made, clock = build(key="  ", voice="")
check("both missing: one warning naming both", len(records.warnings()) == 1
      and "ELEVENLABS_API_KEY" in records.warnings()[0] and "ELEVENLABS_VOICE_ID" in records.warnings()[0], records.warnings())
eng, http, made, clock = build(voice="bad/id")
check("an unusable voice id counts as missing", eng.missing == ["ELEVENLABS_VOICE_ID"] and eng.synthesize("Hello world.") == FALLBACK_OUT)
records.clear()
try:
    build(key="", fallback_engine=FakeFallback(fail_load="Piper isn't installed"))
    raised = None
except speech.SpeechUnavailable as e:
    raised = str(e)
check("missing settings AND no working fallback: the load fails with the reason (Amy stays text-only)",
      raised is not None and "Piper isn't installed" in raised, raised)

# ======================================================================================
print()
print("=== the fallback is lazy, reused once, and closed ===")
fb = FakeFallback()
eng, http, made, clock = build(FakeHttp((500, b""), (500, b"")), fallback_engine=fb)
check("with good settings the fallback is not created at load", made == [])
eng.synthesize("One.")
clock.t += 100
eng.synthesize("Two.")
check("created on first need, loaded once, reused", len(made) == 1 and fb.loads == 1 and fb.spoken == ["One.", "Two."], (len(made), fb.loads))
eng.close()
eng.close()
check("close() closes it (and twice is harmless)", fb.closed == 1)
try:
    eng.synthesize("After close.")
    refused = False
except speech.SpeechUnavailable:
    refused = True
check("after close() the engine refuses to speak", refused)
records.clear()
bad = FakeFallback(fail_load="no piper here")
eng, http, made, clock = build(FakeHttp((500, b"")), fallback_engine=bad)
errs = 0
for i in range(3):
    try:
        eng.synthesize(f"Line {i}.")
    except speech.SpeechUnavailable:
        errs += 1
    clock.t += 10
check("a fallback that can't start raises each time, is tried once inside the back-off, and warned about once",
      errs == 3 and bad.loads == 1 and sum("fallback voice can't start" in w for w in records.warnings()) == 1, (errs, bad.loads, records.warnings()))
clock.t += el.FALLBACK_RETRY + 1
bad.fail_load = None
try:
    healed = eng.synthesize("After the fix.") == FALLBACK_OUT
except speech.SpeechUnavailable:
    healed = False
check("...and is tried again after the back-off, so a fixed install heals without a restart",
      healed and bad.loads == 2, bad.loads)

# ======================================================================================
print()
print("=== the replay cache ===")
tmp = tempfile.mkdtemp(prefix="amy_el_")
cdir = os.path.join(tmp, "cache")
try:
    cache = el.AudioCache(cdir)
    eng, http, made, clock = build(cache=cache)
    eng.synthesize_repeating("Up next, a song.")
    out = eng.synthesize_repeating("Up next, a song.")
    check("the same line twice costs one request", len(http.calls) == 1 and out == PCM and eng.cache_hits == 1 and eng.chars_sent == len("Up next, a song."))
    eng.synthesize_repeating("A different line.")
    check("a different line is a new request", len(http.calls) == 2)
    files = os.listdir(cdir)
    check("files are named by a hash, not by the text, and no temp files are left",
          all(f.endswith(".pcm") and len(f) == 68 for f in files) and len(files) == 2, files)
    check("the key is not in the cache files",
          all(KEY.encode() not in open(os.path.join(cdir, f), "rb").read() for f in files))
    base = el.cache_key(VOICE, "m", {}, "t")
    check("the cache key depends on voice, model, settings and text",
          len({base, el.cache_key("v2", "m", {}, "t"), el.cache_key(VOICE, "m2", {}, "t"),
               el.cache_key(VOICE, "m", {"speed": 1.1}, "t"), el.cache_key(VOICE, "m", {}, "t2")}) == 5)
    eng_b, http_b, _, _ = build(cache=cache, model="eleven_multilingual_v2")
    eng_b.synthesize_repeating("Up next, a song.")
    check("another model never reuses a line rendered by this one", len(http_b.calls) == 1)
    eng, http, made, clock = build(cache=cache)
    n_files = len(os.listdir(cdir))
    eng.synthesize("A chat reply nobody will say twice.")
    eng.synthesize("A chat reply nobody will say twice.")
    check("chat text (synthesize) is never saved: two calls, two requests, no new file",
          len(http.calls) == 2 and len(os.listdir(cdir)) == n_files, (len(http.calls), len(os.listdir(cdir)) - n_files))
    eng.synthesize("Up next, a song.")
    check("...but it does read a line the fixed-line path saved", len(http.calls) == 2 and eng.cache_hits == 1)
    # while cooling down, cached lines still play in Amy's real voice
    eng, http, made, clock = build(FakeHttp((402, b"")), cache=cache)
    eng.synthesize("Never seen before.")           # quota -> cooldown (and a fallback line)
    cached = eng.synthesize("Up next, a song.")
    check("a cached line is still free and in her real voice during a cool-down", cached == PCM and len(http.calls) == 1)
    check("...and lines spoken by the fallback are never cached",
          not any(el.cache_key(VOICE, el.DEFAULT_MODEL, {}, "Never seen before.") in f for f in os.listdir(cdir)))
    # corrupt entries
    key = el.cache_key(VOICE, el.DEFAULT_MODEL, {}, "Corrupt me.")
    path = os.path.join(cdir, key + ".pcm")
    good = el.AudioCache(cdir)
    good.put(key, PCM)
    whole = open(path, "rb").read()
    for label, damage in (("garbage", b"not an entry at all"), ("empty", b""), ("truncated", whole[:-7]),
                          ("wrong magic", b"XXXXXX\n" + whole[7:]), ("extra bytes", whole + b"zz"),
                          ("odd length", whole[:11] + b"\x01\x00\x00\x00" [:0] + whole[11:-1])):
        with open(path, "wb") as f:
            f.write(damage)
        check(f"a corrupt entry ({label}) is a miss and is deleted", good.get(key) is None and not os.path.exists(path))
    with open(path, "wb") as f:
        f.write(b"garbage")
    eng, http, made, clock = build(cache=cache)
    out = eng.synthesize_repeating("Corrupt me.")
    check("...and the engine just fetches it again", out == PCM and len(http.calls) == 1 and good.get(key) == PCM)
    check("a missing cache folder is created on the first save", os.path.isdir(cdir))
    check("an unreadable folder never raises", el.AudioCache(os.path.join(tmp, "nope")).get("ab") is None)

    # caps
    capdir = os.path.join(tmp, "capped")
    small = el.AudioCache(capdir, max_entries=3, max_bytes=10 ** 6)
    for i in range(5):
        small.put(f"{i:064d}", PCM)
        os.utime(os.path.join(capdir, f"{i:064d}.pcm"), (1000 + i, 1000 + i))   # entry i is i seconds "newer"
        small.prune()
    left = sorted(os.listdir(capdir))
    check("capped by count: the newest 3 stay, the oldest are deleted first",
          left == [f"{i:064d}.pcm" for i in (2, 3, 4)], left)
    small.get(f"{2:064d}")                          # a hit refreshes it
    small.put(f"{9:064d}", PCM)
    left = sorted(os.listdir(capdir))
    check("a hit counts as use: the entry just read is not the next one deleted",
          f"{2:064d}.pcm" in left and f"{3:064d}.pcm" not in left, left)
    bytedir = os.path.join(tmp, "bytes")
    big = el.AudioCache(bytedir, max_entries=100, max_bytes=3 * (len(PCM) + 11) + 5)
    for i in range(6):
        big.put(f"{i:064d}", PCM)
        os.utime(os.path.join(bytedir, f"{i:064d}.pcm"), (2000 + i, 2000 + i))
        big.prune()
    total = sum(os.path.getsize(os.path.join(bytedir, f)) for f in os.listdir(bytedir))
    check("capped by size: total stays under max_bytes", total <= big.max_bytes and len(os.listdir(bytedir)) == 3, (total, os.listdir(bytedir)))
    big.put("f" * 64, b"\x00\x00" * big.max_bytes)
    check("a single line bigger than the whole cap is not stored", not os.path.exists(os.path.join(bytedir, "f" * 64 + ".pcm")))
    check("the shipped caps are 200 lines and 50 MB", el.CACHE_MAX_ENTRIES == 200 and el.CACHE_MAX_BYTES == 50 * 1024 * 1024)

    # atomic writes
    atomic = os.path.join(tmp, "atomic")
    real_replace = os.replace
    os.replace = lambda *a, **k: (_ for _ in ()).throw(OSError("disk says no"))
    try:
        records.clear()
        el.AudioCache(atomic).put("a" * 64, PCM)
    finally:
        os.replace = real_replace
    check("a failed save raises nothing, leaves no half file and no temp file",
          os.listdir(atomic) == [] and any("couldn't save" in w for w in records.warnings()), (os.listdir(atomic), records.warnings()))
    el.AudioCache(atomic).put("b" * 64, PCM)
    stale = os.path.join(atomic, "abandoned.tmp")
    with open(stale, "wb") as f:
        f.write(b"x")
    os.utime(stale, (1, 1))
    el.AudioCache(atomic).prune()
    check("an abandoned temp file is cleared by the next prune, real entries are kept",
          os.listdir(atomic) == ["b" * 64 + ".pcm"], os.listdir(atomic))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# ======================================================================================
print()
print("=== Piper's processing never touches ElevenLabs audio ===")
real_piper_text, real_run = speech.piper_text, speech.subprocess.run
touched = []
speech.piper_text = lambda t: touched.append("piper_text") or t
speech.subprocess.run = lambda *a, **k: touched.append("ffmpeg") or (_ for _ in ()).throw(OSError("no"))
try:
    eng, http, made, clock = build()
    out = eng.synthesize("Feat. Sade, number 3, 2 min.")
finally:
    speech.piper_text, speech.subprocess.run = real_piper_text, real_run
check("a success is the API's audio byte for byte: no piper_text, no FFmpeg run",
      out == PCM and touched == [] and json.loads(http.calls[0][2])["text"] == "Feat. Sade, number 3, 2 min.", touched)
tree = ast.parse(open(os.path.join(PROJ, "elevenlabs_tts.py"), encoding="utf-8").read())
names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
check("elevenlabs_tts.py never refers to the Piper steps (piper_text, the filter chain, rubberband, ffmpeg)",
      not names & {"piper_text", "piper_filter_chain", "RUBBERBAND_OPTIONS", "VOICE_EQ", "DEESSER", "PiperEngine", "subprocess"}, names & {"piper_text", "piper_filter_chain"})

# ======================================================================================
print()
print("=== through Speaker ===")


async def speaker_run():
    eng, http, made, clock = build(FakeHttp((200, PCM), (500, b"")))
    sp = speech.Speaker(eng, level=1.0)
    ok = await sp.start()
    first = await sp.frames_for("Spoken by ElevenLabs.", repeating=True)
    second = await sp.frames_for("Spoken by the fallback.")
    sp.close()
    return ok, first, second, made


ok, first, second, made = asyncio.run(speaker_run())
check("Speaker loads it, frames its audio, and speaks the fallback's when it fails",
      ok and len(first) == 5 and len(second) == 5 and all(len(f) == speech.FRAME_BYTES for f in first + second), (ok, len(first), len(second)))
check("Speaker.close() closes the fallback", made and made[0].closed == 1)

# ======================================================================================
print()
print("=== visibility ===")
eng, http, made, clock = build(model="eleven_flash_v2_5")
eng.synthesize("Twenty characters!!")
line = eng.status_line()
check("the status line counts characters and shows about half as many credits for Flash",
      "19 characters sent" in line and "about 10 credits" in line and "working" in line, line)
eng, http, made, clock = build(model="eleven_v4")
eng.synthesize("Unknown rate.")
check("a model with an unknown rate shows no credit figure", "credits" not in eng.status_line().replace("credits used up", ""), eng.status_line())
records.clear()
eng, http, made, clock = build()
for i in range(el.LOG_USAGE_EVERY):
    eng.synthesize(f"Distinct line number {i}.")
check("every N requests the usage is logged at INFO (and it is all that is logged)",
      sum(1 for lvl, m in records.records if lvl == logging.INFO and "characters sent" in m) == 1, records.records[-3:])
check("format_elevenlabs names the model and the fallback", el.format_elevenlabs("m", "piper") == "ElevenLabs m (fallback: piper)")

from _fakes import load_bot
amy = load_bot()
eng, http, made, clock = build(FakeHttp((200, PCM), (402, b"")))
eng.synthesize("Count me.")
eng.synthesize("A second line.")
amy.speaker = speech.Speaker(eng)
amy.speaker.state = "ready"
report = amy.voice_status(1)
check("/voice shows the ElevenLabs usage line: characters sent and the fallback state",
      "ElevenLabs: 9 characters sent since start" in report and "credits used up" in report and KEY not in report, report)
amy.speaker = speech.Speaker(FakeFallback())
amy.speaker.state = "ready"
check("...and only for the ElevenLabs engine", "ElevenLabs:" not in amy.voice_status(1))

# ======================================================================================
print()
print("=== review fixes ===")
import http.client as _httpclient
# -- 1. a key the HTTP library would choke on ----------------------------------------------
for label, bad_key in (("an embedded newline", "sk_abc\ndef"), ("smart quotes", "sk_“quoted”"),
                       ("a space", "sk abc"), ("a tab", "sk\tabc")):
    records.clear()
    eng, http, made, clock = build(key=bad_key)
    out = eng.synthesize("A line to say.")
    logtext = records.everything()
    check(f"a key with {label} is unusable: one warning naming the setting, never the value, the fallback speaks",
          eng.missing == ["ELEVENLABS_API_KEY"] and len(records.warnings()) == 1
          and "ELEVENLABS_API_KEY" in records.warnings()[0] and "abc" not in logtext and "quoted" not in logtext
          and http.calls == [] and out == FALLBACK_OUT, (eng.missing, records.warnings()))
check("a normal key is accepted", build()[0].missing == [])
for label, exc, tname in (("a ValueError quoting the header", ValueError(f"Invalid header value {KEY!r}"), "ValueError"),
                          ("a UnicodeEncodeError", UnicodeEncodeError("latin-1", KEY, 0, 1, f"bad {KEY}"), "UnicodeEncodeError"),
                          ("an HTTPException", _httpclient.HTTPException(KEY), "HTTPException")):
    records.clear()
    eng, http, made, clock = build(FakeHttp(exc))
    try:
        out = eng.synthesize("A line to say.")
    except Exception as e:      # the bug being guarded: the exception (and the key in it) escapes
        out = None
        records.records.append((logging.ERROR, "escaped: " + type(e).__name__))
    check(f"{label} from the HTTP layer falls back, logs only its type, and the key is in no log line",
          out == FALLBACK_OUT and KEY not in records.everything() and "Invalid header" not in records.everything()
          and tname in records.everything(), records.records)

# -- 2. back-off on repeated transient failures --------------------------------------------
eng, http, made, clock = build(FakeHttp((503, b""), (503, b""), (503, b""), (503, b""), (503, b""),
                                        (503, b""), (503, b""), (200, PCM), (503, b"")))
waits = []
for i in range(7):
    eng.synthesize(f"Line {i}.")
    waits.append(round(eng._until - clock.t))
    clock.t += waits[-1] + 1
check("repeated transient failures back off: 30, 60, 120, 240, 480, then 600 s",
      waits == [30, 60, 120, 240, 480, 600, 600], waits)
eng.synthesize("A success.")
eng.synthesize("Failing again.")
check("a success resets the back-off to 30 s", round(eng._until - clock.t) == 30, eng._until - clock.t)

# -- 3. fallback checks at startup, retried later, closed mid-load -------------------------
records.clear()
made2 = []
eng = el.ElevenLabsEngine(KEY, VOICE, fallback="piper", make_fallback=lambda: made2.append(1) or FakeFallback(),
                          http=FakeHttp(), fallback_check=lambda: "Piper isn't installed - run: pip install -r requirements-piper.txt")
eng.load()
check("a fallback that looks uninstalled is warned about at startup, by setting name, without starting anything",
      len(records.warnings()) == 1 and "ELEVENLABS_FALLBACK=piper" in records.warnings()[0]
      and "requirements-piper.txt" in records.warnings()[0] and made2 == [], records.warnings())
check("...and the load itself still succeeds (ElevenLabs may work fine)", eng.synthesize("Works fine here.") == PCM)
eng = el.ElevenLabsEngine(KEY, VOICE, make_fallback=lambda: FakeFallback(), http=FakeHttp(), fallback_check=lambda: None)
records.clear()
eng.load()
check("a fallback that looks fine adds no warning", records.warnings() == [])
nowhere = os.path.join(tempfile.gettempdir(), "amy_no_such_voice.onnx")
check("piper_install_problem names the missing voice files and the download command",
      "download-piper" in (speech.piper_install_problem(nowhere) or ""), speech.piper_install_problem(nowhere))
check("kokoro_install_problem names the missing files and the download command",
      "speech.py download" in (speech.kokoro_install_problem(speech.DEFAULT_RECIPE, nowhere) or ""),
      speech.kokoro_install_problem(speech.DEFAULT_RECIPE, nowhere))


class ClosingFallback(FakeFallback):
    """Its load() is slow enough for close() to run in the middle of it."""
    engine = None

    def load(self):
        super().load()
        self.engine.close()


cf = ClosingFallback()
eng, http, made, clock = build(FakeHttp((500, b"")), fallback_engine=cf)
cf.engine = eng
try:
    eng.synthesize("Closed while loading.")
    refused = False
except speech.SpeechUnavailable:
    refused = True
check("close() during the fallback's load: the new fallback is closed, not leaked, and nothing is spoken",
      refused and cf.closed == 1 and eng._fallback is None and cf.spoken == [], (refused, cf.closed))

# -- 4. a persistent 4xx --------------------------------------------------------------------
BADREQ = (400, b'{"detail": {"code": "invalid_parameters"}}')
records.clear()
eng, http, made, clock = build(FakeHttp(BADREQ, BADREQ, (200, PCM)))
eng.synthesize("One.")
eng.synthesize("Two.")
eng.synthesize("Three.")
check("the same 4xx twice in a row pauses ElevenLabs for 5 minutes (no third request)",
      len(http.calls) == 2 and round(eng._until - clock.t) == 300, (len(http.calls), eng._until))
check("...with one clear warning at the pause", sum("same error twice" in w for w in records.warnings()) == 1, records.warnings())
clock.t += 301
check("...then it is tried again and works", eng.synthesize("Four.") == PCM and len(http.calls) == 3)
eng, http, made, clock = build(FakeHttp(BADREQ, (422, b"[]"), BADREQ, (200, PCM)))
for i in range(4):
    eng.synthesize(f"Line {i}.")
check("different 4xx errors alternating never trigger the pause", len(http.calls) == 4)
eng, http, made, clock = build(FakeHttp(BADREQ, (200, PCM), BADREQ, (200, PCM)))
for i in range(4):
    eng.synthesize(f"Line {i}.")
check("a success in between resets the count", len(http.calls) == 4)
for body in (b'{"detail": {"code": "voice_not_found"}}', b'{"detail": {"status": "model_not_found"}}'):
    check("a not-found style body code is 'config' even under 400",
          el.classify_response(400, body)[0] == "config", body)


# -- 5. state() while another thread clears the cool-down ----------------------------------
class Racy(el.ElevenLabsEngine):
    _reads = 0
    _u = None

    @property
    def _until(self):
        self._reads += 1
        return self._u if self._reads <= 1 else None

    @_until.setter
    def _until(self, value):
        self._u = value


racy = Racy(KEY, VOICE, make_fallback=lambda: FakeFallback(), http=FakeHttp(), clock=Clock())
racy.load()
racy._u, racy._reads = 1000.0 + 600, 0
try:
    survived = "using piper" in racy.state()
except TypeError:
    survived = False
check("state() reads the cool-down once, so it can't hit a None from a race", survived)

# -- 6. characters are counted on success only ----------------------------------------------
eng, http, made, clock = build(FakeHttp((500, b""), (200, PCM)))
eng.synthesize("This one fails.")
check("a failed request adds no characters and no credits", eng.chars_sent == 0 and eng.attempts == 1 and eng.successes == 0
      and "0 characters" in eng.status_line() and "about 0 credits" in eng.status_line(), eng.status_line())
clock.t += 31
eng.synthesize("This one works.")
check("...a success adds its characters; attempts are counted separately",
      eng.chars_sent == len("This one works.") and eng.attempts == 2 and eng.successes == 1)

# -- 7. only fixed lines are saved; a save failure is warned about once --------------------
tmp7 = tempfile.mkdtemp(prefix="amy_el7_")
try:
    c7 = el.AudioCache(os.path.join(tmp7, "c"))
    real_replace = os.replace
    os.replace = lambda *a, **k: (_ for _ in ()).throw(OSError("locked"))
    records.clear()
    try:
        c7.put("a" * 64, PCM)
        c7.put("b" * 64, PCM)
        c7.put("c" * 64, PCM)
    finally:
        os.replace = real_replace
    check("a cache save that keeps failing logs one WARNING, then DEBUG",
          len(records.warnings()) == 1 and sum("couldn't save" in m for _, m in records.records) == 3, records.records)
finally:
    shutil.rmtree(tmp7, ignore_errors=True)


class Recording(speech.FakeEngine):
    def __init__(self):
        super().__init__()
        self.repeating = []

    def synthesize_repeating(self, text):
        self.repeating.append(text)
        return self.synthesize(text)


async def which_path():
    rec = Recording()
    sp = speech.Speaker(rec)
    await sp.start()
    await sp.frames_for("A chat line.")
    await sp.frames_for("A fixed line.", repeating=True)
    return rec


rec = asyncio.run(which_path())
check("Speaker.frames_for(repeating=True) uses the engine's fixed-line path, and only then",
      rec.repeating == ["A fixed line."] and rec.spoken == ["A chat line.", "A fixed line."], (rec.repeating, rec.spoken))
check("an engine without a cache just speaks (the base class falls through)",
      speech.FakeEngine().synthesize_repeating("x") == speech.FakeEngine().synthesize("x"))

seen_calls = []
amy.can_speak = lambda guild: True
amy._queue_utterance = lambda guild, sentences, repeating=False: seen_calls.append((sentences, repeating))


class G:
    id = 1


amy.announce(G(), "pause")
amy.speak(G(), "This is a chat reply, said once.")
check("announce() marks its line as repeating; a plain speak() (chat replies) does not",
      len(seen_calls) == 2 and seen_calls[0][1] is True and seen_calls[1][1] is False, seen_calls)

# -- review round 2 ---------------------------------------------------------------------
check("a trailing newline is not accepted by the key or voice id checks (fullmatch, not '$')",
      build(key=KEY + chr(10))[0].missing == ["ELEVENLABS_API_KEY"]
      and build(voice=VOICE + chr(10))[0].missing == ["ELEVENLABS_VOICE_ID"])
check("...nor by parse_voice_id/parse_model after the strip, inner newlines included",
      el.parse_voice_id("ab" + chr(10) + "cd")[0] == "" and el.parse_model("m" + chr(10) + "x")[0] == el.DEFAULT_MODEL)
bad2 = FakeFallback(fail_load="gone")
eng, http, made, clock = build(FakeHttp((500, b"")), fallback_engine=bad2)
try:
    eng.synthesize("Fails.")
except speech.SpeechUnavailable:
    pass
bad2.fail_load = None
eng.load()
check("load() forgets an earlier fallback failure instead of waiting out its back-off",
      eng._fallback_error is None and eng._fallback_failures == 0 and eng._fallback_retry_at == 0.0)
eng2, http2, made2b, clock2 = build(FakeHttp((500, b"")))
eng2.synthesize("One.")
held = threading.Event()
eng2._lock.acquire()
t = threading.Thread(target=eng2.close)
t.start()
time.sleep(0.3)
blocked = t.is_alive() and not eng2._closed
eng2._lock.release()
t.join(2)
check("close() waits for the hand-over lock (so it can't land between the check and the assignment)",
      blocked and eng2._closed and made2b[0].closed == 1, (blocked, eng2._closed))
eng3, http3, made3, clock3 = build(FakeHttp((500, b"")))
eng3._lock.acquire()
out3 = []
t = threading.Thread(target=lambda: out3.append(eng3.synthesize("Needs the fallback.")))
t.start()
time.sleep(0.3)
waiting = t.is_alive() and eng3._fallback is None
eng3._lock.release()
t.join(2)
check("assigning a freshly loaded fallback takes the same lock, then completes",
      waiting and out3 == [FALLBACK_OUT] and eng3._fallback is not None, (waiting, out3))

# -- 8. the reply must be audio ---------------------------------------------------------------
tmp8 = tempfile.mkdtemp(prefix="amy_el8_")
try:
    c8 = el.AudioCache(os.path.join(tmp8, "c"))
    records.clear()
    eng, http, made, clock = build(FakeHttp((200, PCM, "text/html; charset=utf-8")), cache=c8)
    out = eng.synthesize_repeating("Is this audio at all?")
    check("a 200 that isn't audio/* is not played, not cached, and the fallback speaks (transient)",
          out == FALLBACK_OUT and not os.path.exists(c8.folder) and "isn't audio" in records.everything()
          and eng.chars_sent == 0, (len(out), records.records))
    for ok_type in ("audio/pcm", "Audio/PCM; rate=24000", "audio/mpeg"):
        eng, http, made, clock = build(FakeHttp((200, PCM, ok_type)))
        check(f"content type {ok_type!r} is accepted", eng.synthesize("A fine line.") == PCM)
    for ok_type in ("application/octet-stream", ""):
        eng, http, made, clock = build(FakeHttp((200, PCM, ok_type)))
        check(f"content type {ok_type!r} is played (the real API's type for PCM isn't confirmed)",
              eng.synthesize("A fine line.") == PCM)
    for bad_type in ("application/json", "application/problem+json; charset=utf-8", "text/plain", "TEXT/HTML"):
        eng, http, made, clock = build(FakeHttp((200, PCM, bad_type)))
        check(f"content type {bad_type!r} is refused", eng.synthesize("Not audio.") == FALLBACK_OUT)
    records.clear()
    eng, http, made, clock = build(FakeHttp((200, PCM, "audio/pcm;rate=24000")))
    eng.synthesize("First.")
    eng.synthesize("Second.")
    check("the first success logs the content type once, at DEBUG",
          sum("Content-Type audio/pcm" in m and lvl == logging.DEBUG for lvl, m in records.records) == 1, records.records)
finally:
    shutil.rmtree(tmp8, ignore_errors=True)

# ======================================================================================
print()
print("=== the real HTTP layer, against a local server ===")
os.environ["NO_PROXY"] = "127.0.0.1"
os.environ["no_proxy"] = "127.0.0.1"
seen = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        seen.append((self.path, dict(self.headers), self.rfile.read(n)))
        if self.path.startswith("/ok"):
            self.send_response(200)
            self.send_header("Content-Type", "audio/pcm")
            self.send_header("Content-Length", str(len(PCM)))
            self.end_headers()
            self.wfile.write(PCM)
        elif self.path.startswith("/html"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(PCM)))
            self.end_headers()
            self.wfile.write(PCM)
        elif self.path.startswith("/slowheaders"):
            time.sleep(5)               # longer than the old 4 s per-operation cap
            self.send_response(200)
            self.send_header("Content-Type", "audio/pcm")
            self.send_header("Content-Length", str(len(PCM)))
            self.end_headers()
            self.wfile.write(PCM)
        elif self.path.startswith("/stall"):
            self.send_response(200)
            self.send_header("Content-Type", "audio/pcm")
            self.send_header("Content-Length", "100000")
            self.end_headers()
            self.wfile.flush()
            time.sleep(6)
        elif self.path.startswith("/denied"):
            data = b'{"detail": {"code": "invalid_api_key"}}'
            self.send_response(401)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", "/ok-after-redirect")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path.startswith("/drip"):
            self.send_response(200)
            self.send_header("Content-Length", "100000")
            self.end_headers()
            try:
                for _ in range(20):
                    self.wfile.write(b"\x00" * 100)
                    self.wfile.flush()
                    time.sleep(0.15)
            except OSError:
                pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_address[1]}"
try:
    status, data, ctype = el.urllib_post(base + "/ok", el.request_headers(KEY), b'{"text": "hi"}', 5.0)
    check("a 200 returns the audio and its content type", (status, data, ctype) == (200, PCM, "audio/pcm"), (status, len(data), ctype))
    check("...and the server got the key header and the body as sent",
          {k.lower(): v for k, v in seen[0][1].items()}.get("xi-api-key") == KEY and seen[0][2] == b'{"text": "hi"}')
    status, data, ctype = el.urllib_post(base + "/denied", el.request_headers(KEY), b"{}", 5.0)
    check("an error status is returned, with its body", status == 401 and el.error_code(data) == "invalid_api_key", (status, data))
    n = len(seen)
    status, data, ctype = el.urllib_post(base + "/redirect", el.request_headers(KEY), b"{}", 5.0)
    check("a redirect is NOT followed (the key header would go along)", status == 302 and len(seen) == n + 1, (status, len(seen) - n))
    t0 = time.monotonic()
    try:
        el.urllib_post(base + "/drip", el.request_headers(KEY), b"{}", 0.6)
        slow = None
    except OSError as e:
        slow = type(e).__name__
    check("a reply that trickles in is cut off at the overall timeout, not per read",
          slow is not None and time.monotonic() - t0 < 2.5, (slow, time.monotonic() - t0))
    try:
        el.urllib_post("http://127.0.0.1:1/x", el.request_headers(KEY), b"{}", 2.0)
        refused = None
    except OSError as e:
        refused = type(e).__name__
    check("a refused connection raises OSError", refused is not None, refused)
    t0 = time.monotonic()
    try:
        status, data, ctype = el.urllib_post(base + "/slowheaders", el.request_headers(KEY), b"{}", 15.0)
    except OSError as e:
        status, data = type(e).__name__, b""
    check("a sentence that takes 5 s before the status line arrives succeeds inside the 15 s limit",
          (status, data) == (200, PCM) and time.monotonic() - t0 >= 4.9, (status, time.monotonic() - t0))
    check("a reply that isn't audio comes back with its content type",
          el.urllib_post(base + "/html", el.request_headers(KEY), b"{}", 5.0)[2] == "text/html")
    t0 = time.monotonic()
    try:
        el.urllib_post(base + "/stall", el.request_headers(KEY), b"{}", 1.0)
        stalled = None
    except OSError as e:
        stalled = type(e).__name__
    check("a server that sends headers and then stalls is cut off at the overall limit, not the socket's",
          stalled == "TimeoutError" and time.monotonic() - t0 < 2.5, (stalled, time.monotonic() - t0))
    real_post = el._post
    el._post = lambda *a: time.sleep(3) or (200, b"", "")
    t0 = time.monotonic()
    try:
        el.urllib_post(base + "/ok", el.request_headers(KEY), b"{}", 0.5)
        hung = None
    except OSError as e:
        hung = type(e).__name__
    finally:
        el._post = real_post
    check("a call that hangs outright (the DNS case) is abandoned at the overall limit",
          hung == "TimeoutError" and time.monotonic() - t0 < 1.5, (hung, time.monotonic() - t0))
    try:
        el.urllib_post(base + "/ok", {"xi-api-key": "bad\nkey", "Content-Type": "application/json"}, b"{}", 3.0)
        header_error = None
    except ValueError as e:
        header_error = type(e).__name__
    check("a header with a newline raises ValueError out of the real layer (the engine now catches it)",
          header_error == "ValueError", header_error)
    # the whole engine over the real layer, with a key that got past load()
    real_url = el.request_url
    el.request_url = lambda voice: base + "/ok"
    try:
        records.clear()
        eng, http, made, clock = build(FakeHttp())
        eng._http = el.urllib_post
        eng._api_key = "sk_bad\nkey_REALLEAK"
        out = eng.synthesize("Real layer, bad key.")
        check("engine + real HTTP layer + a bad key: the fallback speaks and the key is not logged",
              out == FALLBACK_OUT and "REALLEAK" not in records.everything(), records.records)
        eng._api_key = KEY
        eng._until = None
        check("...and with a good key the real layer returns the audio", eng.synthesize("Real layer, good key.") == PCM)
    finally:
        el.request_url = real_url
    t0 = time.monotonic()
    try:
        el._post(base + "/drip", el.request_headers(KEY), b"{}", 0.6)
        ended = "returned"
    except OSError as e:
        ended = type(e).__name__
    check("the helper thread ends a trickling reply at its own deadline, checked between arrivals",
          ended == "TimeoutError" and time.monotonic() - t0 < 2.0, (ended, time.monotonic() - t0))
    real_max = el.MAX_RESPONSE_BYTES
    el.MAX_RESPONSE_BYTES = 150
    try:
        got_bytes = len(el._post(base + "/drip", el.request_headers(KEY), b"{}", 5.0)[1])
    except OSError as e:
        got_bytes = type(e).__name__
    finally:
        el.MAX_RESPONSE_BYTES = real_max
    check("reading stops once the reply passes MAX_RESPONSE_BYTES, instead of collecting all of it",
          isinstance(got_bytes, int) and 150 < got_bytes < 1000, got_bytes)
finally:
    server.shutdown()

# ======================================================================================
print()
print("=== Vietnamese: settings ===")
VI_KEY = "sk_VIKEY_other999"
VI_VOICE = "ViVoice_9"
VI_PCM = b"\x03\x04" * 2400
VI_TEXT = "Xin chào các bạn, hôm nay mình phát nhạc cho bạn nghe nhé."
OK_MODEL = "eleven_flash_v2_5"

(v, k, m), probs = el.parse_vi_settings(" ViVoice_9 ", " " + VI_KEY + " ", " eleven_v3 ")
check("VI settings: all three read, stripped", (v, k, m) == (VI_VOICE, VI_KEY, "eleven_v3") and not probs, (v, k, m, probs))
check("VI settings: blank = '' (the engine then uses the main key and model, or no Vietnamese voice at all)",
      el.parse_vi_settings(None, None, None) == (("", "", ""), []) and el.parse_vi_settings("", " ", "") == (("", "", ""), []))
(v, k, m), probs = el.parse_vi_settings("a/b?x=1", None, None)
check("VI voice id with URL characters is refused, the setting named, the value not echoed",
      v == "" and len(probs) == 1 and "ELEVENLABS_VI_VOICE_ID" in probs[0] and "a/b" not in probs[0], probs)
for label, bad in (("a newline inside", "sk_ab\ncd"), ("smart quotes", "sk_“q”"),
                   ("a space", "sk ab"), ("a tab", "sk\tab")):
    (v, k, m), probs = el.parse_vi_settings(VI_VOICE, bad, None)
    pstr = " ".join(probs)
    check(f"VI key with {label}: unusable, the Vietnamese voice is OFF (the main key is not sent to it), value never in the message",
          (v, k) == ("", "") and len(probs) == 1 and "ELEVENLABS_VI_API_KEY" in pstr
          and "sk_ab" not in pstr and "sk ab" not in pstr and "VIKEY" not in pstr, (v, k, probs))
(v, k, m), probs = el.parse_vi_settings(VI_VOICE, None, "bad model!")
check("VI model with junk: ignored (falls back to the main model), the setting named",
      m == "" and v == VI_VOICE and len(probs) == 1 and "ELEVENLABS_VI_MODEL" in probs[0], probs)
check("a newline inside the VI voice id or model is refused (fullmatch, like the main ones)",
      el.parse_vi_settings("ab" + chr(10) + "cd", None, None)[0][0] == ""
      and el.parse_vi_settings(VI_VOICE, None, "m" + chr(10) + "x")[0][2] == "")
check("the main voice-id parser still names ELEVENLABS_VOICE_ID",
      "ELEVENLABS_VOICE_ID" in (el.parse_voice_id("a/b")[1] or "") and "VI" not in (el.parse_voice_id("a/b")[1] or ""))
for model in ("eleven_flash_v2", "eleven_turbo_v2", "eleven_multilingual_v2", "eleven_monolingual_v1"):
    check(f"{model} is documented as WITHOUT Vietnamese", not el.supports_vietnamese(model), model)
for model in ("eleven_flash_v2_5", "eleven_turbo_v2_5", "eleven_v3", "eleven_v4", "eleven_some_future_model"):
    check(f"{model} can read Vietnamese (documented, or unknown and assumed)", el.supports_vietnamese(model), model)
check("format_elevenlabs shows a Vietnamese voice only when one is set, and never its id",
      el.format_elevenlabs("m", "piper") == "ElevenLabs m (fallback: piper)"
      and el.format_elevenlabs("m", "piper", vi_model="v") == "ElevenLabs m + Vietnamese voice (v) (fallback: piper)")


class RoutedHttp:
    """Answers by the voice id in the URL: {voice_id: script}. The last item of a script repeats."""

    def __init__(self, **scripts):
        self.scripts = {k: list(v) for k, v in scripts.items()}
        self.calls = []                     # (voice id, api key sent, parsed body)
        self.timeouts = []                  # (voice id, timeout asked for)
        self.on_call = None                 # optional hook(voice) run before answering (moves a fake clock)
        self._n = {}

    def __call__(self, url, headers, body, timeout):
        voice = url.split("/text-to-speech/")[1].split("?")[0]
        self._n[voice] = n = self._n.get(voice, 0) + 1
        self.calls.append((voice, headers["xi-api-key"], json.loads(body)))
        self.timeouts.append((voice, timeout))
        if self.on_call:
            self.on_call(voice)
        script = self.scripts[voice]
        item = script[min(n, len(script)) - 1]
        if isinstance(item, BaseException):
            raise item
        status, data = item
        return status, data, "audio/pcm" if status == 200 else "application/json"

    def to(self, voice):
        return [c for c in self.calls if c[0] == voice]


GOOD, BAD_KEY = (200, PCM), (401, b'{"detail": {"code": "invalid_api_key"}}')
GOOD_VI = (200, VI_PCM)
QUOTA, NO_VOICE = (402, b'{"detail": {"code": "insufficient_credits"}}'), (404, b'{"detail": {"status": "voice_not_found"}}')


def build_vi(main=(GOOD,), vi=(GOOD_VI,), vi_key=VI_KEY, vi_voice=VI_VOICE, vi_model="", model=OK_MODEL,
             key=KEY, voice=VOICE, cache=None, settings=None, vi_settings=None, fetch=None):
    """(engine, routed http, fallbacks made, clock) with a Vietnamese voice."""
    http = RoutedHttp(**{VOICE: main, VI_VOICE: vi})
    made, clock = [], Clock()

    def make():
        made.append(FakeFallback())
        return made[-1]

    eng = el.ElevenLabsEngine(key, voice, model=model, fallback="piper", make_fallback=make, cache=cache,
                              http=http, clock=clock, vi_voice_id=vi_voice, vi_api_key=vi_key, vi_model=vi_model,
                              voice_settings=settings, vi_voice_settings=vi_settings, settings_fetch=fetch)
    eng.load()
    return eng, http, made, clock


def vi_try(engine, text=VI_TEXT):
    """synthesize_lang('vi') that returns None instead of raising when no voice can read it."""
    try:
        return engine.synthesize_lang(text, "vi")
    except speech.SpeechUnavailable:
        return None


print()
print("=== Vietnamese: which voice speaks what ===")
eng, http, made, clock = build_vi()
check("a Vietnamese line goes to the Vietnamese voice: its id, its key, the main model, Vietnamese text",
      eng.speaks("vi") and eng.synthesize_lang(VI_TEXT, "vi") == VI_PCM
      and [(c[0], c[1], c[2]["text"], c[2]["model_id"]) for c in http.calls] == [(VI_VOICE, VI_KEY, VI_TEXT, OK_MODEL)], http.calls)
check("...the main voice's own settings are not sent to it (it keeps the settings it was designed with)",
      "voice_settings" not in http.calls[0][2])
check("...and the fallback engine was never made", made == [])
eng.synthesize("Hello there, friend.")
check("English still goes to the MAIN voice with the main key",
      http.calls[-1][:2] == (VOICE, KEY) and http.calls[-1][2]["text"] == "Hello there, friend.", http.calls[-1])
eng, http, made, clock = build_vi(vi_model="eleven_v3")
eng.synthesize_lang(VI_TEXT, "vi")
check("ELEVENLABS_VI_MODEL is the Vietnamese voice's model", http.calls[0][2]["model_id"] == "eleven_v3")
eng, http, made, clock = build_vi(vi_key="")
eng.synthesize_lang(VI_TEXT, "vi")
check("a blank VI key means the main key", http.calls[0][:2] == (VI_VOICE, KEY), http.calls)
# 2026-12-08: the user wanted English a little faster and Vietnamese calmer - each voice needs its
# own settings, and neither may leak into the other's requests.
eng, http, made, clock = build_vi(settings={"speed": 1.05}, vi_settings={"stability": 0.8, "speed": 1.0})
eng.synthesize_lang(VI_TEXT, "vi")
eng.synthesize("Hello there, friend.")
check("ELEVENLABS_VI_* settings go to the Vietnamese voice, the main ones to the main voice only",
      http.calls[0][0] == VI_VOICE and http.calls[0][2].get("voice_settings") == {"stability": 0.8, "speed": 1.0}
      and http.calls[1][0] == VOICE and http.calls[1][2].get("voice_settings") == {"speed": 1.05}, http.calls)
eng, http, made, clock = build_vi(settings={"speed": 1.05})
eng.synthesize_lang(VI_TEXT, "vi")
check("...blank VI settings: the main voice's speed is NOT sent to the Vietnamese voice",
      "voice_settings" not in http.calls[0][2], http.calls)

# Review 2026-12-08: ElevenLabs' docs don't say whether fields a request leaves out keep the
# voice's saved values or fall to API defaults. So the chosen settings go on top of the SAVED ones.
print()
print("=== chosen settings go on top of the voice's saved settings ===")
SAVED_MAIN = {"stability": 0.3, "similarity_boost": 0.9, "style": 0.2, "use_speaker_boost": True, "speed": 1.0}
SAVED_VI = {"stability": 0.4, "similarity_boost": 0.8, "style": 0.5, "use_speaker_boost": False, "speed": 1.0}
check("parse_stored_settings keeps the known numbers and the boost flag",
      el.parse_stored_settings(b'{"stability": 1, "similarity_boost": 0.75, "style": 0, "use_speaker_boost": true,'
                               b' "speed": 1, "clone_strength": null, "extra": "x"}')
      == {"stability": 1.0, "similarity_boost": 0.75, "style": 0.0, "use_speaker_boost": True, "speed": 1.0})
check("parse_stored_settings: junk, a list or a wrong type -> None or left out",
      el.parse_stored_settings(b"not json") is None and el.parse_stored_settings(b"[1]") is None
      and el.parse_stored_settings(b'{"stability": "high", "use_speaker_boost": 1}') == {})
check("merge_settings: nothing chosen sends nothing; chosen wins over saved; unreadable saved -> chosen only",
      el.merge_settings(SAVED_MAIN, {}) == {}
      and el.merge_settings(SAVED_MAIN, {"speed": 1.05}) == {**SAVED_MAIN, "speed": 1.05}
      and el.merge_settings(None, {"speed": 1.05}) == {"speed": 1.05})
asked = []


def fake_fetch(key, voice):
    asked.append((key, voice))
    return dict(SAVED_VI if voice == VI_VOICE else SAVED_MAIN)


eng, http, made, clock = build_vi(settings={"speed": 1.05}, vi_settings={"stability": 0.6, "speed": 0.92},
                                  fetch=fake_fetch)
eng.synthesize_lang(VI_TEXT, "vi")
eng.synthesize("Hello there, friend.")
check("each voice's saved settings are read once at load, with its own key",
      sorted(asked) == sorted([(KEY, VOICE), (VI_KEY, VI_VOICE)]), asked)
check("the Vietnamese request carries its saved settings with the VI choices on top",
      http.calls[0][2].get("voice_settings") == {**SAVED_VI, "stability": 0.6, "speed": 0.92}, http.calls[0])
check("the English request carries the main voice's saved settings with ELEVENLABS_SPEED on top",
      http.calls[1][2].get("voice_settings") == {**SAVED_MAIN, "speed": 1.05}, http.calls[1])
asked.clear()
eng, http, made, clock = build_vi(fetch=fake_fetch)
eng.synthesize_lang(VI_TEXT, "vi")
eng.synthesize("Hello there, friend.")
check("nothing chosen: nothing is fetched and no settings are sent (the voice uses its own)",
      asked == [] and all("voice_settings" not in c[2] for c in http.calls), (asked, http.calls))
records.clear()
eng, http, made, clock = build_vi(settings={"speed": 1.05}, fetch=lambda k, v: None)
eng.synthesize("Hello there, friend.")
check("saved settings unreadable: only the chosen ones are sent, and an INFO line says so (no key)",
      http.calls[-1][2].get("voice_settings") == {"speed": 1.05}
      and any(lvl == logging.INFO and "Couldn't read the saved voice settings" in m for lvl, m in records.records)
      and KEY not in records.everything() and not records.warnings(), records.records)
_host = el.API_HOST
el.API_HOST = "http://127.0.0.1:9"                 # nothing listens there: refused at once
try:
    try:
        _got, _err = el.fetch_voice_settings(KEY, VOICE, timeout=2), ""
    except Exception as e:      # the check below reports it as a FAIL, not a crash
        _got, _err = "raised", type(e).__name__
    check("fetch_voice_settings never raises: an unreachable host gives None", _got is None, _err)
finally:
    el.API_HOST = _host

# Review 2026-12-08 (fix round): the real GET had no happy-path test. A local server stands in for
# api.elevenlabs.io (el.API_HOST is read at call time, so it can be pointed there).
_get_seen = []
_NAN_BODY = (b'{"stability": NaN, "similarity_boost": Infinity, "speed": -Infinity,'
             b' "style": 0.5, "use_speaker_boost": true}')


class _SettingsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        _get_seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
        if self.path == "/v1/voices/Moved/settings":
            self.send_response(302)
            self.send_header("Location", "/v1/voices/GoodVoice/settings")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/v1/voices/GoodVoice/settings":
            status, body = 200, json.dumps(SAVED_MAIN).encode()
        elif self.path == "/v1/voices/NanVoice/settings":
            status, body = 200, _NAN_BODY
        elif self.path == "/v1/voices/Accepted/settings":
            status, body = 202, json.dumps(SAVED_MAIN).encode()
        else:
            status, body = 401, b'{"detail": {"code": "invalid_api_key"}}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


_srv = ThreadingHTTPServer(("127.0.0.1", 0), _SettingsHandler)
threading.Thread(target=_srv.serve_forever, daemon=True).start()
el.API_HOST = f"http://127.0.0.1:{_srv.server_address[1]}"
try:
    _got = el._get_settings(KEY, "GoodVoice", 5.0)
    check("_get_settings asks GET /v1/voices/<id>/settings with the key in the xi-api-key header",
          _get_seen and _get_seen[0][0] == "/v1/voices/GoodVoice/settings"
          and _get_seen[0][1].get("xi-api-key") == KEY, _get_seen)
    check("...and a 200 JSON body is parsed into the known keys", _got == SAVED_MAIN, _got)
    check("fetch_voice_settings end to end: the same answer through the helper thread",
          el.fetch_voice_settings(KEY, "GoodVoice", timeout=5.0) == SAVED_MAIN)
    try:
        _denied = (el._get_settings(KEY, "Denied", 5.0), el.fetch_voice_settings(KEY, "Denied", 5.0))
    except Exception as e:      # reported below as a FAIL, not a crash
        _denied = ("raised", type(e).__name__)
    check("a 401 (a key that can't read voices) gives None, from both the GET and fetch_voice_settings",
          _denied == (None, None), _denied)
    check("a 2xx that isn't a 200 is not trusted either (None, even with a readable body)",
          el._get_settings(KEY, "Accepted", 5.0) is None)
    check("NaN and Infinity in the body are dropped, not sent back; the boost flag and finite numbers stay",
          el.fetch_voice_settings(KEY, "NanVoice", 5.0) == {"style": 0.5, "use_speaker_boost": True})
    _n = len(_get_seen)
    _got = el._get_settings(KEY, "Moved", 5.0)
    check("the settings GET does not follow a redirect either (the key header would go along)",
          _got is None and len(_get_seen) == _n + 1, (_got, [path for path, _ in _get_seen[_n:]]))
finally:
    el.API_HOST = _host
    _srv.shutdown()
check("parse_stored_settings drops NaN, Infinity and -Infinity (json.loads accepts them)",
      el.parse_stored_settings(_NAN_BODY) == {"style": 0.5, "use_speaker_boost": True})

# the wording of the INFO line, and the ignored-VI-settings suffix
records.clear()
eng, http, made, clock = build_vi(vi_settings={"speed": 0.92}, fetch=lambda k, v: None)
_infos = [m for lvl, m in records.records if lvl == logging.INFO and "Couldn't read the saved voice settings" in m]
check("the VI voice's unreadable saved settings: one INFO line, no 'voice voice', naming the Vietnamese voice and the key hint",
      len(_infos) == 1 and "voice voice" not in _infos[0] and "ElevenLabs Vietnamese voice" in _infos[0]
      and "a key that can't read voices also does this" in _infos[0] and KEY not in _infos[0], _infos)
records.clear()
eng, http, made, clock = build_vi(settings={"speed": 1.05}, fetch=lambda k, v: None)
_infos = [m for lvl, m in records.records if "Couldn't read the saved voice settings" in m]
check("...and the main voice's line reads right too (no 'voice voice')",
      len(_infos) == 1 and "voice voice" not in _infos[0] and "for ElevenLabs (" in _infos[0], _infos)
eng, http, made, clock = build_vi(model="eleven_multilingual_v2", vi_settings={"stability": 0.5})
check("an English-only VI model with VI settings chosen: vi_ignored says those settings do nothing either",
      eng.vi_ignored.endswith(" (so ELEVENLABS_VI_STABILITY/_SIMILARITY/_SPEED do nothing either)"), eng.vi_ignored)
eng, http, made, clock = build_vi(model="eleven_multilingual_v2")
check("...but without VI settings the suffix is not added", "do nothing either" not in eng.vi_ignored and eng.vi_ignored, eng.vi_ignored)
# Review: urllib's timeout doesn't cover the DNS lookup - a stuck one must not keep the voice loading.
import threading as _th
_release = _th.Event()
_t0 = time.monotonic()
_got = el.fetch_voice_settings(KEY, VOICE, timeout=0.3, get=lambda k, v, t: _release.wait(30) and None)
_took = time.monotonic() - _t0
_release.set()
check("fetch_voice_settings stops waiting at its timeout even if the request hangs (a stuck DNS lookup)",
      _got is None and _took < 2.0, "%.1f s" % _took)
# run_with_deadline, the one helper under urllib_post and fetch_voice_settings, directly.
_names = []
check("run_with_deadline: a result comes back as ('ok', value), run on a daemon thread of the given name",
      el.run_with_deadline(lambda: (_names.append((_th.current_thread().name, _th.current_thread().daemon)), 42)[1],
                           2.0, "dl-test") == ("ok", 42) and _names == [("dl-test", True)], _names)
def _raises_key():
    raise KeyError("k")


_kind, _exc = el.run_with_deadline(_raises_key, 2.0, "dl-test")
check("run_with_deadline: an exception is carried over as ('err', the exception), not swallowed",
      _kind == "err" and isinstance(_exc, KeyError), (_kind, _exc))
_release = _th.Event()
_t0 = time.monotonic()
_out = el.run_with_deadline(lambda: _release.wait(30), 0.3, "dl-test")
_took = time.monotonic() - _t0
_release.set()
check("run_with_deadline: a call that hangs gives ('timeout', None) at the deadline, not when it ends",
      _out == ("timeout", None) and _took < 2.0, (_out, "%.1f s" % _took))


def _boom(k, v, t):
    raise RuntimeError("anything")


_escaped = []
records.clear()
el.fetch_voice_settings(KEY, VOICE, get=_boom)
check("...and that failure is logged at DEBUG only (type named, no key), not silently dropped and not a second INFO",
      any(lvl == logging.DEBUG and "RuntimeError" in m for lvl, m in records.records)
      and not any(lvl >= logging.INFO for lvl, m in records.records) and KEY not in records.everything(), records.records)
_old_hook = _th.excepthook
_th.excepthook = lambda a: _escaped.append(a.exc_type.__name__)     # an exception leaving the helper thread
try:
    _got = el.fetch_voice_settings(KEY, VOICE, get=_boom)
finally:
    _th.excepthook = _old_hook
check("...and a getter that raises anything still gives None, caught inside the helper (no thread traceback)",
      _got is None and _escaped == [], _escaped)
try:
    _got = el.parse_stored_settings(b"[" * 8192)
except RecursionError:
    _got = "raised RecursionError"
check("parse_stored_settings: deeply nested junk gives None, not a RecursionError", _got is None, _got)
check("format_elevenlabs shows the chosen settings for each voice (numbers only)",
      el.format_elevenlabs("m", "piper", vi_model="v", settings={"speed": 1.05},
                           vi_settings={"stability": 0.6, "similarity_boost": 0.8, "speed": 0.92})
      == "ElevenLabs m (speed 1.05) + Vietnamese voice (v, stability 0.6, similarity 0.8, speed 0.92) (fallback: piper)")

eng, http, made, clock = build_vi(vi_voice="")
check("no Vietnamese voice set: the MAIN voice reads Vietnamese (the temporary fallback)",
      eng.speaks("vi") and eng.synthesize_lang(VI_TEXT, "vi") == PCM and http.calls[0][0] == VOICE
      and http.calls[0][2]["text"] == VI_TEXT and made == [], http.calls)

eng, http, made, clock = build_vi(vi=((500, b""),))
out = eng.synthesize_lang(VI_TEXT, "vi")
check("the Vietnamese voice failing on the FIRST sentence of a reply (nothing heard yet): the main voice reads it, no fallback engine",
      out == PCM and [c[0] for c in http.calls] == [VI_VOICE, VOICE] and made == [], http.calls)
check("...and the Vietnamese voice is then left alone for 30 s: the NEXT reply goes straight to the main voice",
      eng.synthesize_lang(VI_TEXT, "vi") == PCM and len(http.to(VI_VOICE)) == 1 and len(http.to(VOICE)) == 2)
clock.t += 31
eng.synthesize_lang(VI_TEXT, "vi")
check("...and it is tried again after the cool-down", len(http.to(VI_VOICE)) == 2)

eng, http, made, clock = build_vi(vi_voice="", model="eleven_multilingual_v2")
try:
    eng.synthesize_lang(VI_TEXT, "vi")
    refused = False
except speech.SpeechUnavailable:
    refused = True
check("main model without Vietnamese and no Vietnamese voice: speaks('vi') is False, the line is refused, "
      "nothing is requested and Piper is never asked", not eng.speaks("vi") and refused and http.calls == [] and made == [])
check("...but English is unaffected", eng.speaks("en") and eng.synthesize("Hello there.") == PCM)

eng, http, made, clock = build_vi(main=(BAD_KEY,), vi=(BAD_KEY,), vi_key=VI_KEY)
eng.synthesize("English line one.")
try:
    eng.synthesize_lang(VI_TEXT, "vi")
except speech.SpeechUnavailable:
    pass
check("both voices refused: Vietnamese can't be spoken (speaks is False) - it is NEVER handed to Piper",
      not eng.speaks("vi") and all(VI_TEXT not in s and "bạn" not in s for fb in made for s in fb.spoken)
      and sum(len(fb.spoken) for fb in made) == 1, [fb.spoken for fb in made])
try:
    eng.synthesize_lang(VI_TEXT, "vi")
    refused2 = False
except speech.SpeechUnavailable:
    refused2 = True
check("...a further Vietnamese line is refused without any request", refused2 and len(http.calls) == 2, len(http.calls))
check("...while English still reaches the fallback", eng.synthesize("English line two.") == FALLBACK_OUT)

eng, http, made, clock = build_vi(key="")
check("no main key at all, but a Vietnamese voice with its own key: Vietnamese works, English falls back",
      eng.speaks("vi") and eng.synthesize_lang(VI_TEXT, "vi") == VI_PCM and eng.synthesize("Hello there.") == FALLBACK_OUT
      and [c[0] for c in http.calls] == [VI_VOICE])

eng, http, made, clock = build_vi()
utt0 = speech.Utterance("vi")
check("one utterance, one voice: sentences of one reply all go to the same Vietnamese voice while it works",
      all(eng.synthesize_lang(s, "vi", False, utt0) == VI_PCM for s in ("Xin chào các bạn.", "Mình ở đây nhé.", "Cảm ơn bạn."))
      and len(http.to(VOICE)) == 0 and utt0.voice is eng._vi)
check("a language the engine doesn't know is refused, not sent anywhere",
      not eng.speaks("de") and len(http.calls) == 3)
try:
    eng.synthesize_lang("Guten Tag.", "de")
    other = False
except speech.SpeechUnavailable:
    other = True
check("...synthesize_lang('de') raises", other and len(http.calls) == 3)
eng.close()
check("after close() the engine speaks nothing", not eng.speaks("vi"))

print()
print("=== Vietnamese: an English-only model is warned about, and not used ===")
for model in ("eleven_flash_v2", "eleven_turbo_v2", "eleven_multilingual_v2"):
    records.clear()
    eng, http, made, clock = build_vi(vi_model=model)
    text = records.everything()
    check(f"ELEVENLABS_VI_MODEL={model}: one warning at load naming the setting, no key in it",
          len(records.warnings()) == 1 and "ELEVENLABS_VI_MODEL" in records.warnings()[0]
          and VI_KEY not in text and KEY not in text, records.warnings())
    out = eng.synthesize_lang(VI_TEXT, "vi")
    check("...that voice is not used: the main voice reads Vietnamese", out == PCM and http.to(VI_VOICE) == [])
records.clear()
eng, http, made, clock = build_vi(model="eleven_multilingual_v2")
check("a blank VI model with an English-only main model: warned, naming ELEVENLABS_MODEL, and the voice is not used",
      len(records.warnings()) == 1 and "ELEVENLABS_MODEL" in records.warnings()[0] and not eng.speaks("vi"), records.warnings())
records.clear()
eng, http, made, clock = build_vi(vi_voice="", model="eleven_flash_v2")
check("only the main voice, on an English-only model: Vietnamese is noted once at INFO, not a warning",
      records.warnings() == [] and any("can't read Vietnamese" in m for _, m in records.records), records.records)
records.clear()
eng, http, made, clock = build_vi()
check("a good setup logs no warning and never the key, voice id or model of the Vietnamese voice's account",
      records.warnings() == [] and VI_KEY not in records.everything())
check("the engine's repr still shows no key", VI_KEY not in repr(eng) and VI_KEY not in repr(eng._vi) and KEY not in repr(eng._vi))
records.clear()
eng, http, made, clock = build_vi(vi_key="sk_bad\nkey_REALLEAK")
check("a Vietnamese key that got past the parser is unusable at load: warned by name, value never logged, main voice reads",
      eng._vi is not None and eng._vi.missing and not any("REALLEAK" in m for _, m in records.records)
      and any("ELEVENLABS_VI_API_KEY" in w for w in records.warnings())
      and eng.synthesize_lang(VI_TEXT, "vi") == PCM and http.to(VI_VOICE) == [], (eng._vi.missing, records.warnings()))

print()
print("=== Vietnamese: separate cool-downs ===")
eng, http, made, clock = build_vi(vi=(BAD_KEY,), vi_key=VI_KEY)
eng.synthesize_lang(VI_TEXT, "vi")
check("a refused Vietnamese key switches only the Vietnamese voice off (until restart)...",
      eng._vi._until == el.FOREVER and eng._until is None)
check("...the main voice still speaks English with the main key",
      eng.synthesize("Hello there, friend.") == PCM and http.calls[-1][:2] == (VOICE, KEY), http.calls[-1])
check("...and keeps reading Vietnamese itself", eng.synthesize_lang(VI_TEXT, "vi") == PCM and http.calls[-1][0] == VOICE)
clock.t += 10 ** 7
check("...a refused key does not come back by itself", eng.synthesize_lang(VI_TEXT, "vi") == PCM and len(http.to(VI_VOICE)) == 1)

eng, http, made, clock = build_vi(main=(QUOTA,), vi_key=VI_KEY)
check("different accounts: the main voice out of credits does not stop the Vietnamese voice",
      eng.synthesize("English with no credits.") == FALLBACK_OUT and eng._until is not None
      and eng.speaks("vi") and eng.synthesize_lang(VI_TEXT, "vi") == VI_PCM and eng._vi._until is None)
check("...and a main voice in a cool-down is not asked for English again", eng.synthesize("More English.") == FALLBACK_OUT and len(http.to(VOICE)) == 1)

eng, http, made, clock = build_vi(vi=(QUOTA,), vi_key=VI_KEY)
out = eng.synthesize_lang(VI_TEXT, "vi")
check("different accounts: the Vietnamese voice out of credits - the main voice reads it, and English is unaffected",
      out == PCM and eng._vi._until is not None and eng._until is None and eng.synthesize("English still fine.") == PCM)

eng, http, made, clock = build_vi(vi=(QUOTA,), vi_key="")
vi_try(eng)
check("SAME key, Vietnamese voice out of credits: credits belong to the account, so the main voice pauses too",
      eng._vi._until is not None and eng._until == eng._vi._until and eng._cool_kind == "quota")
before = len(http.calls)
check("...English goes to the fallback without a wasted request, and Vietnamese is refused (not sent to Piper)",
      eng.synthesize("Plain English line.") == FALLBACK_OUT and len(http.calls) == before and not eng.speaks("vi")
      and all("bạn" not in s for fb in made for s in fb.spoken))
clock.t += el.QUOTA_COOLDOWN + 1
check("...both come back after the hour", eng.speaks("vi"))

eng, http, made, clock = build_vi(main=(QUOTA,), vi_key="")
eng.synthesize("English with no credits.")
check("SAME key, the main voice out of credits: the Vietnamese voice pauses too",
      eng._vi._until is not None and not eng.speaks("vi"))

eng, http, made, clock = build_vi(vi=(NO_VOICE,), vi_key="")
vi_try(eng)
check("SAME key, but the Vietnamese voice id is unknown (404): that is its own business, the main voice is unaffected",
      eng._vi._until == el.FOREVER and eng._until is None and eng.synthesize("English still fine.") == PCM)
eng, http, made, clock = build_vi(vi=((429, b""),), vi_key="")
vi_try(eng)
check("SAME key and 'too many requests': the rate limit is the account's, so both pause for a minute",
      eng._until is not None and round(eng._until - clock.t) == round(el.RATE_COOLDOWN) and eng._vi._until == eng._until)
eng, http, made, clock = build_vi(vi=(BAD_KEY,), vi_key="")
vi_try(eng)
check("SAME key refused (401): the key is wrong everywhere, so the main voice stops asking too",
      eng._until == el.FOREVER and eng._vi._until == el.FOREVER)
eng, http, made, clock = build_vi(vi=((500, b""),), vi_key="")
vi_try(eng)
check("SAME key, a server error (5xx): not shared - it was one request", eng._until is None and eng._vi._until is not None)

print()
print("=== Vietnamese: no key in any log, per voice ===")
records.clear()
for item in [(500, b""), BAD_KEY, QUOTA, NO_VOICE, (429, b""), TimeoutError("t " + VI_KEY), ConnectionError("c " + VI_KEY),
             ValueError("bad header " + VI_KEY), OSError("reset " + VI_KEY)]:
    eng, http, made, clock = build_vi(vi=(item,))
    eng.synthesize_lang(VI_TEXT, "vi")
    eng.synthesize_lang(VI_TEXT, "vi")
text = records.everything()
check("whatever fails, the Vietnamese key and voice id are in no log line", VI_KEY not in text and VI_VOICE not in text, text[:200])
check("...the failing voice is named in the log, so the user knows which one", "Vietnamese voice refused a line" in text)
check("...and the advice names the Vietnamese settings", "ELEVENLABS_VI_VOICE_ID" in text and "main voice" in text)

print()
print("=== Vietnamese: the replay cache cannot mix voices or languages ===")
tmpc = tempfile.mkdtemp(prefix="amy_elvi_")
try:
    cache = el.AudioCache(os.path.join(tmpc, "c"))
    eng, http, made, clock = build_vi(cache=cache)
    eng.synthesize_repeating("Chào bạn.")                # English path, main voice, a repeating line
    eng.synthesize_lang("Chào bạn.", "vi", repeating=True)
    check("the same text through the main voice and the Vietnamese voice are two entries and two requests",
          len(os.listdir(os.path.join(tmpc, "c"))) == 2 and [c[0] for c in http.calls] == [VOICE, VI_VOICE], http.calls)
    eng.synthesize_lang("Chào bạn.", "vi", repeating=True)
    check("...each is then replayed from its own entry", len(http.calls) == 2 and eng._vi.cache_hits == 1 and eng.cache_hits == 0)
    eng.synthesize_lang("Một câu chat chỉ nói một lần.", "vi")
    check("a Vietnamese chat reply (not a repeating line) is never written to disk", len(os.listdir(os.path.join(tmpc, "c"))) == 2)
    check("the key differs by voice and by model even for identical text",
          el.cache_key(VOICE, OK_MODEL, {}, "Chào bạn.") != el.cache_key(VI_VOICE, OK_MODEL, {}, "Chào bạn.")
          and el.cache_key(VI_VOICE, OK_MODEL, {}, "Chào bạn.") != el.cache_key(VI_VOICE, "eleven_v3", {}, "Chào bạn."))
    check("the cache files hold no key", all(VI_KEY.encode() not in open(os.path.join(tmpc, "c", f), "rb").read()
                                              for f in os.listdir(os.path.join(tmpc, "c"))))
finally:
    shutil.rmtree(tmpc, ignore_errors=True)

print()
print("=== Vietnamese: usage counted per voice, and the /voice lines ===")
eng, http, made, clock = build_vi()
eng.synthesize("Twenty characters!!")
eng.synthesize_lang("Chào bạn.", "vi")
check("usage is per voice: the main voice counts its English, the own voice its Vietnamese",
      eng.chars_sent == len("Twenty characters!!") and eng._vi.chars_sent == len("Chào bạn.") and eng._vi.successes == 1)
line = eng.vi_status()
check("vi_status: own voice, its characters and credit estimate, working",
      line == "own voice, 9 characters sent, about 4 credits; working", line)
check("...never a key or voice id", VI_KEY not in line and VI_VOICE not in line and KEY not in line)
eng2, http2, made2, clock2 = build_vi(vi_voice="")
check("vi_status without an own voice: the main voice reads it", eng2.vi_status() == "no own voice set; the main voice reads it", eng2.vi_status())
eng3, http3, made3, clock3 = build_vi(vi_voice="", model="eleven_multilingual_v2")
check("vi_status when nothing can read it: a short English line, naming the model",
      "short English line" in eng3.vi_status() and "eleven_multilingual_v2" in eng3.vi_status(), eng3.vi_status())
eng4, http4, made4, clock4 = build_vi(vi=(QUOTA,))
eng4.synthesize_lang(VI_TEXT, "vi")
check("vi_status while the own voice cools down: how long, why, and who covers",
      "credits used up" in eng4.vi_status() and "min" in eng4.vi_status() and "main voice reads it meanwhile" in eng4.vi_status(), eng4.vi_status())
eng5, http5, made5, clock5 = build_vi(vi_model="eleven_flash_v2")
check("vi_status when the own voice is ignored: says why",
      "own voice not used" in eng5.vi_status() and "ELEVENLABS_VI_MODEL" in eng5.vi_status(), eng5.vi_status())
eng6, http6, made6, clock6 = build_vi(vi_key="sk_bad\nkey")
check("vi_status when the own voice is unusable: names the setting",
      "own voice not usable" in eng6.vi_status() and "ELEVENLABS_VI_API_KEY" in eng6.vi_status(), eng6.vi_status())

amy.speaker = speech.Speaker(eng4)
amy.speaker.state = "ready"
report = amy.voice_status(1)
check("/voice shows the main voice line AND a Vietnamese line, with no secrets",
      "\nElevenLabs: " in report and "\nVietnamese: own voice" in report and "credits used up" in report
      and KEY not in report and VI_KEY not in report and VI_VOICE not in report, report)
amy.speaker = speech.Speaker(eng2)
amy.speaker.state = "ready"
check("/voice with no own voice says the main voice reads Vietnamese", "Vietnamese: no own voice set; the main voice reads it" in amy.voice_status(1))
amy.speaker = speech.Speaker(FakeFallback())
amy.speaker.state = "ready"
check("...and the Vietnamese line exists only for the ElevenLabs engine", "Vietnamese:" not in amy.voice_status(1))

print()
print("=== Vietnamese: ONE voice per reply (review fixes) ===")


def reply_sentences(engine, n, utt=None, first_ok=False):
    """Speak n sentences of one reply through one Utterance; returns the list of results (bytes or 'skip')."""
    utt = utt or speech.Utterance("vi")
    out = []
    for i in range(n):
        try:
            out.append(engine.synthesize_lang(f"Câu số {i} của mình đây.", "vi", False, utt))
        except speech.SpeechUnavailable:
            out.append("skip")
    return out, utt


eng, http, made, clock = build_vi(vi=(GOOD_VI, (500, b"")))
res, utt = reply_sentences(eng, 4)
check("a Vietnamese-voice 500 on sentence 2: that sentence and the cool-down skip, the MAIN voice never takes over mid-reply",
      res == [VI_PCM, "skip", "skip", "skip"] and [c[0] for c in http.calls] == [VI_VOICE, VI_VOICE] and made == [], (res, http.calls))
eng, http, made, clock = build_vi(vi=(GOOD_VI, (400, b'{"detail": {"code": "invalid_parameters"}}'), GOOD_VI))
res, utt = reply_sentences(eng, 4)
check("a one-off 400 on sentence 2: skipped, the next sentence still goes to the Vietnamese voice, never the main one",
      res == [VI_PCM, "skip", VI_PCM, VI_PCM] and set(c[0] for c in http.calls) == {VI_VOICE}, (res, [c[0] for c in http.calls]))
eng, http, made, clock = build_vi(vi=((500, b""),))
res, utt = reply_sentences(eng, 3)
check("the FIRST sentence failing over to the main voice is allowed (nothing was heard yet) and then pins the main voice",
      res == [PCM, PCM, PCM] and utt.voice is eng and [c[0] for c in http.calls] == [VI_VOICE, VOICE, VOICE, VOICE], [c[0] for c in http.calls])
clock.t += 100
res2, _ = reply_sentences(eng, 2, utt)
check("...even after the Vietnamese voice recovers, the rest of THAT reply stays on the main voice",
      res2 == [PCM, PCM] and len(http.to(VI_VOICE)) == 1)
eng, http, made, clock = build_vi(vi=((500, b""),))
reply_sentences(eng, 1)
res3, _ = reply_sentences(eng, 1)
check("a NEW reply chooses afresh (the Vietnamese voice is in its cool-down: straight to the main voice)", res3 == [PCM] and len(http.to(VI_VOICE)) == 1)

# first sentence: both voices time out -> one budget, not 2 x 15 s
eng, http, made, clock = build_vi(vi=(TimeoutError("slow"),), main=(TimeoutError("slow"),))
http.on_call = lambda voice: setattr(clock, "t", clock.t + el.REQUEST_TIMEOUT)      # each attempt burns its full time
res, utt = reply_sentences(eng, 1)
check("the Vietnamese voice timing out uses the whole 15 s budget: the main voice is not tried, the caller says the English line",
      res == ["skip"] and [c[0] for c in http.calls] == [VI_VOICE], [c[0] for c in http.calls])
eng, http, made, clock = build_vi(vi=(TimeoutError("slow"),), main=(GOOD,))
http.on_call = lambda voice: setattr(clock, "t", clock.t + 10) if voice == VI_VOICE else None
res, utt = reply_sentences(eng, 1)
asked = dict(http.timeouts)
check("after 10 s lost on the Vietnamese voice the main voice gets only the ~5 s left, not a fresh 15 s",
      res == [PCM] and asked[VI_VOICE] == el.REQUEST_TIMEOUT and abs(asked[VOICE] - 5.0) < 0.01, http.timeouts)

# warnings once per utterance
records.clear()


async def failing_reply():
    e, h, m, c = build_vi(main=((500, b""),), vi=((500, b""),))
    e.synthesize("Prime the main voice into a cool-down.")
    sp = speech.Speaker(e)
    await sp.start()
    u = speech.Utterance("vi")
    for _ in range(3):
        await sp.frames_for("Xin chào các bạn.", False, "vi", u)
    sp.close()


asyncio.run(failing_reply())


async def pinned_through_speaker():
    e, h, m, c = build_vi(vi=((500, b""),))
    sp = speech.Speaker(e)
    await sp.start()
    u = speech.Utterance("vi")
    first = await sp.frames_for("Xin chào các bạn.", False, "vi", u)
    sp.close()
    return first, u, e


frames_p, utt_p, eng_p = asyncio.run(pinned_through_speaker())
check("Speaker.frames_for passes the utterance to the engine, which pins the voice that answered",
      len(frames_p) == 5 and utt_p.voice is eng_p, utt_p.voice)
check("'Couldn't synthesise a sentence' is a WARNING once per utterance, then DEBUG",
      sum(1 for lvl, m in records.records if "Couldn't synthesise" in m and lvl >= logging.WARNING) == 1
      and sum(1 for lvl, m in records.records if "Couldn't synthesise" in m) == 3, records.records[-4:])

# a bare 402 is not 'out of credits'
eng, http, made, clock = build_vi(vi=((402, b""),), vi_key="")
vi_try(eng)
check("SAME key, a BARE 402 (a plan refusing that voice, no credits code): only that voice pauses; English is unaffected",
      eng._vi._until is not None and eng._until is None and eng.synthesize("English still fine.") == PCM)
eng, http, made, clock = build_vi(main=((402, b""),), vi_key="")
eng.synthesize("A bare 402 on the main voice.")
check("...and the same the other way round: the Vietnamese voice keeps working",
      eng._until is not None and eng._vi._until is None and eng.synthesize_lang(VI_TEXT, "vi") == VI_PCM)

# the log advice never says Vietnamese goes to Piper
records.clear()
eng, http, made, clock = build_vi(vi_voice="", main=((500, b""),))
vi_try(eng)
adv = " ".join(m for lvl, m in records.records if lvl >= logging.WARNING)
check("the main voice failing while reading Vietnamese: the log says Vietnamese gets a short English line, not 'using piper'",
      "a short English line for Vietnamese" in adv, adv)
records.clear()
eng, http, made, clock = build_vi(vi_voice="", main=((500, b""),))
eng.synthesize("English line.")
check("...while an English failure still just says the fallback speaks",
      "short English line" not in " ".join(m for _, m in records.records) and "using piper" in " ".join(m for _, m in records.records))

records.clear()
eng, http, made, clock = build_vi(vi=(GOOD_VI, TimeoutError("slow")), main=(GOOD,))
reply_sentences(eng, 2)
adv = " ".join(m for lvl, m in records.records if lvl >= logging.WARNING and "Vietnamese voice" in m)
check("the Vietnamese voice failing mid-reply: the log says the rest of that reply is dropped and later replies use the main voice",
      "rest of a reply already under way is dropped" in adv and "later replies use the main voice" in adv, adv)

print()
print("=== Vietnamese: the voice is a slot another provider can fill ===")


class OtherProviderSlot(speech.VoiceSlot):
    rate = 16000

    def __init__(self, ok=True):
        self.ok, self.asked, self.closed = ok, [], 0

    def available(self):
        return self.ok

    def try_speak(self, text, repeating=False, timeout=None):
        self.asked.append(text)
        return b"\x07\x00" * 1600 if self.ok else None

    def status(self):
        return "other provider, 3 requests; working"

    def close(self):
        self.closed += 1


slot = OtherProviderSlot()
http_s = RoutedHttp(**{VOICE: [GOOD]})
made_s = []
eng = el.ElevenLabsEngine(KEY, VOICE, make_fallback=lambda: made_s.append(FakeFallback()) or made_s[-1],
                          http=http_s, clock=Clock(), vi_slot=slot)
eng.load()
out = eng.synthesize_lang(VI_TEXT, "vi")
check("a foreign VoiceSlot reads Vietnamese: asked once, its audio resampled to 24 kHz, no ElevenLabs request",
      slot.asked == [VI_TEXT] and out == speech.resample_mono(b"\x07\x00" * 1600, 16000, 24000)
      and http_s.calls == [] and eng.speaks("vi"))
check("...its own status line is shown, with the usual 'covers' wording only when it can't work",
      eng.vi_status() == "other provider, 3 requests; working")
slot.ok = False
check("a slot that can't work is skipped: the main voice reads it (model supports Vietnamese)",
      not slot.available() and eng.synthesize_lang(VI_TEXT, "vi") == PCM and len(slot.asked) == 1
      and eng.vi_status() == "other provider, 3 requests; working (the main voice reads it meanwhile)", eng.vi_status())
eng.close()
check("close() closes the slot", slot.closed == 1)


class LongDefaultSlot(OtherProviderSlot):
    """Its own default is 60 s: if the engine passes no budget it would take that."""
    def try_speak(self, text, repeating=False, timeout=None):
        self.asked.append(timeout if timeout is not None else 60.0)
        return b"\x07\x00" * 1600


slot2 = LongDefaultSlot()
eng = el.ElevenLabsEngine(KEY, VOICE, make_fallback=lambda: FakeFallback(), http=RoutedHttp(**{VOICE: [GOOD]}),
                          clock=Clock(), vi_slot=slot2)
eng.load()
eng.synthesize_lang(VI_TEXT, "vi")
check("the FIRST voice gets the shared budget too (the engine's timeout), not None / its own longer default",
      len(slot2.asked) == 1 and abs(slot2.asked[0] - el.REQUEST_TIMEOUT) < 0.01, slot2.asked)
eng.close()

print()
print("=== Vietnamese: through the bot and Speaker ===")
import voicelines
voicelines_lines = voicelines.LINES["foreign"]
spoken_calls = []
real_speak, real_can = amy.speak, amy.can_speak
amy.can_speak = lambda guild: True
amy.speak = lambda guild, text, repeating=False, lang="en": spoken_calls.append((text, lang))


def reply_to(engine, text):
    amy.speaker = speech.Speaker(engine)
    amy.speaker.state = "ready"
    spoken_calls.clear()
    asyncio.run(amy.speak_reply(G(), text))
    return list(spoken_calls)


try:
    VI_REPLY = "Hôm nay trời đẹp quá! Bạn có khỏe không?"
    eng, http, made, clock = build_vi()
    check("speak_reply: Vietnamese with a Vietnamese voice -> spoken as Vietnamese (calmed), lang vi",
          reply_to(eng, VI_REPLY) == [("Hôm nay trời đẹp quá. Bạn có khỏe không?", "vi")], spoken_calls)
    eng, http, made, clock = build_vi(vi_voice="")
    check("...with only the main voice (Flash v2.5) -> still Vietnamese", reply_to(eng, VI_REPLY)[0][1] == "vi")
    eng, http, made, clock = build_vi(vi_voice="", model="eleven_flash_v2")
    got = reply_to(eng, VI_REPLY)
    check("...with an English-only model -> the short English line (D6), spoken as English",
          len(got) == 1 and got[0][1] == "en" and got[0][0] in voicelines_lines, got)
    eng, http, made, clock = build_vi(main=(BAD_KEY,), vi=(BAD_KEY,))
    eng.synthesize("English first.")
    try:
        eng.synthesize_lang(VI_TEXT, "vi")
    except speech.SpeechUnavailable:
        pass
    check("(setup: both ElevenLabs voices are now cooling down)", not eng.speaks("vi"))
    got = reply_to(eng, VI_REPLY)
    check("...with ElevenLabs down (cool-down) -> the short English line, never the Vietnamese text",
          len(got) == 1 and got[0][1] == "en" and got[0][0] in voicelines_lines, got)
    got = reply_to(build_vi()[0], "Sure! It ships on Monday.")
    check("...an English reply is spoken with the default language", got and got[0][0] == "Sure. It ships on Monday."
          and got[0][1] == "en", got)
    got = reply_to(build_vi()[0], "今日はいい天気ですね")
    check("...another language still gets the short English line", len(got) == 1 and got[0][1] == "en" and got[0][0] in voicelines_lines, got)
    got = reply_to(build_vi()[0], "I had Phở at a café today, it was great.")
    check("...and an English sentence with a Vietnamese word stays English", got[0][1] == "en" and got[0][0].startswith("I had"), got)
finally:
    amy.speak, amy.can_speak = real_speak, real_can


async def vi_frames():
    e1, h1, m1, c1 = build_vi()
    sp = speech.Speaker(e1)
    await sp.start()
    ok = await sp.frames_for("Xin chào các bạn.", False, "vi")
    e2, h2, m2, c2 = build_vi(main=(BAD_KEY,), vi=(BAD_KEY,))
    sp2 = speech.Speaker(e2)
    await sp2.start()
    await sp2.frames_for("English line.")
    down = await sp2.frames_for("Xin chào các bạn.", False, "vi")
    sp.close()
    sp2.close()
    return ok, down, m2


ok, down, m2 = asyncio.run(vi_frames())
check("Speaker.frames_for(lang='vi') returns the Vietnamese voice's frames (24 kHz audio into Discord frames)",
      len(ok) == 5 and all(len(f) == speech.FRAME_BYTES for f in ok), len(ok))
check("...and [] (not Piper's English) when no ElevenLabs voice can read it",
      down == [] and all("chào" not in s for fb in m2 for s in fb.spoken), (down, [fb.spoken for fb in m2]))

# ======================================================================================
print()
print("=== limits and hand-overs ===")
eng, http, made, clock = build_vi(vi=(TimeoutError("slow"),), main=(GOOD,))
http.on_call = lambda voice: setattr(clock, "t", clock.t + el.REQUEST_TIMEOUT - el.MIN_ATTEMPT_SECONDS / 2)
res, utt = reply_sentences(eng, 1)
check("with less than MIN_ATTEMPT_SECONDS of the budget left, the second voice is not tried",
      res == ["skip"] and [c[0] for c in http.calls] == [VI_VOICE], [c[0] for c in http.calls])

eng, http, made, clock = build(FakeHttp((500, b"")), fallback_engine=FakeFallback(fail_load="no piper here"))
waits = []
for i in range(6):
    try:
        eng.synthesize(f"Line {i}.")
    except speech.SpeechUnavailable:
        pass
    waits.append(round(eng._fallback_retry_at - clock.t))
    clock.t += waits[-1] + 1
check("a fallback that keeps failing to start is retried after 60, 120, 240, 480, then 600 s",
      waits == [60, 120, 240, 480, 600, 600], waits)

racy = Racy(KEY, VOICE, make_fallback=lambda: FakeFallback(), http=FakeHttp(), clock=Clock())
racy.load()
racy._u, racy._reads = 1000.0 + 600, 0
try:
    cooling = racy._cooling()
except TypeError:
    cooling = "TypeError"
check("_cooling() reads the cool-down once too (speaks() runs off the speech thread)", cooling is True, cooling)

eng, http, made, clock = build(FakeHttp((429, b"")))
eng.synthesize("Slow down.")
check("a 429 pauses for one minute", round(eng._until - clock.t) == 60, eng._until - clock.t)

echoed = [el.parse_model("sk bad!")[1], " ".join(el.parse_vi_settings(VI_VOICE, None, "sk bad!")[1])]
check("a model setting that isn't usable is named in the problem, and its value is not repeated",
      all(p and "sk bad" not in p for p in echoed), echoed)

# ======================================================================================
print()
print("=== source rules ===")
src = open(os.path.join(PROJ, "elevenlabs_tts.py"), encoding="utf-8").read()
imported = set()
for node in ast.walk(ast.parse(src)):
    if isinstance(node, ast.Import):
        imported |= {a.name.split(".")[0] for a in node.names}
    elif isinstance(node, ast.ImportFrom):
        imported.add((node.module or "").split(".")[0])
check("no ElevenLabs SDK and no HTTP library beyond the standard library",
      not imported & {"elevenlabs", "requests", "httpx", "aiohttp"}, imported)
check("it reads no environment variables (the bot parses settings)", "os.environ" not in src and "getenv" not in src)
check("it never logs the key variable", "_api_key" not in " ".join(
    ast.get_source_segment(src, n) or "" for n in ast.walk(ast.parse(src))
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("debug", "info", "warning", "error", "log")))
check("the output is requested as raw PCM, never MP3", el.OUTPUT_FORMAT.startswith("pcm_"))
check("importing it pulls in no PyTorch, Kokoro, Piper or onnxruntime",
      not any(m in sys.modules for m in ("torch", "kokoro", "piper", "onnxruntime")))
gi = open(os.path.join(PROJ, ".gitignore"), encoding="utf-8").read().split()
check("the replay cache folder is gitignored", "tts_cache/" in gi and os.path.basename(el.CACHE_DIR) == "tts_cache", el.CACHE_DIR)
tools_src = "".join(open(os.path.join(PROJ, "tools", f), encoding="utf-8").read() for f in os.listdir(os.path.join(PROJ, "tools")) if f.endswith(".py"))
check("no tool reads the cache folder or imports the engine (playback only, never training data)",
      "tts_cache" not in tools_src and "elevenlabs_tts" not in tools_src)

finish("ALL ELEVENLABS TESTS PASSED")
