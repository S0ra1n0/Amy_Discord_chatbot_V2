import asyncio
import atexit
import collections
import concurrent.futures
import hashlib
import importlib
import importlib.util
import json
import logging
import os
import re
import struct
import subprocess
import sys
import threading
import unicodedata
import urllib.request
import warnings
from typing import Any, List, Optional, Sequence, Tuple

with warnings.catch_warnings():
    # Deprecated since 3.11 and removed in 3.13 - known, see requirements-tts.txt.
    warnings.simplefilter("ignore", DeprecationWarning)
    import audioop

from logs import log_failure

log = logging.getLogger("amy.speech")

USAGE = """
Amy's voice: turning reply text into audio for a voice call.

Pure helpers - text clean-up, the English check, sentence splitting, voice recipes, audio
framing - plus a swappable engine. Kokoro (and PyTorch) is imported only when TTS is turned on
and that engine is chosen. Piper (GPL-3.0) is never imported here at all: it runs in its own
process, `piper_worker.py`, and `PiperEngine` talks to it over a pipe. So neither the bot nor
the test suite needs either installed; `tests/test_speech.py` checks that importing this
module pulls in none of them.

One-time setup for the Kokoro voice, after `pip install -r requirements-tts.txt`:

    python speech.py download                 # model + the voices in AMY_VOICE
    python speech.py download af_bella,af_sky # extra voices, e.g. for trying blends

One-time setup for the Piper voice (TTS_ENGINE=piper), after
`pip install -r requirements-piper.txt`:

    python speech.py download-piper           # the en_GB cori voice, into piper_model/

The rules this follows are in ARCHITECTURE.md under "Speech".
"""

# Windows would flash a console window for every FFmpeg run without this.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# ---- The model ---------------------------------------------------------------------------
# Pinned to one revision and read from local files only. Left to itself, Kokoro checks Hugging
# Face on every start (measured: 8.6s online vs 7.5s offline) and follows whatever the repo's
# latest files are - so an upstream change could alter Amy's voice, or a Hugging Face outage
# could stop it loading. `python speech.py download` fetches exactly these files once.
KOKORO_REPO = "hexgrad/Kokoro-82M"
KOKORO_REVISION = "f3ff3571791e39611d31c381e3a41a3af07b4987"
MODEL_FILE = "kokoro-v1_0.pth"
CONFIG_FILE = "config.json"
MODEL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kokoro_model")

# The spaCy model Kokoro's English text handling needs. If it's missing, Kokoro runs
# `pip install` by itself at runtime; the bot checks for it first instead (see load()).
SPACY_MODEL = "en_core_web_sm"

ENGINE_RATE = 24000          # Kokoro outputs 24 kHz mono
DISCORD_RATE = 48000         # Discord takes 48 kHz stereo...
FRAME_BYTES = 3840           # ...in 20 ms frames of 16-bit samples: 960 x 2 channels x 2 bytes

# A single voice that is always downloaded: the reference the tests and the voice lab use.
DEFAULT_VOICE = "af_heart"
# PyTorch CPU threads (TTS_THREADS). Measured on this 16-thread CPU, per short sentence:
# 4 threads 1.41s / ~4 cores busy, 6 threads 1.11s / ~6, 8 threads 0.91s / ~8. Six leaves
# headroom for FFmpeg, Discord's audio thread and Ollama while staying near the 1s target.
DEFAULT_THREADS = 6
MAX_SPOKEN_CHARS = 400       # anything longer is cut at a sentence boundary
PEAK_TARGET = 0.7            # speech peak as a fraction of full scale - headroom for mixing
# How loud Amy's voice is, on top of PEAK_TARGET (VOICE_LEVEL). 0.75 since the first live
# test, where her voice drowned out the music.
DEFAULT_VOICE_LEVEL = 0.75

# ---- The Piper voice (optional engine, TTS_ENGINE=piper) -----------------------------------
# Same idea as the Kokoro model: one pinned revision, fetched once by `python speech.py
# download-piper` into piper_model/, read from local files only. The voice is "cori" (en_GB,
# female, medium quality, 22.05 kHz), trained on LibriVox public-domain recordings
# (the voice's MODEL_CARD). Both files are checked against these SHA-256 hashes.
PIPER_REPO = "rhasspy/piper-voices"
PIPER_REVISION = "5041a7a49ae5b3a0f30e6837769eb03fdbb231bd"
PIPER_VOICE_NAME = "en_GB-cori-medium"
PIPER_REPO_DIR = "en/en_GB/cori/medium"
PIPER_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "piper_model")
PIPER_MODEL = os.path.join(PIPER_DIR, PIPER_VOICE_NAME + ".onnx")
PIPER_SHA256 = {
    PIPER_VOICE_NAME + ".onnx": "1899f98e5fb8310154f3c2973f4b8a929ba7245e722b3d3a85680b833d95f10d",
    PIPER_VOICE_NAME + ".onnx.json": "e262c16d7f192f69d4edd6b4ef8a5915379e67495fcc402f1ab15eeb33da3d36",
}
# Amy's Piper voice, chosen by ear on 2026-10-28 (TTS_PLAN.md, T0.1 route 2), re-tuned
# 2026-10-29 by ear (route 3, then route 5: sample 11): a little slower (1.07), steadier and
# calmer (low noise), +1.5 semitones with the formants kept, and a mid presence lift instead of
# the old dulling EQ. noise_scale / noise_w are how much random variation the model adds to
# the sound and to the rhythm; lower = steadier. They stay fixed.
DEFAULT_PIPER_LENGTH = 1.07          # length_scale: above 1 = slower
DEFAULT_PIPER_PITCH = 1.5            # semitones; 0 = leave the pitch alone (no rubberband step)
PIPER_NOISE_SCALE = 0.25
PIPER_NOISE_W = 0.25
PIPER_FFMPEG_TIMEOUT = 20.0          # seconds, for one sentence through the filter chain
# Piper runs in its own process (piper_worker.py): piper-tts is GPL-3.0 and Amy is MIT, so
# Amy's process never imports it. The timings below are generous bounds, not expectations
# (loading takes ~1s, a sentence ~0.15s); a worker that blows one is killed and replaced.
PIPER_WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "piper_worker.py")
PIPER_STARTUP_TIMEOUT = 60.0         # seconds for the worker to load the voice and say "ready"
PIPER_REQUEST_TIMEOUT = 30.0         # seconds for one sentence's reply
PIPER_CLOSE_WAIT = 3.0               # seconds a worker gets to exit after its stdin closes
PIPER_STDERR_LINES = 40              # how much of the worker's stderr is kept for error messages
PIPER_MAX_FRAME = 64 * 1024 * 1024   # a reply claiming more than this is a broken worker


# ---- Text clean-up -------------------------------------------------------------------------
_CODE_BLOCK = re.compile(r"```.*?(```|$)", re.S)
_INLINE_CODE = re.compile(r"`([^`\n]*)`")
_MD_LINK = re.compile(r"\[([^\]\n]+)\]\((?:https?://|www\.)[^)\s]+\)")
_URL = re.compile(r"(?:https?://|www\.)\S+")
_DISCORD_TOKEN = re.compile(r"<(?:@[!&]?\d+|#\d+|a?:\w+:\d+|t:\d+(?::\w)?)>")
_MASS_PING = re.compile(r"@(?:everyone|here)\b")
_LONG_NUMBER = re.compile(r"\b\d{15,}\b")             # Discord IDs, never worth reading out
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.M)
_QUOTE = re.compile(r"^\s*>+\s?", re.M)
_BULLET = re.compile(r"^\s*(?:[-*+\u2022]|\d+[.)])\s+", re.M)
_MARKERS = re.compile(r"\*\*|__|~~|\|\|")
_EMPHASIS = re.compile(r"(?<!\w)[*_](\S(?:[^*_\n]*\S)?)[*_](?!\w)")
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002300-\U000023FF"
    "\U00002B00-\U00002BFF\U0001F1E6-\U0001F1FF\u200d\ufe0f\u20e3]+")
