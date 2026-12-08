"""
ElevenLabs as an optional speech engine (TTS_ENGINE=elevenlabs).

Amy sends one sentence of her own text to ElevenLabs' text-to-speech REST endpoint and plays
the raw audio that comes back. If anything goes wrong - no key, no network, a timeout, an
error, no credits left - that sentence is spoken by a local fallback engine (Piper or Kokoro,
created only when first needed), so she never goes silent.

Rules this module keeps (ARCHITECTURE.md, "Speech"):
- PLAYBACK ONLY. ElevenLabs' Prohibited Use Policy forbids using its output to train or tune
  a model. Nothing here writes audio anywhere except the small replay cache, and that cache is
  never read by any training or tuning tool.
- No SDK: standard library only - one HTTPS POST per line, plus one GET of the voice's saved
  settings at load (only when a setting is chosen). The key goes only in the `xi-api-key`
  header, and is never logged, repr'd or put in an exception message.
- Raw 16-bit PCM at 24 kHz is requested, so there is nothing to decode and the rate already
  matches the rest of the pipeline.
- This module reads no environment variables; the bot parses the settings and passes them in.
"""
import hashlib
import http.client
import json
import logging
import math
import os
import re
import struct
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

import config
import logs
import speech

log = logging.getLogger("amy.elevenlabs")

API_HOST = "https://api.elevenlabs.io"      # fixed, so the key can never be sent anywhere else
OUTPUT_FORMAT = "pcm_24000"                 # raw 16-bit mono, 24 kHz: no decoding, no extra plan tier
RATE = 24000
# Flash v2.5: current, 0.5 credit per character (half of Multilingual v2), about 75-100 ms.
DEFAULT_MODEL = "eleven_flash_v2_5"
REQUEST_TIMEOUT = 15.0                      # seconds, for the whole request including the DNS lookup
MIN_ATTEMPT_SECONDS = 1.0                   # a second voice isn't tried with less than this left of the budget
MAX_RESPONSE_BYTES = 16 * 1024 * 1024      # ~5.8 minutes of 24 kHz audio; more is a broken reply
USER_AGENT = "amy-tts/1"

# How long ElevenLabs is left alone after each kind of failure (seconds). "config" is forever:
# a rejected key or voice id doesn't fix itself, and retrying only repeats the error.
QUOTA_COOLDOWN = 3600.0
RATE_COOLDOWN = 60.0
TRANSIENT_COOLDOWN = 30.0                   # network down, timeout, 5xx: don't make every line wait 15 s
TRANSIENT_MAX = 600.0                       # ...doubling on each repeat (30, 60, 120 ... 600), reset by a success
REQUEST_REPEAT_COOLDOWN = 300.0             # the same 4xx twice in a row: stop paying a round trip per line
FALLBACK_RETRY = 60.0                       # a fallback that failed to start is retried after this, doubling to 600
FOREVER = float("inf")
COOLDOWNS: Dict[str, float] = {"quota": QUOTA_COOLDOWN, "config": FOREVER, "rate": RATE_COOLDOWN,
                               "transient": TRANSIENT_COOLDOWN, "request": 0.0}
LOG_USAGE_EVERY = 25                        # requests between INFO lines with the character count

FALLBACKS = ("piper", "kokoro")
DEFAULT_FALLBACK = "piper"

CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tts_cache")
CACHE_MAX_ENTRIES = 200
CACHE_MAX_BYTES = 50 * 1024 * 1024
_CACHE_MAGIC = b"AMYEL1\n"                  # + 4-byte length: a damaged or foreign file fails the check
_STALE_TMP_SECONDS = 600.0

# ElevenLabs ids are letters, digits, "_" and "-". Checked because the voice id goes into a URL.
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")      # always used with fullmatch: "$" would accept a trailing newline
# A key goes into an HTTP header: visible ASCII only. A newline or a smart quote makes http.client raise
# with the key in the message, so such a key is treated as not usable.
_KEY = re.compile(r"[!-~]+")                    # fullmatch, for the same reason
# Body codes that mean the key, voice or model itself is wrong, whatever the status. Names from
# ElevenLabs' older error format; not all are confirmed in the current docs.
_CONFIG_CODES = ("invalid_api_key", "voice_not_found", "model_not_found", "model_id_does_not_exist")
_QUOTA_CODES = ("quota_exceeded", "insufficient_credits")
# Models ElevenLabs documents WITHOUT Vietnamese (https://elevenlabs.io/docs/overview/models):
# Multilingual v2 has 29 languages and Vietnamese isn't one; Flash v2 and Turbo v2 are English only.
NO_VIETNAMESE_MODELS = frozenset({
    "eleven_multilingual_v2", "eleven_multilingual_v1", "eleven_monolingual_v1",
    "eleven_flash_v2", "eleven_turbo_v2", "eleven_english_sts_v2", "eleven_english_sts_v1"})


# ---- Settings (pure; the bot passes the raw values in) -----------------------------------------
def parse_voice_id(raw: Optional[str], name: str = "ELEVENLABS_VOICE_ID") -> Tuple[str, Optional[str]]:
    """ELEVENLABS_VOICE_ID. Blank -> "" (the engine then falls back and warns once)."""
    if raw is None or not raw.strip():
        return "", None
    value = raw.strip()
    if not _ID.fullmatch(value):
        return "", f"{name} doesn't look like a voice id (letters, digits, - and _ only); ignoring it."
    return value, None


def supports_vietnamese(model: str) -> bool:
    """
    Whether `model` can read Vietnamese. ElevenLabs' models page lists Vietnamese for Flash v2.5,
    Turbo v2.5, Eleven v3 and v4 - not for Multilingual v2 (29 languages, no Vietnamese) nor the
    English-only Flash v2, Turbo v2 and v1 models. A model not in NO_VIETNAMESE_MODELS is assumed
    able (a newer one), so a future model isn't refused for being unknown.
    """
    return model not in NO_VIETNAMESE_MODELS