_SENTENCE_END = re.compile(r"[.!?\u2026:;,]$")

CODE_PLACEHOLDER = "I've put the code in the chat."


def clean_for_speech(text: str, max_chars: int = MAX_SPOKEN_CHARS) -> str:
    """
    Turn a chat reply into something worth saying out loud. Pure.

    Markdown goes, links become "a link", code blocks become one short line, emoji and
    Discord's <@id>/<#id>/<:emoji:id> tokens disappear, and @everyone/@here are never
    spoken. Each line becomes its own sentence, so a bulleted list reads as a list. The
    result is capped at `max_chars`, cut at a sentence boundary where one is near.
    """
    t = _CODE_BLOCK.sub(" " + CODE_PLACEHOLDER + "\n", text)
    t = _INLINE_CODE.sub(r"\1", t)
    t = _MD_LINK.sub(r"\1", t)
    t = _URL.sub("a link", t)
    t = _DISCORD_TOKEN.sub("", t)
    t = _MASS_PING.sub("", t)
    t = _LONG_NUMBER.sub("", t)
    t = _HEADING.sub("", t)
    t = _QUOTE.sub("", t)
    t = _BULLET.sub("", t)
    t = _MARKERS.sub("", t)
    t = _EMPHASIS.sub(r"\1", t)
    t = _EMOJI.sub("", t)

    sentences = []
    for line in t.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        if not _SENTENCE_END.search(line):
            line += "."
        sentences.append(line)
    t = " ".join(sentences)
    t = re.sub(r"\s+([.!?,;:])", r"\1", t)            # "word ." -> "word."
    t = re.sub(r"(?<!\.)\.\.(?!\.)", ".", t)           # a doubled full stop, not an ellipsis
    return _cap(t.strip(), max_chars)