def parse_vi_settings(voice_raw: Optional[str], key_raw: Optional[str],
                      model_raw: Optional[str]) -> Tuple[Tuple[str, str, str], List[str]]:
    """
    ELEVENLABS_VI_VOICE_ID / _VI_API_KEY / _VI_MODEL -> ((voice_id, api_key, model), problems).
    Same charset rules as the main ones (fullmatch). A blank key or model is "" = "use the main
    one" (the engine fills it in). A key or voice id that is set but not usable switches the
    Vietnamese voice OFF (returns an empty voice id) - sending the main key to a voice that
    belongs to another account would only get a refusal. Problems never contain a value.
    """
    problems: List[str] = []
    voice, problem = parse_voice_id(voice_raw, "ELEVENLABS_VI_VOICE_ID")
    if problem:
        problems.append(problem)
    key = (key_raw or "").strip()
    if key and not _KEY.fullmatch(key):
        problems.append("ELEVENLABS_VI_API_KEY isn't usable (visible ASCII characters only, no spaces); "
                        "the Vietnamese voice is off.")
        key, voice = "", ""
    model = (model_raw or "").strip()
    if model and not _ID.fullmatch(model):
        problems.append("ELEVENLABS_VI_MODEL doesn't look like a model id; using ELEVENLABS_MODEL for Vietnamese.")
        model = ""
    return (voice, key, model), problems


def parse_model(raw: Optional[str]) -> Tuple[str, Optional[str]]:
    """ELEVENLABS_MODEL: a model id, blank = the default (Flash v2.5)."""
    if raw is None or not raw.strip():
        return DEFAULT_MODEL, None
    value = raw.strip()
    if not _ID.fullmatch(value):
        return DEFAULT_MODEL, f"ELEVENLABS_MODEL doesn't look like a model id; using {DEFAULT_MODEL}."
    return value, None


def parse_fallback(raw: Optional[str]) -> Tuple[str, Optional[str]]:
    """ELEVENLABS_FALLBACK: piper (default) or kokoro."""
    if raw is None or not raw.strip():
        return DEFAULT_FALLBACK, None
    word = raw.strip().lower()
    if word in FALLBACKS:
        return word, None
    return DEFAULT_FALLBACK, (f"ELEVENLABS_FALLBACK={raw.strip()!r} isn't one of "
                              f"{', '.join(FALLBACKS)}; using {DEFAULT_FALLBACK}.")


def parse_voice_settings(stability: Optional[str], similarity: Optional[str],
                         speed: Optional[str], prefix: str = "ELEVENLABS_") -> Tuple[Dict[str, float], List[str]]:
    """
    The optional ELEVENLABS_STABILITY / _SIMILARITY / _SPEED (or, with prefix "ELEVENLABS_VI_",
    the Vietnamese voice's own). Blank ones are left out of the request, so the voice keeps the
    settings it was designed with. Returns (settings, problems).
    """
    out: Dict[str, float] = {}
    problems: List[str] = []
    for name, key, raw, lo, hi in ((prefix + "STABILITY", "stability", stability, 0.0, 1.0),
                                   (prefix + "SIMILARITY", "similarity_boost", similarity, 0.0, 1.0),
                                   (prefix + "SPEED", "speed", speed, 0.7, 1.2)):
        if raw is None or not raw.strip():
            continue
        value, problem = config.parse_float(name, raw, default=-1.0, minimum=lo, maximum=hi)
        if problem:
            problems.append(problem.replace("using -1.0", "ignoring it") if value == -1.0 else problem)
        if value != -1.0:
            out[key] = value
    return out, problems


def credit_rate(model: str) -> Optional[float]:
    """Credits per character for `model` when known: Flash and Turbo 0.5, Multilingual 1. Else None."""
    if model.startswith(("eleven_flash_", "eleven_turbo_")):
        return 0.5
    if model.startswith("eleven_multilingual_"):
        return 1.0
    return None


_SETTING_LABELS = (("stability", "stability"), ("similarity_boost", "similarity"), ("speed", "speed"))


def format_settings(settings: Optional[Dict[str, float]]) -> str:
    """'stability 0.6, speed 0.92' for the settings chosen in .env ("" for none). Numbers only. Pure."""
    s = settings or {}
    return ", ".join(f"{label} {s[key]:g}" for key, label in _SETTING_LABELS if key in s)


def format_elevenlabs(model: str, fallback: str, vi_model: str = "",
                      settings: Optional[Dict[str, float]] = None,
                      vi_settings: Optional[Dict[str, float]] = None) -> str:
    """'ElevenLabs eleven_flash_v2_5 (fallback: piper)', for /voice and the log. `vi_model` set
    means a separate Vietnamese voice is configured (its model is shown, never its id or key).
    The settings chosen in .env are shown too, so a missing or mistyped line is visible."""
    main = format_settings(settings)
    main = f" ({main})" if main else ""
    vi = ""
    if vi_model:
        vs = format_settings(vi_settings)
        vi = f" + Vietnamese voice ({vi_model}{', ' + vs if vs else ''})"
    return f"ElevenLabs {model}{main}{vi} (fallback: {fallback})"


# ---- The request and what comes back (pure) -----------------------------------------------------
def request_url(voice_id: str) -> str:
    return f"{API_HOST}/v1/text-to-speech/{voice_id}?output_format={OUTPUT_FORMAT}"


def auth_headers(api_key: str) -> Dict[str, str]:
    """The key and User-Agent every request to ElevenLabs carries."""
    return {"xi-api-key": api_key, "User-Agent": USER_AGENT}


def request_headers(api_key: str) -> Dict[str, str]:
    return {**auth_headers(api_key), "Content-Type": "application/json"}


def request_body(text: str, model: str, voice_settings: Dict[str, float]) -> bytes:
    """Only Amy's text and the model - plus voice settings when some were chosen. Nothing else."""
    body: Dict[str, Any] = {"text": text, "model_id": model}
    if voice_settings:
        body["voice_settings"] = dict(voice_settings)
    return json.dumps(body).encode("utf-8")


def error_code(body: bytes) -> str:
    """
    The short machine code from an ElevenLabs error body ("invalid_api_key", "quota_exceeded"),
    letters/digits/underscore only, at most 40 characters - the one thing about a body that is
    safe to log. "" when there isn't one.
    """
    try:
        data = json.loads(body[:8192])
    except ValueError:
        data = None
    detail = data.get("detail") if isinstance(data, dict) else None
    value = ""
    if isinstance(detail, dict):
        value = str(detail.get("code") or detail.get("status") or "")
    elif isinstance(detail, str):
        value = detail
    code = re.sub(r"[^a-z0-9_]", "", value.lower().replace(" ", "_"))[:40]
    if not code:
        low = body[:2048].lower()
        code = next((c for c in _QUOTA_CODES if c.encode() in low), "")
    return code


def classify_response(status: int, body: bytes) -> Tuple[str, str]:
    """
    (kind, code) for a response that wasn't a success. Kinds: "quota" (credits used up),
    "config" (key or voice refused), "rate" (slow down), "transient" (their side or the network),
    "request" (this one request was bad). The body's code wins over the status: ElevenLabs has
    answered "quota_exceeded" under 401.
    """
    code = error_code(body)
    if code in _QUOTA_CODES or status == 402:
        return "quota", code
    if status in (401, 403, 404) or code in _CONFIG_CODES:
        return "config", code
    if status == 429:
        return "rate", code
    if status == 408 or status >= 500:
        return "transient", code
    return "request", code


def is_audio_reply(ctype: str) -> bool:
    """
    Whether a 200's Content-Type can be audio. Only a type that is clearly something else (text,
    JSON, other `+json`) is refused: the real API's type for raw PCM isn't confirmed, and
    throwing away a reply that was billed for would be worse than playing the odd bad one
    (which is whole-sample PCM or nothing, checked next).
    """
    base = ctype.split(";")[0].strip().lower()
    return not (base.startswith("text/") or base == "application/json" or base.endswith("+json"))


class _Refused(Exception):
    """ElevenLabs couldn't produce this sentence. `kind` is a COOLDOWNS key; `why` is safe to log."""

    def __init__(self, kind: str, why: str, sig: str = "") -> None:
        super().__init__(why)
        self.kind = kind
        self.why = why
        self.sig = sig                           # "status:code", to tell a repeated error from a new one


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: urllib would resend the API key header to wherever it points."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:     # type: ignore[override]
        return None


HttpPost = Callable[[str, Dict[str, str], bytes, float], Tuple[int, bytes, str]]


def _post(url: str, headers: Dict[str, str], body: bytes, timeout: float) -> Tuple[int, bytes, str]:
    """The request itself, on whatever thread calls it. See urllib_post."""
    deadline = time.monotonic() + timeout
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        # Each socket operation may take as long as the whole limit: the endpoint sends its headers
        # only after the entire sentence is generated, so a long line can legitimately wait for them.
        # urllib_post stops waiting at `timeout` regardless.
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as resp:
            ctype = resp.headers.get("Content-Type", "") or ""
            chunks: List[bytes] = []
            size = 0
            while True:
                if time.monotonic() > deadline:
                    raise TimeoutError("the reply took too long")
                block = resp.read1(65536)      # whatever has arrived, not a full 64 KB
                if not block:
                    return resp.status, b"".join(chunks), ctype
                chunks.append(block)
                size += len(block)
                if size > MAX_RESPONSE_BYTES:
                    return resp.status, b"".join(chunks), ctype    # the caller rejects an oversized reply
    except urllib.error.HTTPError as e:
        try:
            data = e.read(8192)
        except OSError:
            data = b""
        return e.code, data, e.headers.get("Content-Type", "") or ""
    except http.client.HTTPException as e:
        raise OSError(type(e).__name__) from e


def run_with_deadline(fn: Callable[[], Any], timeout: float, name: str) -> Tuple[str, Any]:
    """
    Run `fn` on a daemon helper thread called `name` and wait at most `timeout` seconds. Returns
    ("ok", result), ("err", the exception it raised) or ("timeout", None); the thread is never
    waited for again after a timeout (it ends on its own). Used for calls whose DNS lookup has no
    timeout of its own.
    """
    box: List[Tuple[str, Any]] = []

    def work() -> None:
        try:
            box.append(("ok", fn()))
        except Exception as e:      # boundary: carry any failure over to the calling thread
            box.append(("err", e))

    thread = threading.Thread(target=work, name=name, daemon=True)
    thread.start()
    thread.join(timeout)
    return box[0] if box else ("timeout", None)


def urllib_post(url: str, headers: Dict[str, str], body: bytes, timeout: float) -> Tuple[int, bytes, str]:
    """
    POST and return (status, body, Content-Type). An HTTP error status is a normal return; network
    trouble (no route, reset, TLS, no answer) raises OSError, and a header the HTTP library
    refuses raises ValueError. The WHOLE call, DNS lookup included (which has no timeout of its
    own), is cut off after `timeout` seconds: it runs on a helper thread that the caller stops
    waiting for, and that thread ends by itself on its short per-operation timeout.
    """
    kind, value = run_with_deadline(lambda: _post(url, headers, body, timeout), timeout, "elevenlabs-post")
    if kind == "timeout":
        raise TimeoutError("no answer in time")
    if kind == "err":
        raise value
    return value


# ---- The voice's saved settings ---------------------------------------------------------------
# ElevenLabs' docs say request voice_settings "override stored settings" but not what happens to
# the fields a request leaves out (saved values or API defaults?). So when some settings are chosen
# in .env, Amy reads the voice's SAVED settings once at load and sends the chosen ones on top of
# them: a blank setting then really keeps the saved value, whichever way the API behaves.
STORED_SETTING_KEYS = ("stability", "similarity_boost", "style", "use_speaker_boost", "speed")
SETTINGS_TIMEOUT = 5.0
SettingsFetch = Callable[[str, str], Optional[Dict[str, float]]]