def _cap(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    head = text[:max_chars]
    cut = max(head.rfind(". "), head.rfind("! "), head.rfind("? "))
    if cut >= max_chars * 0.4:                         # a sentence end not too far back
        return head[:cut + 1]
    space = head.rfind(" ")
    return (head[:space] if space > 0 else head).rstrip(",;: ") + "\u2026"


# ---- English check -------------------------------------------------------------------------
# Kokoro is set up for English only (D6). A reply is treated as English unless more than this
# share of its words contain letters outside basic ASCII - Vietnamese marks nearly every word
# (most of a sentence), while English with a borrowed word like "pho" or "cafe" spelt with
# accents stays far below it. Non-Latin scripts count as non-ASCII letters too.
MAX_FOREIGN_WORD_SHARE = 0.25
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def is_english(text: str) -> bool:
    """Whether Kokoro's English voice can sensibly read `text`. Pure."""
    words = _WORD.findall(unicodedata.normalize("NFC", text))   # NFD accents would split words and pass
    if not words:
        return True                                    # numbers and punctuation read fine
    foreign = sum(1 for w in words if any(ord(c) > 127 for c in w))
    return foreign / len(words) <= MAX_FOREIGN_WORD_SHARE


# is_english answers "can the English voice read it", so unaccented Vietnamese ("ban la ai"),
# Indonesian and a bare emoji all pass. Asking the MODEL for English needs positive evidence: one
# of these common English words. Left out on purpose because they are also unaccented Vietnamese
# words: the to do a an in on it can my me he be not at (thể tô do à ăn in ổn ít cần mỹ mẹ hè bé
# nốt át). A message with none of them simply gets no note.
_EN_FUNCTION_WORDS = frozenset({
    "what", "who", "why", "how", "where", "when", "which", "is", "are", "was", "were", "does",
    "did", "will", "would", "could", "should", "have", "has", "you", "your", "i", "this", "that",
    "these", "those", "of", "and", "for", "with", "from", "about", "they", "we", "she", "her",
    "his", "there", "here", "please", "tell", "give", "just", "yes", "hello", "thanks", "thank"})


def looks_english(text: str) -> bool:
    """English by positive evidence: readable as English AND has a common English word. Pure."""
    words = _WORD.findall(unicodedata.normalize("NFC", text))
    return is_english(text) and any(w.lower() in _EN_FUNCTION_WORDS for w in words)


# ---- Vietnamese check ----------------------------------------------------------------------
# Vietnamese is told apart mainly by its letters. A text is Vietnamese when it has at
# least one DECISIVE word (below), at least MIN_VI_STRONG_SHARE of its words carry a decisive or
# supporting mark, AND at least MIN_VI_MARKED_SHARE carry any mark: ordinary Vietnamese is about half
# strong, while an English sentence with a borrowed "Pho" or a food name ("bánh mì") stays far below
# it. OR (short replies with no decisive letter) the second signal further down. Unaccented
# Vietnamese ("toi thich nghe nhac") can't be told from other languages: not Vietnamese.
MIN_VI_STRONG_SHARE = 0.2
MIN_VI_MARKED_SHARE = 0.3
# DECISIVE marks: o-horn, u-horn and the toned letters of Latin Extended Additional U+1EA0-1EF9,
# except e/o with a dot below (U+1EB8-1EB9, U+1ECC-1ECD), which Yoruba uses too. Without at least one
# decisive word a text is never Vietnamese: d-bar and a-breve alone (Croatian, Romanian) and the
# Yoruba dot-below letters don't decide. SUPPORTING marks only add to the share once one decisive
# word exists. WEAK marks are shared with French, Spanish, Portuguese, Italian.
_VI_DECISIVE = re.compile("[ƠơƯưẠ-ặẺ-ịỎ-ỹ]")
_VI_SUPPORT = re.compile("[đĐăĂẸẹỌọ]")
_VI_WEAK = re.compile("[àáâãèéêìíòóôõ"
                      "ùúýÀÁÂÃÈÉÊÌÍ"
                      "ÒÓÔÕÙÚÝĩũĨŨ]")


# SECOND signal, for short replies that have no decisive letter ("Xin chào.", "Không có gì.", "Có."):
# a small set of very common Vietnamese words, matched as whole words after NFC and lowercasing,
# WITH their diacritics (the unaccented forms don't count: unaccented Vietnamese stays out of scope).
# A short reply is Vietnamese when ALL of these hold: it has one of these words; it has a letter
# with a Vietnamese mark (non-ASCII - the next rule makes every non-ASCII letter Vietnamese-capable);
# it has no letter Vietnamese never uses (ș ț ł ž š č ć ř ñ ç ß ü î ... and every non-Latin script);
# and at least MIN_VI_SHORT_SHARE of its words are Vietnamese-looking (a function word or a word with
# a Vietnamese letter). The share gate keeps "Chào means hello." and "Say có to everyone" English: a
# lone Vietnamese word in an English sentence never flips it. (We gate on the share rather than on
# is_english: its 25% threshold would still let "Chào means hello." through.)
# Pruned from the candidates because other languages use them: là (French, Italian), and ones that
# the decisive rule already covers: được ạ bạn những với sẽ. "bài" is also a pinyin syllable (bài),
# so "Mẹ học bài." is carried by "học" (no c in Yoruba or pinyin). "ngon" is the one ASCII entry
# ("Bánh mì ngon."): it only counts together with an accented word.
MIN_VI_SHORT_SHARE = 0.5
_VI_FUNCTION_WORDS = frozenset({
    "không", "có", "gì", "tôi", "mình", "đâu", "quá", "này", "đó", "rồi", "vâng", "chào",
    "nhé", "của", "cũng", "đã", "đang", "học", "ngon"})
_VI_LETTERS = frozenset(
    "àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ")


def _vietnam_letter(c: str) -> bool:
    return c.lower() in _VI_LETTERS


def _is_short_vietnamese(nfc: str, words: List[str]) -> bool:
    """The second signal (see above). `nfc` is the NFC text, `words` its words. Pure."""
    for c in nfc:                                        # a letter Vietnamese never uses: not Vietnamese
        if c.isalpha() and ord(c) > 127 and not _vietnam_letter(c):
            return False
    if not any(w.lower() in _VI_FUNCTION_WORDS for w in words):
        return False
    if not any(_vietnam_letter(c) for c in nfc):         # no Vietnamese mark at all ("ngon" alone)
        return False
    looks = sum(1 for w in words if w.lower() in _VI_FUNCTION_WORDS or any(_vietnam_letter(c) for c in w))
    return looks / len(words) >= MIN_VI_SHORT_SHARE


def is_vietnamese(text: str) -> bool:
    """Whether `text` is Vietnamese by its letter marks, or short Vietnamese by its function words (see above). NFC first. Pure."""
    nfc = unicodedata.normalize("NFC", text)
    words = _WORD.findall(nfc)
    if not words:
        return False
    decisive = sum(1 for w in words if _VI_DECISIVE.search(w))
    strong = decisive + sum(1 for w in words if not _VI_DECISIVE.search(w) and _VI_SUPPORT.search(w))
    marked = strong + sum(1 for w in words if not (_VI_DECISIVE.search(w) or _VI_SUPPORT.search(w))
                          and _VI_WEAK.search(w))
    if (decisive > 0 and strong / len(words) >= MIN_VI_STRONG_SHARE
            and marked / len(words) >= MIN_VI_MARKED_SHARE):
        return True
    return _is_short_vietnamese(nfc, words)


# ---- Sentence splitting ---------------------------------------------------------------------
_SPLIT = re.compile(r"(?<=[.!?\u2026])\s+")
_ABBREVIATIONS = ("mr.", "mrs.", "ms.", "dr.", "st.", "vs.", "e.g.", "i.e.", "jr.", "sr.",
                  "no.", "prof.", "approx.", "feat.", "ft.")
MIN_SENTENCE_CHARS = 12      # shorter pieces join the next, so speech isn't choppy


def split_sentences(text: str) -> List[str]:
    """
    Split cleaned text into sentences to synthesise one at a time, so Amy starts speaking
    after the first instead of waiting for the whole reply. Pure.

    Splits only where punctuation is followed by a space, so "3.14" stays whole. Pieces
    ending in a common abbreviation ("Dr.") or shorter than MIN_SENTENCE_CHARS join the next.
    """
    pieces = [p.strip() for p in _SPLIT.split(text.strip()) if p.strip()]
    out: List[str] = []
    carry = ""
    for piece in pieces:
        current = (carry + " " + piece).strip() if carry else piece
        # An opening bracket stays attached to the word: "(feat." must still count as "feat."
        last_word = current.rsplit(" ", 1)[-1].lower().lstrip("([{\"'")
        if last_word in _ABBREVIATIONS or len(current) < MIN_SENTENCE_CHARS:
            carry = current
            continue
        out.append(current)
        carry = ""
    if carry:
        if out and len(carry) < MIN_SENTENCE_CHARS:
            out[-1] = out[-1] + " " + carry
        else:
            out.append(carry)
    return out


# ---- Voice recipes --------------------------------------------------------------------------
# AMY_VOICE is one Kokoro voice ("af_heart") or a weighted blend ("af_heart:0.6,af_bella:0.4").
# Only English voices fit the English pipeline: American (a) or British (b), female or male.
_VOICE_NAME = re.compile(r"^[ab][fm]_[a-z]+$")
MAX_BLEND_VOICES = 5
Recipe = List[Tuple[str, float]]

# Amy's voice, chosen by ear in the voice lab on 2026-10-04 (Phase 1E): three rounds, from all
# 15 English female voices to a shortlist (heart, bella, isabella) to this blend of the two
# top-graded ones (A and A-), with no accent mismatch. Used when AMY_VOICE is unset or invalid.
DEFAULT_RECIPE: Recipe = [("af_heart", 0.4), ("af_bella", 0.6)]
DEFAULT_SPEED = 1.05
DEFAULT_RECIPE_NAME = "Amy's default voice (af_heart 40% + af_bella 60%)"


def parse_voice_recipe(raw: Optional[str]) -> Tuple[Recipe, Optional[str]]:
    """
    Read AMY_VOICE. Returns (recipe, problem) like config.parse_*: weights normalised to add
    up to 1; anything malformed falls back to the default voice and says why.
    """
    default: Recipe = list(DEFAULT_RECIPE)
    if raw is None or not raw.strip():
        return default, None
    recipe: Recipe = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        name, _, weight_text = part.partition(":")
        name = name.strip().lower()
        if not _VOICE_NAME.match(name):
            return default, (f"AMY_VOICE: voice {len(recipe) + 1} isn't an English Kokoro voice name "
                             f"(like af_heart or bf_lily); using {DEFAULT_RECIPE_NAME}.")
        try:
            weight = float(weight_text) if weight_text.strip() else 1.0
        except ValueError:
            return default, f"AMY_VOICE: the weight of voice {len(recipe) + 1} isn't a number; using {DEFAULT_RECIPE_NAME}."
        if not weight > 0:
            return default, f"AMY_VOICE: weights must be above 0; using {DEFAULT_RECIPE_NAME}."
        if any(n == name for n, _ in recipe):
            return default, f"AMY_VOICE: {name} is listed twice; using {DEFAULT_RECIPE_NAME}."
        recipe.append((name, weight))
    if not recipe:
        return default, None
    if len(recipe) > MAX_BLEND_VOICES:
        return default, (f"AMY_VOICE: at most {MAX_BLEND_VOICES} voices in a blend; "
                         f"using {DEFAULT_RECIPE_NAME}.")
    total = sum(w for _, w in recipe)
    return [(n, w / total) for n, w in recipe], None


def format_recipe(recipe: Recipe) -> str:
    """'af_heart' or 'af_heart 60% + af_bella 40%', for /voice and the log."""
    if len(recipe) == 1:
        return recipe[0][0]
    return " + ".join(f"{n} {round(w * 100)}%" for n, w in recipe)


# ---- Choosing and describing the engine -----------------------------------------------------
ENGINES = ("kokoro", "piper", "elevenlabs")


def parse_engine(raw: Optional[str]) -> Tuple[str, Optional[str]]:
    """Read TTS_ENGINE. Returns (engine, problem) like config.parse_*; unknown -> kokoro."""
    if raw is None or not raw.strip():
        return "kokoro", None
    word = raw.strip().lower()
    if word in ENGINES:
        return word, None
    return "kokoro", f"TTS_ENGINE isn't one of {', '.join(ENGINES)}; using kokoro."


def resolve_piper_path(raw: Optional[str]) -> str:
    """PIPER_VOICE -> the .onnx path. Blank = the downloaded cori voice; relative = from the project."""
    if raw is None or not raw.strip():
        return PIPER_MODEL
    path = os.path.expanduser(raw.strip())
    if not os.path.isabs(path):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), path)
    return os.path.normpath(path)


def parse_piper_voice(raw: Optional[str]) -> Tuple[str, Optional[str]]:
    if raw is None or not raw.strip() or raw.strip().lower().endswith(".onnx"):
        return resolve_piper_path(raw), None
    return PIPER_MODEL, f"PIPER_VOICE isn't a .onnx file; using {PIPER_VOICE_NAME}."


def format_piper(model_path: str, length: float, pitch: float, soft: bool) -> str:
    """'Piper en_GB-cori-medium (length 1.05, pitch unchanged, voice EQ on)', for /voice and the log."""
    name = os.path.basename(model_path)
    if name.endswith(".onnx"):
        name = name[:-5]
    pitch_text = f"pitch {pitch:+.1f} st" if pitch else "pitch unchanged"
    return f"Piper {name} (length {length:.2f}, {pitch_text}, voice EQ {'on' if soft else 'off'})"