def settings_url(voice_id: str) -> str:
    return f"{API_HOST}/v1/voices/{voice_id}/settings"


def parse_stored_settings(body: bytes) -> Optional[Dict[str, float]]:
    """GET .../settings -> the voice's saved settings (known keys; numbers, and the boost flag). None if unreadable. Pure."""
    try:
        data = json.loads(body[:8192])
    except (ValueError, RecursionError):           # RecursionError: deeply nested junk
        return None
    if not isinstance(data, dict):
        return None
    out: Dict[str, float] = {}
    for key in STORED_SETTING_KEYS:
        value = data.get(key)
        if key == "use_speaker_boost":
            if isinstance(value, bool):
                out[key] = value
        elif (isinstance(value, (int, float)) and not isinstance(value, bool)
              and math.isfinite(value)):                # json.loads accepts NaN and Infinity; they'd be sent back
            out[key] = float(value)
    return out


def merge_settings(stored: Optional[Dict[str, float]], chosen: Dict[str, float]) -> Dict[str, float]:
    """What to send: nothing when nothing is chosen (the voice uses its saved settings), else the
    chosen ones on top of the saved ones; only the chosen ones when the saved ones couldn't be read. Pure."""
    if not chosen:
        return {}
    if stored is None:
        return dict(chosen)
    return {**stored, **chosen}


def _get_settings(api_key: str, voice_id: str, timeout: float) -> Optional[Dict[str, float]]:
    """The GET itself, on whatever thread calls it. See fetch_voice_settings."""
    req = urllib.request.Request(settings_url(voice_id), method="GET",
                                 headers=auth_headers(api_key))
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return parse_stored_settings(resp.read(8192))
    except (OSError, ValueError, http.client.HTTPException):    # HTTPError and URLError are OSErrors
        return None


def fetch_voice_settings(api_key: str, voice_id: str, timeout: float = SETTINGS_TIMEOUT,
                         get: Callable[[str, str, float], Optional[Dict[str, float]]] = _get_settings
                         ) -> Optional[Dict[str, float]]:
    """
    The voice's saved settings from ElevenLabs (free, no characters), None on any failure. Never
    raises, and logs only at DEBUG (the caller says it at INFO). Like urllib_post, the WHOLE call - DNS lookup and a slow reply included - is
    cut off after `timeout`: it runs on a helper thread that is no longer waited for, so a stuck
    resolver can't keep the voice "loading".
    """
    def work() -> Optional[Dict[str, float]]:
        try:
            return get(api_key, voice_id, timeout)
        except Exception as e:      # boundary: whatever it was, the answer is "couldn't read them"
            logs.log_failure("ElevenLabs saved settings: the request failed", e, (OSError, ValueError),
                             level=logging.DEBUG, logger=log)       # the caller logs the INFO line
            return None

    kind, value = run_with_deadline(work, timeout, "elevenlabs-settings")
    return value if kind == "ok" else None