# ---- Piper: text fixes and the audio filter chain ---------------------------------------------
# Piper reads text through espeak-ng, which says some things the way a dictionary would rather
# than the way a song list does. These fixes come from listening to a round of test lines
# (TTS_PLAN.md, T0.1 route 2, round 4). They run only for Piper, inside PiperEngine.synthesize:
# Kokoro has its own text handling and was tuned without them.
#
# Names espeak gets wrong, as respellings it reads right. A respelling (not a raw `[[ ipa ]]`
# block) on purpose: Piper drops the full stop after a raw block and glues the next sentence on,
# and even turns "!" into the word "exclamation". Keys are lower case; accented and plain
# spellings are separate keys because song titles often lose the accents. To add a name, check
# how espeak reads the respelling (voice.phonemize) before trusting it.
PIPER_NAMES = {
    "sade": "Shah-day",
    "måneskin": "Mawneskin",
    "maneskin": "Mawneskin",
    "einaudi": "Eye-now-dee",
    "beyoncé": "Bee-yon-say",
    "beyonce": "Bee-yon-say",
    "dua lipa": "Dooah Leepah",
}
_PIPER_NAME_RE = re.compile(
    r"(?<!\w)(" + "|".join(re.escape(k).replace(r"\ ", r"\s+")
                           for k in sorted(PIPER_NAMES, key=len, reverse=True)) + r")(?!\w)",
    re.I)
_RAW_PHONEMES = re.compile(r"[\[\]]")
# "feat. Name" / "ft. Name": a capital or digit follows, and what comes before is a comma,
# bracket or dash, or a capitalised word (a title or name) - so the noun in "What a feat. Next
# up..." and "6 ft. tall" stay as they are. The full stop is swallowed so it can't end the
# sentence.
_FEATURING = re.compile(r"(?<![\w.])(?<!\d )(?<!\d)(?i:feat|ft)\.?(?=\s+[A-Z0-9])")


def _featuring(m: "re.Match[str]") -> str:
    before = m.string[:m.start()].rstrip()
    if not before or before[-1] in ",([-–—&":
        return "featuring"
    return "featuring" if before.split()[-1][:1].isupper() else m.group(0)
_HASH_NUMBER = re.compile(r"(?<![\w&])#(\d+)\b")
_DURATION_UNIT = re.compile(r"(?<!\w)(\d+(?:\.\d+)?)\s*(mins?|secs?)\b", re.I)
_ZERO_MINUTES = re.compile(r"(?<![\d:.])(\d{1,2}):0([1-9])(?![\d:])")


def _duration(m: "re.Match[str]") -> str:
    unit = "minute" if m.group(2).lower().startswith("min") else "second"
    return f"{m.group(1)} {unit}" + ("" if m.group(1) == "1" else "s")


def piper_text(text: str) -> str:
    """
    Fix what espeak-ng mispronounces in song-list text before Piper reads it. Pure.

    "feat." and "ft." become "featuring" (and no longer end the sentence), "#3" becomes
    "number 3", "2 min" / "30 secs" become minutes / seconds, "1:05" becomes "1 oh 5" ("2:30"
    is read fine as it is), and the names in PIPER_NAMES are respelt. Words are matched whole
    and case-insensitively, so nothing inside another word changes. `[[` and `]]` are removed:
    Piper treats text between them as raw phonemes, which chat text must not be able to do.
    Every `[` and `]` is removed (not just the pairs): removing pairs in one pass lets "[]][x][[]"
    collapse into a fresh "[[x]]".
    """
    t = _RAW_PHONEMES.sub("", text)
    t = _FEATURING.sub(_featuring, t)
    t = _HASH_NUMBER.sub(r"number \1", t)
    t = _DURATION_UNIT.sub(_duration, t)
    t = _ZERO_MINUTES.sub(r"\1 oh \2", t)
    t = _PIPER_NAME_RE.sub(
        lambda m: PIPER_NAMES.get(re.sub(r"\s+", " ", m.group(1).lower()), m.group(0)), t)
    return re.sub(r"\s+", " ", t).strip()


# The pieces of the chain (route 5, sample 11). Pitch quality "quality", a short window and crisp
# transients keep consonants clear after the shift; formant=preserved keeps the voice's "body".
RUBBERBAND_OPTIONS = (":formant=preserved:pitchq=quality:transients=crisp:window=short"
                      ":smoothing=off:channels=together")
VOICE_EQ = "equalizer=f=1000:t=q:w=0.9:g=2.5"
DEESSER = "deesser=i=0.3:m=0.5:f=0.5:s=o"


def piper_filter_chain(pitch_semitones: float, soft: bool, has_rubberband: bool) -> Optional[str]:
    """
    The FFmpeg -af chain applied to Piper's audio, or None when there is nothing to do. Pure.

    Pitch: rubberband shifts it by `pitch_semitones` and keeps the formants (the vocal-tract
    "body"), so she sounds higher, not smaller; its quality options (short window, crisp
    transients, no smoothing) keep consonants clear. Needs an FFmpeg built with rubberband;
    without it the pitch step is dropped. `soft` is the voice-EQ switch (PIPER_SOFT): +2.5 dB
    around 1 kHz brings the voice forward, and a light de-esser keeps the "s" sounds in check.
    Order: pitch, then EQ, then de-esser.
    """
    parts: List[str] = []
    if pitch_semitones and has_rubberband:
        parts.append(f"rubberband=pitch={2 ** (pitch_semitones / 12):.6f}" + RUBBERBAND_OPTIONS)
    if soft:
        parts.append(VOICE_EQ)
        parts.append(DEESSER)
    return ",".join(parts) if parts else None


_FILTER_LINE = re.compile(r"^\s*[A-Z.]{2,3}\s+(\S+)\s+\S+->\S+", re.M)
VOICE_EQ_FILTERS = ("equalizer", "deesser")


def parse_ffmpeg_filters(listing: str) -> set:
    """The filter names in `ffmpeg -filters` output. Pure."""
    return set(_FILTER_LINE.findall(listing))


# ---- Audio -----------------------------------------------------------------------------------
def normalise_peak(pcm16: bytes, target: float = PEAK_TARGET) -> bytes:
    """
    Scale 16-bit audio so its loudest sample sits at `target` of full scale. Pure.

    Mixing adds the voice to the (lowered) music, and audioop.add saturates - a voice that
    peaks at full scale would clip. A fixed peak also keeps every sentence at one loudness.
    Near-silence isn't boosted more than 4x, so it can't be turned into loud noise.
    """
    if not pcm16:
        return pcm16
    peak = audioop.max(pcm16, 2)
    if peak == 0:
        return pcm16
    factor = min(target * 32767 / peak, 4.0)
    return audioop.mul(pcm16, 2, factor)


def resample_mono(pcm16: bytes, src_rate: int, dst_rate: int) -> bytes:
    """16-bit mono audio from `src_rate` to `dst_rate`. Pure. Used when one engine stands in for another."""
    if not pcm16 or src_rate == dst_rate:
        return pcm16
    out, _ = audioop.ratecv(pcm16, 2, 1, src_rate, dst_rate, None)
    return out


def to_discord_frames(pcm16_mono: bytes, rate: int = ENGINE_RATE) -> List[bytes]:
    """
    Engine audio (16-bit mono at `rate`) -> 20 ms frames of 48 kHz stereo, ready to send.
    Pure. The last frame is padded with silence so every frame is exactly FRAME_BYTES.
    """
    if not pcm16_mono:
        return []
    if rate != DISCORD_RATE:
        pcm16_mono, _ = audioop.ratecv(pcm16_mono, 2, 1, rate, DISCORD_RATE, None)
    stereo = audioop.tostereo(pcm16_mono, 2, 1, 1)
    if len(stereo) % FRAME_BYTES:
        stereo += b"\x00" * (FRAME_BYTES - len(stereo) % FRAME_BYTES)
    return [stereo[i:i + FRAME_BYTES] for i in range(0, len(stereo), FRAME_BYTES)]


# ---- Engines ---------------------------------------------------------------------------------
class SpeechUnavailable(RuntimeError):
    """The engine can't run here; the message says how to fix it."""


def missing_model_files(model_dir: str, voices: Sequence[str]) -> List[str]:
    """The files `python speech.py download` still needs to fetch, as repo-relative paths."""
    needed = [CONFIG_FILE, MODEL_FILE] + [f"voices/{v}.pt" for v in voices]
    return [f for f in needed if not os.path.isfile(os.path.join(model_dir, f))]