# ---- The replay cache ---------------------------------------------------------------------------
def cache_key(voice_id: str, model: str, voice_settings: Dict[str, float], text: str) -> str:
    """Identity of one rendered line: voice, model, settings, output format and the exact text."""
    blob = json.dumps({"v": 1, "voice": voice_id, "model": model, "settings": voice_settings,
                       "format": OUTPUT_FORMAT, "text": text}, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class AudioCache:
    """
    Rendered lines kept on disk so a repeated line ("Up next", "Paused") costs no credits.

    PLAYBACK REUSE ONLY - never a dataset, never read by any training or tuning tool. Capped at
    `max_entries` files and `max_bytes` in total, oldest first (a hit counts as use). Files are
    written whole (temp file, then rename), carry a magic header and a length, and one that
    fails the check is deleted and treated as a miss. Nothing here raises.
    """

    def __init__(self, folder: str, max_entries: int = CACHE_MAX_ENTRIES,
                 max_bytes: int = CACHE_MAX_BYTES) -> None:
        self.folder = folder
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self._save_warned = False

    def _path(self, key: str) -> str:
        return os.path.join(self.folder, key + ".pcm")

    def get(self, key: str) -> Optional[bytes]:
        path = self._path(key)
        try:
            with open(path, "rb") as f:
                raw = f.read(self.max_bytes + 64)
        except OSError:
            return None
        head = len(_CACHE_MAGIC) + 4
        if (len(raw) > head and raw.startswith(_CACHE_MAGIC)
                and struct.unpack("<I", raw[len(_CACHE_MAGIC):head])[0] == len(raw) - head
                and (len(raw) - head) % 2 == 0):
            try:
                os.utime(path)                      # a hit is a use: it stays longer
            except OSError:
                pass
            return raw[head:]
        log.debug("A cached line failed its check - deleting it")
        try:
            os.remove(path)
        except OSError:
            pass
        return None

    def put(self, key: str, pcm: bytes) -> None:
        if not pcm or len(pcm) + 16 > self.max_bytes:
            return
        tmp = ""
        try:
            os.makedirs(self.folder, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.folder, suffix=".tmp")
            with os.fdopen(fd, "wb") as f:
                f.write(_CACHE_MAGIC + struct.pack("<I", len(pcm)) + pcm)
            os.replace(tmp, self._path(key))
            tmp = ""
            self.prune()
        except OSError as e:
            # Once at WARNING (a locked OneDrive folder would repeat it for every line), then DEBUG.
            log.log(logging.DEBUG if self._save_warned else logging.WARNING,
                    f"ElevenLabs cache: couldn't save a line ({type(e).__name__})")
            self._save_warned = True
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def prune(self) -> None:
        """Delete the oldest entries until both caps hold; clear abandoned temp files."""
        try:
            names = os.listdir(self.folder)
        except OSError:
            return
        now = time.time()
        entries: List[Tuple[int, str, int]] = []
        for name in names:
            path = os.path.join(self.folder, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if name.endswith(".tmp"):
                if now - st.st_mtime > _STALE_TMP_SECONDS:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            elif name.endswith(".pcm"):
                entries.append((st.st_mtime_ns, name, st.st_size))
        entries.sort()
        total = sum(size for _, _, size in entries)
        count = len(entries)
        for _, name, size in entries:
            if count <= self.max_entries and total <= self.max_bytes:
                break
            try:
                os.remove(os.path.join(self.folder, name))
            except OSError:
                continue
            count -= 1
            total -= size


# ---- The engine ---------------------------------------------------------------------------------
class ElevenLabsEngine(speech.SpeechEngine, speech.VoiceSlot):
    """
    Text in, 24 kHz 16-bit mono out, from ElevenLabs - or from the fallback engine when it can't.

    `synthesize` runs on Speaker's single speech thread and blocks (at most REQUEST_TIMEOUT).
    Order: the replay cache, then ElevenLabs (unless cooling down), then the fallback. Piper's
    text fixes, pitch shift and EQ belong to PiperEngine and never touch ElevenLabs audio.
    Fallback audio is resampled to 24 kHz here, so `rate` never changes under the Speaker.

    `synthesize_repeating` is for Amy's own fixed lines (confirmations, "Up next", hello and
    goodbye): those are also SAVED in the replay cache. `synthesize` (chat replies, /say) only
    reads it, so one-off chat text is never written to disk.
    """
    name = "ElevenLabs"
    rate = RATE

    def __init__(self, api_key: str, voice_id: str, model: str = DEFAULT_MODEL,
                 fallback: str = DEFAULT_FALLBACK,
                 make_fallback: Optional[Callable[[], speech.SpeechEngine]] = None,
                 voice_settings: Optional[Dict[str, float]] = None,
                 cache: Optional[AudioCache] = None, http: Optional[HttpPost] = None,
                 clock: Callable[[], float] = time.monotonic,
                 timeout: float = REQUEST_TIMEOUT,
                 fallback_check: Optional[Callable[[], Optional[str]]] = None,
                 vi_voice_id: str = "", vi_api_key: str = "", vi_model: str = "",
                 vi_slot: Optional[speech.VoiceSlot] = None,
                 vi_voice_settings: Optional[Dict[str, float]] = None,
                 settings_fetch: Optional[SettingsFetch] = None) -> None:
        self._api_key = api_key
        self.voice_id = voice_id
        self.model = model
        # Names of the settings behind this voice (for messages), and what speaks when it can't.
        self._names = ("ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID", "ELEVENLABS_MODEL")
        self._label = "ElevenLabs"
        # The Vietnamese slot (speech.VoiceSlot): an ElevenLabs voice built from vi_voice_id below, or
        # any other VoiceSlot passed as vi_slot (another provider later). The routing uses only the slot interface.
        self._vi: Optional[speech.VoiceSlot] = vi_slot
        self._main: Optional[ElevenLabsEngine] = None    # on the Vietnamese voice: the main one
        self.vi_ignored = ""                             # why a set Vietnamese voice isn't used
        self.fallback_name = fallback
        self._make_fallback = make_fallback
        self._fallback_check = fallback_check    # cheap "is the fallback installed?" test, run at load
        self._chosen = dict(voice_settings or {})        # what .env chose; voice_settings is what is SENT
        self.voice_settings = dict(self._chosen)        # becomes chosen-on-top-of-saved at load
        self._settings_fetch = settings_fetch           # None = never ask (tests, and the default)
        self.cache = cache
        self._http: HttpPost = http or urllib_post
        self._clock = clock
        self.timeout = timeout
        self.missing: List[str] = []             # settings that were not usable, set by load()
        self._loaded = False
        self._closed = False
        self._lock = threading.Lock()            # guards _closed/_fallback hand-over between close() and _fallback_engine
        self._type_logged = False
        self._fallback: Optional[speech.SpeechEngine] = None
        self._fallback_error: Optional[str] = None
        self._fallback_retry_at = 0.0
        self._fallback_failures = 0
        self._until: Optional[float] = None      # cooling down until this clock reading
        self._cool_kind = ""
        self._unhealthy = ""                     # the kind of the last failure, until a success
        self._transient_streak = 0               # failures in a row that were the network's or theirs
        self._last_sig = ""                      # the last "request" failure's status:code
        self._request_streak = 0
        self.chars_sent = 0                      # characters of requests that SUCCEEDED (what is billed)
        self.attempts = 0                        # requests made, successful or not
        self.successes = 0
        self.cache_hits = 0
        self.fallback_lines = 0
        if vi_voice_id and vi_slot is None:
            # The Vietnamese voice is a second, voice-only engine of this class: its own key, voice,
            # model, cool-down and counters, and no fallback of its own (the main voice and then the
            # "short English line" stand in). It shares this engine's HTTP layer and clock.
            # Its voice settings are its OWN (ELEVENLABS_VI_STABILITY/...), never the main voice's:
            # blank ones keep the settings the Vietnamese voice was designed with.
            vi_key, vi_model_id = vi_api_key or api_key, vi_model or model
            if not supports_vietnamese(vi_model_id):
                which = "ELEVENLABS_VI_MODEL" if vi_model else "ELEVENLABS_MODEL (ELEVENLABS_VI_MODEL is blank)"
                self.vi_ignored = f"{which} is {vi_model_id}, which can't read Vietnamese"
                if vi_voice_settings:
                    self.vi_ignored += " (so ELEVENLABS_VI_STABILITY/_SIMILARITY/_SPEED do nothing either)"
            else:
                vi = ElevenLabsEngine(vi_key, vi_voice_id, model=vi_model_id, fallback=fallback,
                                      voice_settings=vi_voice_settings, settings_fetch=settings_fetch,
                                      cache=cache, timeout=timeout,
                                      http=lambda u, h, b, t: self._http(u, h, b, t),
                                      clock=lambda: self._clock())
                vi._names = ("ELEVENLABS_VI_API_KEY or ELEVENLABS_API_KEY", "ELEVENLABS_VI_VOICE_ID",
                             "ELEVENLABS_VI_MODEL or ELEVENLABS_MODEL")
                vi._label = "ElevenLabs Vietnamese voice"
                vi._main = self
                self._vi = vi

    def __repr__(self) -> str:                    # never shows the key
        return f"ElevenLabsEngine(model={self.model!r}, fallback={self.fallback_name!r})"

    def _stand_in(self) -> str:
        """Who speaks a line this voice can't: the fallback engine, or for the Vietnamese voice the main voice."""
        return "the main voice" if self._main is not None else self.fallback_name

    # -- lifecycle ----
    def _check_settings(self) -> None:
        self.missing = [n for n, ok in ((self._names[0], bool(_KEY.fullmatch(self._api_key))),
                                        (self._names[1], bool(_ID.fullmatch(self.voice_id)))) if not ok]

    def load(self) -> None:
        self._closed = False
        self._fallback_error, self._fallback_retry_at, self._fallback_failures = None, 0.0, 0   # a stale failure isn't news
        self._check_settings()
        self._load_vietnamese()
        if self.missing:
            log.warning(f"{' and '.join(self.missing)} not set (or not usable) in .env - "
                        f"Amy will speak with the {self.fallback_name} fallback voice instead of ElevenLabs")
            self._fallback_engine()                 # always needed now: fail the load if it can't run
        else:
            self._apply_saved_settings()
            log.info(f"ElevenLabs voice configured ({self.model}); the {self.fallback_name} "
                     "fallback loads only if it is needed")
            problem = self._fallback_check() if self._fallback_check else None
            if problem:
                log.warning(f"ELEVENLABS_FALLBACK={self.fallback_name} isn't ready ({problem}) - "
                            "if ElevenLabs fails, those lines will not be spoken")
        self._loaded = True

    def _apply_saved_settings(self) -> None:
        """At load, on the loading thread: send the chosen settings on top of the voice's saved ones (see merge_settings)."""
        self.voice_settings = dict(self._chosen)
        if not self._chosen or self._settings_fetch is None:
            return
        stored = self._settings_fetch(self._api_key, self.voice_id)
        if stored is None:
            log.info(f"Couldn't read the saved voice settings for {self._label} (a key that can't read voices "
                     "also does this); the settings left blank in .env may use ElevenLabs' defaults "
                     "instead of the voice's own")
            return
        self.voice_settings = merge_settings(stored, self._chosen)

    def _load_vietnamese(self) -> None:
        """Set up the Vietnamese voice and say, once, what Vietnamese will sound like. Names settings, never values."""
        vi = self._vi
        if self.vi_ignored:
            log.warning(f"ElevenLabs Vietnamese voice not used: {self.vi_ignored}; set ELEVENLABS_VI_MODEL "
                        "to a model with Vietnamese (the docs list eleven_flash_v2_5 and eleven_v3)")
        unusable = vi is None
        if isinstance(vi, ElevenLabsEngine):         # another provider's slot sets itself up
            vi._closed, vi._loaded = False, True
            vi._check_settings()
            unusable = bool(vi.missing)
            if vi.missing:
                log.warning(f"{' and '.join(vi.missing)} not usable in .env - the main voice reads Vietnamese instead")
            else:
                vi._apply_saved_settings()
                log.info(f"ElevenLabs Vietnamese voice configured ({vi.model})")
        if not supports_vietnamese(self.model) and unusable and not self.vi_ignored:
            log.info(f"The main ElevenLabs model ({self.model}) can't read Vietnamese and no Vietnamese voice is "
                     "usable: Vietnamese replies get a short English line instead")

    def close(self) -> None:
        if self._vi is not None:
            self._vi.close()
        with self._lock:                           # never between _fallback_engine's check and its assignment
            self._closed = True
            self._loaded = False
            fallback, self._fallback = self._fallback, None
        if fallback is not None:
            fallback.close()

    # -- fallback ----
    def _fallback_engine(self) -> speech.SpeechEngine:
        if self._fallback is not None:
            return self._fallback
        if self._closed:
            raise speech.SpeechUnavailable("ElevenLabs isn't loaded")
        if self._fallback_error is not None and self._clock() < self._fallback_retry_at:
            raise speech.SpeechUnavailable(self._fallback_error)
        try:
            if self._make_fallback is None:
                raise speech.SpeechUnavailable("no fallback voice is set up")
            engine = self._make_fallback()
            engine.load()
        except (RuntimeError, OSError, ImportError, ValueError) as e:      # SpeechUnavailable is a RuntimeError
            self._fallback_failures += 1
            delay = min(FALLBACK_RETRY * 2 ** (self._fallback_failures - 1), TRANSIENT_MAX)
            self._fallback_error = f"the {self.fallback_name} fallback voice can't start: {e}"
            self._fallback_retry_at = self._clock() + delay
            log.log(logging.WARNING if self._fallback_failures == 1 else logging.INFO,
                    f"{self._fallback_error} (it is tried again after {delay:.0f} s if needed)")
            raise speech.SpeechUnavailable(self._fallback_error) from e
        with self._lock:                            # not held across load(); check and assign are one step
            closed = self._closed
            if not closed:
                self._fallback, self._fallback_error, self._fallback_failures = engine, None, 0
        if closed:                                  # close() ran while it was loading: don't leak it
            engine.close()
            raise speech.SpeechUnavailable("ElevenLabs isn't loaded")
        log.info(f"Fallback voice ready ({engine.name})")
        return engine

    def _speak_fallback(self, text: str) -> bytes:
        engine = self._fallback_engine()
        self.fallback_lines += 1
        pcm = engine.synthesize(text)
        return speech.resample_mono(pcm, engine.rate, RATE)

    # -- the main call ----
    def synthesize(self, text: str) -> bytes:
        return self._synthesize(text, repeating=False)

    def synthesize_repeating(self, text: str) -> bytes:
        return self._synthesize(text, repeating=True)

    def _synthesize(self, text: str, repeating: bool) -> bytes:
        if not self._loaded or self._closed:
            raise speech.SpeechUnavailable("ElevenLabs isn't loaded")
        text = text.strip()
        if not text:
            return b""
        pcm = self._try_voice(text, repeating)
        if pcm is not None:
            return pcm
        return self._speak_fallback(text)

    def _try_voice(self, text: str, repeating: bool, timeout: Optional[float] = None,
                   lang: str = "en") -> Optional[bytes]:
        """
        This voice only: the replay cache, then ElevenLabs unless cooling down. None = it couldn't.
        `timeout` caps this one request (default: the engine's own); `lang` only shapes the log advice.
        """
        if self.missing:
            return None
        key = cache_key(self.voice_id, self.model, self.voice_settings, text)
        cached = self.cache.get(key) if self.cache else None
        if cached:
            self.cache_hits += 1
            return cached
        if self._may_try():
            try:
                pcm = self._fetch(text, timeout)
            except _Refused as e:
                self._note_failure(e, lang)
                self._share_failure(e)
            else:
                self._note_success(len(text))
                if repeating and self.cache:
                    self.cache.put(key, pcm)
                return pcm
        return None

    # -- Vietnamese ----
    def _cooling(self) -> bool:
        until = self._until                         # read once: the speech thread may clear it meanwhile
        return until is not None and self._clock() < until

    # The VoiceSlot interface, for when this engine is used AS the Vietnamese slot (voice-only).
    def available(self) -> bool:
        return self._loaded and not self._closed and not self.missing and not self._cooling()

    def try_speak(self, text: str, repeating: bool = False,
                  timeout: Optional[float] = None) -> Optional[bytes]:
        return self._try_voice(text, repeating, timeout, "vi")

    def status(self) -> str:
        if self.missing:
            return f"own voice not usable ({' and '.join(self.missing)} not set)"
        rate = credit_rate(self.model)
        credits = f", about {round(self.chars_sent * rate):,} credits" if rate is not None else ""
        return f"own voice, {self.chars_sent:,} characters sent{credits}; {self.state()}"

    def _vi_voices(self) -> List[speech.VoiceSlot]:
        """The voices that could read Vietnamese right now, best first: the Vietnamese slot, then the main voice."""
        voices: List[speech.VoiceSlot] = []
        vi = self._vi
        if vi is not None and vi.available():
            voices.append(vi)
        if supports_vietnamese(self.model) and not self.missing and not self._cooling():
            voices.append(self)
        return voices

    def speaks(self, lang: str) -> bool:
        if lang == "en":
            return True                             # the fallback covers English whatever happens
        return lang == "vi" and self._loaded and not self._closed and bool(self._vi_voices())

    def synthesize_lang(self, text: str, lang: str, repeating: bool = False,
                        utterance: Optional[speech.Utterance] = None) -> bytes:
        """
        Vietnamese: ONE voice per utterance. The first sentence tries the voices in order (the
        Vietnamese slot, then the main voice) - nothing has been heard yet, so failing over is fine -
        within a single REQUEST_TIMEOUT budget in total, and the voice that gets audio is pinned in
        `utterance`. Every later sentence goes to that voice only; if it fails the sentence is
        refused and the caller ends the reply there (the rest is dropped), never handing it to
        another voice. Piper and Kokoro are never
        asked: they can't read Vietnamese.
        """
        if lang != "vi":
            return super().synthesize_lang(text, lang, repeating, utterance)
        if not self._loaded or self._closed:
            raise speech.SpeechUnavailable("ElevenLabs isn't loaded")
        text = text.strip()
        if not text:
            return b""
        pinned = utterance.voice if utterance is not None else None
        if pinned is not None:
            voices: List[speech.VoiceSlot] = [pinned] if isinstance(pinned, speech.VoiceSlot) else []
        else:
            voices = self._vi_voices()
        deadline = self._clock() + self.timeout
        for i, voice in enumerate(voices):
            left = deadline - self._clock()
            if i > 0 and left < MIN_ATTEMPT_SECONDS:
                break                                # the time went on the first voice: say the English line
            pcm = voice.try_speak(text, repeating, left)    # the engine's budget, for every slot
            if pcm is not None:
                if utterance is not None and pinned is None:
                    utterance.voice = voice
                return pcm if voice.rate == RATE else speech.resample_mono(pcm, voice.rate, RATE)
        raise speech.SpeechUnavailable("no ElevenLabs voice can read Vietnamese right now")

    def _share_failure(self, e: _Refused) -> None:
        """
        A refusal that is about the KEY applies to the other voice too when both use the same one:
        credits and the request rate belong to the account, and a refused key is refused
        everywhere. A refused voice id or model (404 and the like) is this voice's own business.
        """
        other = self._main if self._main is not None else self._vi
        if not isinstance(other, ElevenLabsEngine) or other._api_key != self._api_key:
            return                                  # another provider's slot has its own account
        # A bare 402 (no credits code) can be a plan refusing THIS voice (a Library voice), not an
        # empty account: only a body that says credits are used up is shared.
        code = e.sig.split(":", 1)[1] if ":" in e.sig else ""
        if ((e.kind == "quota" and code in _QUOTA_CODES) or e.kind == "rate"
                or (e.kind == "config" and e.sig.startswith("401:"))):
            other._adopt(e.kind, self._until, self._cool_kind)

    def _adopt(self, kind: str, until: Optional[float], cool_kind: str) -> None:
        """Take over a cool-down the other voice just found out about (same key), without a request of our own."""
        if until is None:
            return
        if self._until is None or until > self._until:
            self._until, self._cool_kind = until, cool_kind
        self._unhealthy = kind
        log.debug(f"{self._label} paused too: it shares a key with the other voice")

    def _may_try(self) -> bool:
        until = self._until
        if until is None:
            return True
        if self._clock() < until:
            return False
        self._until = None                          # the cool-down is over: try once more
        return True

    def _fetch(self, text: str, timeout: Optional[float] = None) -> bytes:
        """One request (at most `timeout` seconds, default the engine's). Returns the audio, or raises _Refused with a reason that is safe to log."""
        self.attempts += 1
        try:
            status, body, ctype = self._http(request_url(self.voice_id), request_headers(self._api_key),
                                             request_body(text, self.model, self.voice_settings),
                                             self.timeout if timeout is None else timeout)
        except (OSError, ValueError, http.client.HTTPException) as e:
            # Only the type: a ValueError from http.client quotes the offending header value (the key).
            what = "no answer in time" if isinstance(e, TimeoutError) else f"network error ({type(e).__name__})"
            raise _Refused("transient", what) from None
        if status != 200:
            kind, code = classify_response(status, body)
            raise _Refused(kind, f"HTTP {status}" + (f", {code}" if code else ""), f"{status}:{code}")
        if not is_audio_reply(ctype):
            raise _Refused("transient", "a reply that isn't audio")
        if not self._type_logged:
            self._type_logged = True
            log.debug("ElevenLabs answered with Content-Type " + (re.sub(r"[^A-Za-z0-9/+.;= -]", "", ctype)[:60] or "(none)"))
        if len(body) > MAX_RESPONSE_BYTES:
            raise _Refused("request", "the reply was far too large", "200:toolarge")
        pcm = body[:len(body) - (len(body) % 2)]
        if not pcm:
            raise _Refused("transient", "an empty audio reply")
        return pcm

    # -- failure and recovery bookkeeping ----
    def _note_failure(self, e: _Refused, lang: str = "en") -> None:
        cooldown = COOLDOWNS[e.kind]
        if e.kind == "transient":                   # 30 s, 60 s, 120 s ... up to 10 minutes
            self._transient_streak += 1
            cooldown = min(TRANSIENT_COOLDOWN * 2 ** (self._transient_streak - 1), TRANSIENT_MAX)
        else:
            self._transient_streak = 0
        entering_pause = False
        if e.kind == "request":                     # the same 4xx twice running will keep failing
            self._request_streak = self._request_streak + 1 if e.sig == self._last_sig else 1
            self._last_sig = e.sig
            if self._request_streak >= 2:
                cooldown = REQUEST_REPEAT_COOLDOWN
                entering_pause = self._request_streak == 2
        else:
            self._request_streak, self._last_sig = 0, ""
        self._cool_kind = e.kind
        if cooldown > 0:
            self._until = FOREVER if cooldown == FOREVER else self._clock() + cooldown
        fb = self._stand_in()
        if lang == "vi" and self._main is None:     # Vietnamese is never given to the fallback engine
            fb = f"{fb} (a short English line for Vietnamese)"
        use = f"using {fb}"
        spoken_by = f"spoken by {fb}"
        if self._main is not None:                  # the own Vietnamese voice: a reply under way can't be handed over
            use = f"the rest of a reply already under way is dropped, later replies use {fb}"
            spoken_by = "dropped if the reply is already under way"
        advice = {"config": f" - check {self._names[0]}, {self._names[1]} and {self._names[2]}; {use} until Amy restarts",
                  "quota": f" - credits used up; {use} for the next hour",
                  "rate": f" - too many requests; {use} for a minute",
                  "transient": f" - {use} for the next {cooldown:.0f} seconds",
                  "request": (f" - the same error twice; {use} for {cooldown / 60:.0f} minutes"
                              if cooldown else f" - this line is {spoken_by}")}[e.kind]
        # WARNING when the situation changes. The same failure again is INFO after a long
        # cool-down (once an hour is worth a line) and DEBUG otherwise (it could be every 30 s).
        if self._unhealthy != e.kind or entering_pause:
            level = logging.WARNING
        else:
            level = logging.INFO if cooldown >= QUOTA_COOLDOWN else logging.DEBUG
        self._unhealthy = e.kind
        log.log(level, f"{self._label} refused a line ({e.why}){advice}")

    def _note_success(self, chars: int) -> None:
        self.chars_sent += chars
        self.successes += 1
        self._cool_kind = ""
        self._transient_streak, self._request_streak, self._last_sig = 0, 0, ""
        if self._unhealthy:
            self._unhealthy = ""
            log.info(f"{self._label} is working again")
        if self.successes % LOG_USAGE_EVERY == 0:
            log.info(self.status_line() if self._main is None else f"{self._label}: {self.status_line()}")

    # -- visibility ----
    def state(self) -> str:
        """'working', or why the fallback is speaking."""
        lead = f"using {self._stand_in()}" if self._main is None else "paused"
        if self.missing:
            return f"{lead}: {' and '.join(self.missing)} not set"
        until = self._until                         # read once: the speech thread may clear it meanwhile
        if until is not None:
            if until == FOREVER:
                return f"{lead} until restart (key or voice refused)"
            left = until - self._clock()
            if left > 0:
                why = "credits used up" if self._cool_kind == "quota" else "paused after an error"
                return f"{lead} for ~{max(1, round(left / 60))} more min ({why})"
        return "working"

    def vi_status(self) -> str:
        """
        Who reads Vietnamese, for /voice. Counts are per voice: the own Vietnamese voice has its
        own characters and credit estimate; the main voice's line (status_line) also counts the
        Vietnamese it reads.
        """
        vi = self._vi
        instead = ("the main voice reads it" if supports_vietnamese(self.model)
                   else f"short English line, {self.model} can't read Vietnamese")
        if self.vi_ignored:
            return f"own voice not used ({self.vi_ignored}); {instead}"
        if vi is None:
            return "no own voice set; " + instead
        line = vi.status()                           # the slot describes itself, counts included
        return line if vi.available() else f"{line} ({instead} meanwhile)"

    def status_line(self) -> str:
        rate = credit_rate(self.model)
        credits = f", about {round(self.chars_sent * rate):,} credits" if rate is not None else ""
        return (f"{self.chars_sent:,} characters sent since start{credits}; "
                f"{self.cache_hits} lines reused from the cache; {self.state()}")