class Utterance:
    """
    One spoken reply in a language other than English, shared by all its sentences. The engine
    records the voice that read the first sentence in `voice` and sticks to it for the rest: the
    reply ends at the first later failure (the remaining sentences are dropped), never handed to
    another voice (one reply, one voice). `warned` makes the
    sentence-failure warning once per utterance.
    """

    def __init__(self, lang: str) -> None:
        self.lang = lang
        self.voice: Optional[object] = None
        self.warned = False


class VoiceSlot:
    """
    A voice for ONE language that an engine hands those lines to (today Vietnamese, in
    ElevenLabsEngine). The routing - the detector, one language per utterance, the short English
    line when nothing can read it - only ever talks to this interface, so another provider (a
    different TTS service, or a local voice) can fill the slot without touching it. Contract:
    `try_speak` returns 16-bit mono PCM at the slot's `rate` (the engine resamples it), or None
    when it can't right now; it never raises for an ordinary failure and never falls back to
    another voice. `available` is a cheap, non-blocking "worth asking now?" (not in
    a cool-down, configured); `status` is one short line for /voice; `close` releases resources.
    """
    rate = 24000

    def available(self) -> bool:
        raise NotImplementedError

    def try_speak(self, text: str, repeating: bool = False,
                  timeout: Optional[float] = None) -> Optional[bytes]:
        """`timeout`: seconds this attempt may take at most (the engine's budget for the sentence), or None."""
        raise NotImplementedError

    def status(self) -> str:
        raise NotImplementedError

    def close(self) -> None:
        """Release whatever the slot holds. Safe to call twice."""


class SpeechEngine:
    """Text in, 16-bit mono audio out. Both methods block; Speaker runs them on its worker."""
    name = "engine"
    rate = ENGINE_RATE

    def load(self) -> None:
        raise NotImplementedError

    def synthesize(self, text: str) -> bytes:
        raise NotImplementedError

    def synthesize_repeating(self, text: str) -> bytes:
        """
        For Amy's own fixed lines (confirmations, "Up next", hello, goodbye), which come back
        again and again. Same as `synthesize` unless an engine keeps a replay cache (ElevenLabs).
        """
        return self.synthesize(text)

    def speaks(self, lang: str) -> bool:
        """Whether this engine can read `lang` ("en", "vi") right now. Local voices: English only."""
        return lang == "en"

    def synthesize_lang(self, text: str, lang: str, repeating: bool = False,
                        utterance: Optional[Utterance] = None) -> bytes:
        """
        `text` in language `lang`, chosen once per utterance by the caller. English goes the usual
        way; a language the engine can't read raises SpeechUnavailable, so that text is never
        handed to a voice that would mangle it (Piper and Kokoro can't read Vietnamese).
        `utterance` is shared by the sentences of one reply (see Utterance).
        """
        if lang != "en":
            raise SpeechUnavailable(f"{self.name} can't speak {lang}")
        return self.synthesize_repeating(text) if repeating else self.synthesize(text)

    def close(self) -> None:
        """Release whatever the engine holds (a worker process). Safe to call twice."""


class KokoroEngine(SpeechEngine):
    """Kokoro on the CPU, from the pinned local files only."""
    name = "Kokoro"

    def __init__(self, recipe: Recipe, speed: float = 1.0, threads: int = DEFAULT_THREADS,
                 model_dir: str = MODEL_DIR) -> None:
        self.recipe = recipe
        self.speed = speed
        self.threads = threads
        self.model_dir = model_dir
        self._pipeline: Any = None
        self._voice: Any = None
        self._np: Any = None
        self._torch: Any = None

    def load(self) -> None:
        missing = missing_model_files(self.model_dir, [n for n, _ in self.recipe])
        if missing:
            raise SpeechUnavailable(
                f"Kokoro's files aren't downloaded ({', '.join(missing[:3])}"
                f"{'...' if len(missing) > 3 else ''}). Run: python speech.py download")
        if importlib.util.find_spec("kokoro") is None:
            raise SpeechUnavailable("Kokoro isn't installed. Run: pip install -r requirements-tts.txt")
        # Checked before Kokoro loads it: a missing spaCy model makes Kokoro pip-install one
        # at runtime, which the bot must never do.
        if importlib.util.find_spec(SPACY_MODEL) is None:
            raise SpeechUnavailable(f"spaCy's {SPACY_MODEL} isn't installed. "
                                    "Run: pip install -r requirements-tts.txt")
        # Everything comes from local paths below; this makes sure nothing else reaches out.
        os.environ["HF_HUB_OFFLINE"] = "1"
        torch = importlib.import_module("torch")
        kokoro = importlib.import_module("kokoro")
        self._np = importlib.import_module("numpy")
        torch.set_num_threads(self.threads)

        model = kokoro.KModel(repo_id=KOKORO_REPO,
                              config=os.path.join(self.model_dir, CONFIG_FILE),
                              model=os.path.join(self.model_dir, MODEL_FILE)).to("cpu").eval()
        self._pipeline = kokoro.KPipeline(lang_code="a", repo_id=KOKORO_REPO, model=model)
        self._torch = torch
        self.set_recipe(self.recipe)
        self.synthesize("Ready.")       # the first call is slow; pay it here, not mid-call

    def set_recipe(self, recipe: Recipe) -> None:
        """
        Switch voice without reloading the model (~0.1s instead of ~9s). Used by the voice lab
        to compare blends; the files must already be downloaded.

        A weighted blend, computed here: Kokoro's own "a,b" syntax only takes equal weights.
        Each voice is a 510 x 256 block of numbers, so a blend is simply the weighted sum.
        """
        missing = missing_model_files(self.model_dir, [n for n, _ in recipe])
        if missing:
            raise SpeechUnavailable(f"Not downloaded: {', '.join(missing)}. "
                                    f"Run: python speech.py download {','.join(n for n, _ in recipe)}")
        torch = self._torch
        packs = [torch.load(os.path.join(self.model_dir, "voices", f"{n}.pt"),
                            weights_only=True) * w for n, w in recipe]
        self._voice = torch.stack(packs).sum(dim=0)
        self.recipe = recipe

    def synthesize(self, text: str) -> bytes:
        if self._pipeline is None:
            raise SpeechUnavailable("Kokoro isn't loaded")
        np = self._np
        chunks = []
        for result in self._pipeline(text, voice=self._voice, speed=self.speed):
            audio = result.audio
            if audio is not None:
                chunks.append(audio.numpy() if hasattr(audio, "numpy") else audio)
        if not chunks:
            return b""
        samples = np.clip(np.concatenate(chunks), -1.0, 1.0)
        return (samples * 32767).astype("<i2").tobytes()


def piper_install_problem(model_path: str) -> Optional[str]:
    """Why Piper can't start here, from cheap checks only (nothing is started or imported); None if it looks fine."""
    if missing_piper_files(model_path):
        return "the voice files aren't there - run: python speech.py download-piper"
    if importlib.util.find_spec("piper") is None or importlib.util.find_spec("onnxruntime") is None:
        return "Piper isn't installed - run: pip install -r requirements-piper.txt"
    return None


def kokoro_install_problem(recipe: Recipe, model_dir: str = MODEL_DIR) -> Optional[str]:
    """Why Kokoro can't start here, from cheap checks only; None if it looks fine."""
    if missing_model_files(model_dir, [n for n, _ in recipe]):
        return "the voice files aren't downloaded - run: python speech.py download"
    if importlib.util.find_spec("kokoro") is None:
        return "Kokoro isn't installed - run: pip install -r requirements-tts.txt"
    return None


def missing_piper_files(model_path: str) -> List[str]:
    """The Piper voice files (.onnx and its .json) that don't exist yet."""
    return [p for p in (model_path, model_path + ".json") if not os.path.isfile(p)]


class _WorkerGone(Exception):
    """The Piper worker died, hung or spoke nonsense; the reason is the message."""


# Names that look like secrets. The worker only needs PATH and the system folders, so it gets a
# copy of Amy's environment without these (DISCORD_TOKEN is the one that exists today).
_SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|API_?KEY|PRIVATE_?KEY", re.I)


def piper_worker_env(environ: Any) -> dict:
    """The environment for the Piper worker: a copy of `environ` minus secret-looking names. Pure."""
    return {k: v for k, v in environ.items() if not _SECRET_NAME.search(k)}


class _KillOnCloseJob:
    """
    A Windows Job Object that kills every process in it when its last handle closes. Amy holds
    the only handle, so when her process dies for any reason (even a hard kill) Windows kills
    the Piper worker too - also when the worker is stuck mid-sentence and would never notice its
    stdin closing. Raises OSError if the job can't be made or a process can't be added (Windows
    before 8 can't nest jobs); the caller then falls back to the stdin-EOF rule.
    """

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("job objects are Windows only")
        import ctypes
        from ctypes import wintypes

        class _Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class _IoCounters(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class _Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", _Basic), ("IoInfo", _IoCounters),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        self._k32 = k32
        handle = k32.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = _Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            error = ctypes.WinError(ctypes.get_last_error())
            k32.CloseHandle(handle)
            raise error
        self._handle: Optional[int] = handle

    def add(self, proc: "subprocess.Popen[bytes]") -> None:
        import ctypes
        if self._handle is None:
            raise OSError("the job is closed")
        if not self._k32.AssignProcessToJobObject(self._handle, int(getattr(proc, "_handle"))):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        """Close the handle - which kills whatever is still in the job."""
        handle, self._handle = self._handle, None
        if handle is not None:
            self._k32.CloseHandle(handle)


class _PiperWorker:
    """One running piper_worker.py: the process, its pipes, and the tail of its stderr."""

    def __init__(self, cmd: List[str], env: Optional[dict] = None) -> None:
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, creationflags=_NO_WINDOW, env=env)
        assert self.proc.stdin and self.proc.stdout and self.proc.stderr
        self.stdin, self.stdout = self.proc.stdin, self.proc.stdout
        self._tail: "collections.deque[str]" = collections.deque(maxlen=PIPER_STDERR_LINES)
        # Always drained: a chatty worker must never fill the pipe and block itself.
        self._drain = threading.Thread(target=self._drain_stderr, args=(self.proc.stderr,),
                                       name="piper-stderr", daemon=True)
        self._drain.start()

    def _drain_stderr(self, pipe: Any) -> None:
        try:
            for raw in pipe:
                self._tail.append(raw.decode("utf-8", "replace").rstrip())
        except (OSError, ValueError):
            pass                # the pipe was closed under us: the worker is being cleaned up

    def stderr_tail(self, lines: int = 8) -> str:
        self._drain.join(1.0)   # the process is gone by now; let the reader finish its last lines
        return " | ".join(l for l in list(self._tail)[-lines:] if l)[-600:]

    def read_exact(self, n: int) -> bytes:
        """Exactly n bytes from the worker, or _WorkerGone if its output ends first."""
        data = self.stdout.read(n) if n else b""
        if len(data) != n:
            raise _WorkerGone("it stopped answering (its output ended)")
        return data

    def kill(self) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass

    def dispose(self) -> None:
        """Make sure the process is dead and every pipe is closed. Safe to call twice."""
        self.kill()
        try:
            self.proc.wait(PIPER_CLOSE_WAIT)
        except subprocess.TimeoutExpired:
            log.warning("Piper: the worker process wouldn't die")
        for pipe in (self.stdin, self.stdout, self.proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except (OSError, ValueError):
                pass


class _Watchdog:
    """Kills a worker if the `with` block (a blocking pipe read) takes longer than `seconds`."""

    def __init__(self, worker: _PiperWorker, seconds: float) -> None:
        self.fired = False
        self._worker = worker
        self._timer = threading.Timer(seconds, self._fire)
        self._timer.daemon = True

    def _fire(self) -> None:
        self.fired = True
        self._worker.kill()

    def __enter__(self) -> "_Watchdog":
        self._timer.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._timer.cancel()


class PiperEngine(SpeechEngine):
    """
    Piper (a small ONNX voice, GPL-3.0 package, optional) on the CPU, from local files only.

    Piper runs in its OWN process, `piper_worker.py`, so Amy's process never imports the GPL
    code: this class is the client. It starts the worker, sends one sentence per line over the
    worker's stdin and reads 16-bit mono PCM back (the protocol is in piper_worker.py). A worker
    that dies, hangs past PIPER_REQUEST_TIMEOUT or breaks the protocol is killed and restarted
    ONCE, and the sentence retried once; if that fails too, the call raises and Speaker skips
    the sentence. The worker exits on its own when its stdin closes, even if Amy is killed.

    Text -> `piper_text` -> worker -> optionally FFmpeg's filter chain (`piper_filter_chain`)
    -> 16-bit mono at the voice's own rate. Everything after Piper degrades quietly: no FFmpeg,
    no rubberband or a failing filter run all mean "speak without that step", with one warning.
    """
    name = "Piper"
    rate = 22050                 # replaced by the voice's own rate in load()

    def __init__(self, model_path: str = PIPER_MODEL, length: float = DEFAULT_PIPER_LENGTH,
                 pitch: float = DEFAULT_PIPER_PITCH, soft: bool = True,
                 threads: int = DEFAULT_THREADS, ffmpeg: Optional[str] = None,
                 worker_script: str = PIPER_WORKER,
                 startup_timeout: float = PIPER_STARTUP_TIMEOUT,
                 request_timeout: float = PIPER_REQUEST_TIMEOUT) -> None:
        self.model_path = model_path
        self.length = length
        self.pitch = pitch
        self.soft = soft
        self.threads = threads
        self.ffmpeg = ffmpeg                    # injected: speech.py must not import music.py
        self.worker_script = worker_script      # tests point this at a stand-in
        self.startup_timeout = startup_timeout
        self.request_timeout = request_timeout
        self.chain: Optional[str] = None        # decided in load()
        self._worker: Optional[_PiperWorker] = None
        self._lock = threading.Lock()           # one conversation on the pipe at a time
        self._loaded = False
        self._closed = False
        self.worker_threads = 0                 # reported by the worker's ready line
        self._job: Optional[_KillOnCloseJob] = None     # Windows: kills the worker if Amy dies
        self._job_failed = False
        self._ffmpeg_warned = False

    def load(self) -> None:
        missing = missing_piper_files(self.model_path)
        if missing:
            names = ', '.join(os.path.basename(m) for m in missing)
            if os.path.normpath(self.model_path) == os.path.normpath(PIPER_MODEL):
                raise SpeechUnavailable(f"Piper's voice files aren't downloaded ({names}). "
                                        "Run: python speech.py download-piper")
            raise SpeechUnavailable(f"Piper's voice file isn't there ({names} at {self.model_path}). "
                                    "Check PIPER_VOICE in .env, or leave it blank to use the "
                                    "downloaded cori voice.")
        # Looked up, never imported: the packages live in the worker's process, not Amy's. A
        # stand-in worker (tests) brings its own and needs neither package.
        if self.worker_script == PIPER_WORKER and (importlib.util.find_spec("piper") is None
                                                   or importlib.util.find_spec("onnxruntime") is None):
            raise SpeechUnavailable("Piper isn't installed. Run: pip install -r requirements-piper.txt")
        if not os.path.isfile(self.worker_script):
            raise SpeechUnavailable(f"Piper's worker program isn't there ({self.worker_script})")
        self._closed = False
        with self._lock:
            self._adopt(self._start_worker())
        self._loaded = True
        atexit.register(self.close)     # safety net: never leave a worker behind at exit
        try:
            self.chain = self._plan_chain()
            self.synthesize("Ready.")   # the first call is slow; pay it here, not mid-call
        except Exception:               # boundary: a failed load must not leave a worker running
            self.close()
            raise

    def _adopt(self, worker: _PiperWorker) -> None:
        """
        Make `worker` the engine's worker - unless close() ran while it was starting, in which
        case it is disposed at once. close() sets `_closed` before it takes the worker, so one
        of the two always ends the process.
        """
        self._worker = worker
        if self._closed:
            self._worker = None
            worker.dispose()
            self._drop_job()
            raise SpeechUnavailable("Piper isn't loaded")

    def _tie_to_amy(self, worker: _PiperWorker) -> None:
        """
        Windows: put the worker in a kill-on-close Job Object, so it dies with Amy even when
        stuck mid-sentence. If that can't be done, warn once and rely on the stdin-EOF rule
        (the worker then exits after its current sentence).
        """
        if sys.platform != "win32" or self._job_failed:
            return
        try:
            if self._job is None:
                self._job = _KillOnCloseJob()
            self._job.add(worker.proc)
        except OSError as e:
            self._job_failed = True
            log.warning(f"Piper: couldn't tie the worker to Amy's process ({e}) - if Amy is killed "
                        "mid-sentence, the worker only exits once that sentence is finished")

    def _start_worker(self) -> _PiperWorker:
        """
        Start piper_worker.py and wait (at most startup_timeout) for its ready line. Raises
        SpeechUnavailable, with the tail of the worker's stderr, if it can't. Sets self.rate.
        """
        cmd = [sys.executable, self.worker_script, "--model", self.model_path,
               "--threads", str(self.threads), "--length", repr(float(self.length)),
               "--noise", repr(PIPER_NOISE_SCALE), "--noise-w", repr(PIPER_NOISE_W)]
        try:
            worker = _PiperWorker(cmd, env=piper_worker_env(os.environ))
        except OSError as e:
            raise SpeechUnavailable(f"Piper's worker couldn't start ({e})") from e
        self._tie_to_amy(worker)
        with _Watchdog(worker, self.startup_timeout) as dog:
            line = worker.stdout.readline()
        rate = 0
        hello: Any = {}
        try:
            hello = json.loads(line) if line else {}
            if isinstance(hello, dict) and hello.get("ready") is True:
                rate = int(hello["rate"])
        except (ValueError, KeyError, TypeError):
            pass
        if rate <= 0:
            if dog.fired:
                why = f"didn't get ready within {self.startup_timeout:.0f}s"
            elif line:
                why = "started with an unexpected first line"
            else:
                try:
                    code: Any = worker.proc.wait(2.0)    # EOF can arrive a moment before the exit is reaped
                except subprocess.TimeoutExpired:
                    code = "?"
                why = f"exited before it was ready (code {code})"
            worker.dispose()
            tail = worker.stderr_tail()
            raise SpeechUnavailable(f"Piper's worker {why}" + (f": {tail}" if tail else ""))
        self.rate = rate
        self.worker_threads = int(hello.get("threads", 0))     # what its session really got
        return worker

    def close(self) -> None:
        """Stop the worker: close its stdin (its signal to exit), give it a moment, then kill."""
        self._closed = True
        self._loaded = False
        worker, self._worker = self._worker, None
        atexit.unregister(self.close)
        if worker is not None:
            try:
                worker.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                worker.proc.wait(PIPER_CLOSE_WAIT)
            except subprocess.TimeoutExpired:
                log.warning("Piper: the worker didn't exit when asked - killing it")
            worker.dispose()
        self._drop_job()

    def _drop_job(self) -> None:
        """Close the Job Object handle (which kills anything left in it)."""
        job, self._job = self._job, None
        if job is not None:
            job.close()

    def _plan_chain(self) -> Optional[str]:
        """Work out which filters FFmpeg can really run here; warn once about each gap."""
        if not self.pitch and not self.soft:
            return None
        if not self.ffmpeg:
            log.warning("Piper: FFmpeg not found - speaking without the pitch/voice-EQ polish")
            return None
        try:
            listing = subprocess.run(
                [self.ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True,
                errors="replace", timeout=PIPER_FFMPEG_TIMEOUT, creationflags=_NO_WINDOW).stdout
        except (OSError, subprocess.SubprocessError) as e:
            log.warning(f"Piper: couldn't ask FFmpeg for its filters ({e}) - "
                        "speaking without the pitch/voice-EQ polish")
            return None
        names = parse_ffmpeg_filters(listing)
        has_rubberband = "rubberband" in names
        soft = self.soft
        if self.pitch and not has_rubberband:
            log.warning("Piper: this FFmpeg has no rubberband filter - skipping the pitch shift")
        if soft and not all(f in names for f in VOICE_EQ_FILTERS):
            log.warning("Piper: this FFmpeg lacks equalizer/deesser - skipping the voice EQ")
            soft = False
        return piper_filter_chain(self.pitch, soft, has_rubberband)

    def _filter(self, pcm: bytes) -> bytes:
        """Run `pcm` through the chain. On any failure, say so once and return it as it was."""
        if not self.ffmpeg or not self.chain:
            return pcm
        try:
            r = subprocess.run(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error",
                 "-f", "s16le", "-ar", str(self.rate), "-ac", "1", "-i", "pipe:0",
                 "-af", self.chain,
                 "-f", "s16le", "-ar", str(self.rate), "-ac", "1", "pipe:1"],
                input=pcm, capture_output=True, timeout=PIPER_FFMPEG_TIMEOUT,
                creationflags=_NO_WINDOW)
            if r.returncode == 0 and r.stdout:
                return r.stdout
            reason = (r.stderr or b"").decode("utf-8", "replace").strip()[-200:] or f"exit {r.returncode}"
        except subprocess.TimeoutExpired:
            # A hung FFmpeg would otherwise stall every sentence for the full timeout on the
            # one speech thread. Switch the polish off until restart.
            # Logged on its own, not behind the once-only flag: an earlier, different failure
            # mustn't hide from amy.log that the polish has now been switched off.
            self.chain = None
            log.warning(f"Piper: FFmpeg timed out after {PIPER_FFMPEG_TIMEOUT:.0f}s - speaking "
                        "unprocessed, post-processing is now off until restart")
            return pcm
        except (OSError, subprocess.SubprocessError) as e:
            reason = str(e) or type(e).__name__
        if not self._ffmpeg_warned:
            self._ffmpeg_warned = True
            log.warning(f"Piper: the FFmpeg filter step failed ({reason}) - speaking unprocessed")
        return pcm

    def synthesize(self, text: str) -> bytes:
        if not self._loaded:
            raise SpeechUnavailable("Piper isn't loaded")
        spoken = piper_text(text)
        if not spoken:
            return b""
        pcm = self._raw(spoken)
        if not pcm or not self.chain:
            return pcm
        return self._filter(pcm)

    def _raw(self, spoken: str) -> bytes:
        """
        Piper's own audio for `spoken`, from the worker. A worker that is gone, hangs or
        breaks the protocol is replaced and the sentence asked again - once. The second failure
        raises. A synthesis error the worker reports itself (an error frame) is not a crash:
        the worker stays, and the call raises without a retry.
        """
        with self._lock:
            for attempt in (1, 2):
                if self._closed:
                    raise SpeechUnavailable("Piper isn't loaded")
                worker = self._worker
                if worker is None or worker.proc.poll() is not None:
                    if worker is not None:
                        worker.dispose()
                    worker = self._start_worker()
                    self._adopt(worker)
                try:
                    return self._ask(worker, spoken)
                except _WorkerGone as e:
                    worker.dispose()
                    self._worker = None
                    code = worker.proc.returncode
                    # WARNING carries the reason only. The worker's stderr can hold an earlier
                    # sentence's traceback (speech is chat content), so it is DEBUG.
                    if attempt == 1:
                        log.warning(f"Piper: the worker failed ({e}, exit code {code}) - "
                                    "restarting it and trying that sentence again")
                        tail = worker.stderr_tail()
                        if tail:
                            log.debug(f"Piper worker stderr: {tail}")
                    else:
                        raise RuntimeError(f"Piper's worker failed twice ({e})") from e
        raise AssertionError("unreachable")      # pragma: no cover

    def _ask(self, worker: _PiperWorker, spoken: str) -> bytes:
        """One request/reply on `worker`. _WorkerGone for anything wrong with the worker itself."""
        request = (json.dumps({"text": spoken}) + "\n").encode("ascii")     # JSON escapes non-ASCII
        with _Watchdog(worker, self.request_timeout) as dog:
            try:
                worker.stdin.write(request)
                worker.stdin.flush()
                (n,) = struct.unpack("<i", worker.read_exact(4))
                if abs(n) > PIPER_MAX_FRAME:
                    raise _WorkerGone(f"it sent a frame of {n} bytes")
                body = worker.read_exact(abs(n))
            except (OSError, ValueError, _WorkerGone) as e:
                if dog.fired:
                    raise _WorkerGone(f"no answer within {self.request_timeout:.0f}s") from e
                if isinstance(e, _WorkerGone):
                    raise
                raise _WorkerGone(f"the pipe broke ({type(e).__name__})") from e
        if n < 0:
            raise RuntimeError(f"Piper couldn't say that sentence ({body.decode('utf-8', 'replace')})")
        return body


class FakeEngine(SpeechEngine):
    """For tests: 'speaks' 50 ms of silence per character, and records what it was given."""
    name = "fake"

    def __init__(self, fail_load: Optional[str] = None) -> None:
        self.fail_load = fail_load
        self.loaded = False
        self.loads = 0
        self.spoken: List[str] = []
        self.threads_used: List[str] = []

    def load(self) -> None:
        self.loads += 1
        if self.fail_load:
            raise SpeechUnavailable(self.fail_load)
        self.loaded = True

    def synthesize(self, text: str) -> bytes:
        import threading
        self.spoken.append(text)
        self.threads_used.append(threading.current_thread().name)
        return b"\x00\x00" * int(self.rate * 0.05 * len(text))


# ---- Speaker: one engine, one worker thread ----------------------------------------------------
class Speaker:
    """
    Owns the engine's lifecycle. Loading and every synthesis run on ONE dedicated thread:
    synthesis takes most of a second of CPU and must never block the event loop, and Kokoro
    isn't documented as safe to call from two threads at once.

    Never raises: a failed load leaves Amy working without a voice, with the reason in
    `problem` and the log.
    """

    def __init__(self, engine: SpeechEngine, level: float = 1.0) -> None:
        self.engine = engine
        self.level = level                       # voice volume: 1.0 = PEAK_TARGET
        self.state = "off"                       # off -> loading -> ready | failed
        self.problem: Optional[str] = None
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=1,
                                                           thread_name_prefix="speech")

    @property
    def ready(self) -> bool:
        return self.state == "ready"

    async def start(self) -> bool:
        """Load the engine in the background. Safe to call again; loads once."""
        if self.state in ("loading", "ready"):
            return self.ready
        self.state = "loading"
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(self._pool, self.engine.load)
        except Exception as e:      # boundary: any engine/model load failure leaves her text-only
            self.state, self.problem = "failed", str(e) or type(e).__name__
            log_failure("Voice unavailable, Amy will stay text-only", e,
                        (ImportError, OSError, RuntimeError, ValueError),
                        level=logging.WARNING, logger=log)
            return False
        self.state, self.problem = "ready", None
        log.info(f"Voice ready ({self.engine.name})")
        return True

    async def frames_for(self, text: str, repeating: bool = False, lang: str = "en",
                         utterance: Optional[Utterance] = None) -> List[bytes]:
        """
        Synthesise one sentence into Discord frames. [] if not ready or it fails. `repeating`
        marks one of Amy's own fixed lines, which an engine with a replay cache may keep. `lang`
        is the language of the whole utterance (never decided per sentence): anything but "en"
        goes through `engine.synthesize_lang`, which refuses what the engine can't read.
        """
        if not self.ready or not text.strip():
            return []
        log.debug(f"Speaking: {text}")           # DEBUG only: speech is chat text
        loop = asyncio.get_running_loop()
        try:
            if lang == "en":
                synth = self.engine.synthesize_repeating if repeating else self.engine.synthesize
                pcm = await loop.run_in_executor(self._pool, synth, text)
            else:
                pcm = await loop.run_in_executor(self._pool, self.engine.synthesize_lang,
                                                 text, lang, repeating, utterance)
        except Exception as e:      # boundary: a thread-pool engine call; speech just skips the sentence
            # One WARNING per utterance: a reply whose later sentences all fail says so once.
            level = logging.DEBUG if utterance is not None and utterance.warned else logging.WARNING
            if utterance is not None:
                utterance.warned = True
            log_failure("Couldn't synthesise a sentence", e,
                        (OSError, RuntimeError, ValueError, subprocess.SubprocessError),
                        level=level, logger=log)
            return []
        return to_discord_frames(normalise_peak(pcm, PEAK_TARGET * self.level),
                                 self.engine.rate)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.engine.close()                      # stops a Piper worker; a no-op for the others


# ---- One-time download -------------------------------------------------------------------------
def download(voices: Sequence[str], model_dir: str = MODEL_DIR) -> List[str]:
    """Fetch the pinned model and `voices` into `model_dir`. Returns what was fetched."""
    hub = importlib.import_module("huggingface_hub")
    fetched = []
    for f in missing_model_files(model_dir, voices):
        hub.hf_hub_download(repo_id=KOKORO_REPO, filename=f, revision=KOKORO_REVISION,
                            local_dir=model_dir)
        fetched.append(f)
    return fetched


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download_piper(model_dir: str = PIPER_DIR) -> List[str]:
    """
    Fetch the pinned Piper voice (.onnx + .onnx.json) into `model_dir`. Returns what was
    fetched. Plain HTTPS from the pinned Hugging Face revision - no extra package needed - and
    each file is checked against PIPER_SHA256 before it is put in place, so a damaged or
    swapped download can never become Amy's voice.
    """
    os.makedirs(model_dir, exist_ok=True)
    fetched = []
    for name, want in PIPER_SHA256.items():
        dest = os.path.join(model_dir, name)
        if os.path.isfile(dest) and _sha256(dest) == want:
            continue
        url = f"https://huggingface.co/{PIPER_REPO}/resolve/{PIPER_REVISION}/{PIPER_REPO_DIR}/{name}"
        part = dest + ".part"
        try:
            with urllib.request.urlopen(url, timeout=60) as resp, open(part, "wb") as out:
                for block in iter(lambda: resp.read(1 << 20), b""):
                    out.write(block)
        except BaseException:   # even Ctrl+C: don't leave a half-written .part file, then re-raise
            if os.path.exists(part):
                os.remove(part)
            raise
        if _sha256(part) != want:
            os.remove(part)
            raise RuntimeError(f"{name} downloaded but its checksum doesn't match the pinned one")
        os.replace(part, dest)
        fetched.append(name)
    return fetched


def _main(argv: Sequence[str]) -> int:
    if len(argv) >= 2 and argv[1] == "download-piper":
        print(f"Fetching the Piper voice {PIPER_VOICE_NAME} ({PIPER_REVISION[:7]}) into {PIPER_DIR} ...")
        fetched = download_piper()
        print("Fetched: " + (", ".join(fetched) if fetched else "nothing - already up to date"))
        return 0
    if len(argv) < 2 or argv[1] != "download":
        print(USAGE)
        return 2
    if len(argv) > 2:
        voices = [v.strip() for v in argv[2].split(",") if v.strip()]
    else:
        from dotenv import dotenv_values
        env = dotenv_values(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
        recipe, problem = parse_voice_recipe(os.environ.get("AMY_VOICE") or env.get("AMY_VOICE"))
        if problem:
            print(problem)
        voices = [n for n, _ in recipe]
    voices = sorted(set(voices) | {DEFAULT_VOICE} | {n for n, _ in DEFAULT_RECIPE})
    bad = [v for v in voices if not _VOICE_NAME.match(v)]
    if bad:
        print("Not English Kokoro voice names:", ", ".join(bad))
        return 2
    print(f"Fetching Kokoro ({KOKORO_REVISION[:7]}) and voices {', '.join(voices)} "
          f"into {MODEL_DIR} ...")
    fetched = download(voices)
    print("Fetched: " + (", ".join(fetched) if fetched else "nothing - already up to date"))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
