import asyncio
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import httpx

API_URL = "https://lrclib.net/api/search"
# LRCLIB asks clients for a descriptive User-Agent: https://lrclib.net/docs
USER_AGENT = "Amy-Discord-Bot/1.0 (personal Discord music bot; lyrics lookup)"
TIMEOUT = 8.0
DURATION_TOLERANCE = 5
# Discord rejects an embed description over 4096 characters.
PAGE_CHARS = 4000
MAX_PAGES = 3
MAX_TERMS_CHARS = 200
CONTINUES_NOTE = "...lyrics continue on lrclib.net"


class LyricsError(Exception):
    pass


@dataclass(frozen=True)
class Terms:
    artist: Optional[str]
    title: str

    @property
    def q(self) -> str:
        return "%s %s" % (self.artist, self.title) if self.artist else self.title

    @property
    def shown(self) -> str:
        return "%s - %s" % (self.artist, self.title) if self.artist else self.title


@dataclass(frozen=True)
class Found:
    artist: str
    title: str
    text: Optional[str]
    instrumental: bool = False

    @property
    def heading(self) -> str:
        return "%s - %s" % (self.artist, self.title) if self.artist else self.title


_BRACKETED = re.compile(r"\s*(?:\([^)]*\)|\[[^\]]*\]|\{[^}]*\}|【[^】]*】|〔[^〕]*〕|（[^）]*）)")
_QUOTES = re.compile(r"[「」『』\"“”]")
_SPLIT_BAR = re.compile(r"\s+(?:\||//)\s+")
_DASH = re.compile(r"\s+[-–—]\s+")
_FEAT = re.compile(r"\s+(?:feat|ft|featuring)\b\.?.*$", re.I)
_LOOSE_NOISE = re.compile(
    r"\b(?:official\s+(?:music\s+)?(?:video|audio|mv|lyric\s+video)|lyric\s+video|"
    r"lyrics?\s+video|music\s+video|official\s+visuali[sz]er|visuali[sz]er|"
    r"full\s+version|hd|4k)\b", re.I)


def _tidy(text: str) -> str:
    text = _QUOTES.sub(" ", _FEAT.sub("", _LOOSE_NOISE.sub("", text)))
    return re.sub(r"\s+", " ", text).strip(" -–—|:,~・")


_EXT = re.compile(r"\.[A-Za-z0-9]{1,5}$")
_NO_DOT = re.compile(r"^\d{1,2}\.\s*")
_NO_DASH = re.compile(r"^\d{1,2}\s*-\s*")
_PADDED_NO = re.compile(r"^0\d\b")


def local_title(filename: str) -> str:
    name = _EXT.sub("", filename.strip())
    m = _NO_DOT.match(name)
    if m:
        name = name[m.end():]
    else:
        m = _NO_DASH.match(name)
        if m:
            rest = name[m.end():]
            if _PADDED_NO.match(name) or _DASH.search(rest):
                name = rest
    return name.strip() or filename.strip()


def search_terms(title: str) -> Terms:
    raw = re.sub(r"\s+", " ", title).strip()
    t = _SPLIT_BAR.split(raw, maxsplit=1)[0]
    t = _BRACKETED.sub("", t)
    parts = _DASH.split(t, maxsplit=1)
    artist: Optional[str] = None
    if len(parts) == 2:
        artist, song = _tidy(parts[0]) or None, _tidy(parts[1])
    else:
        song = _tidy(parts[0])
    if not song:
        song, artist = (artist or _tidy(raw) or raw), None
    return Terms(artist[:MAX_TERMS_CHARS] if artist else None, song[:MAX_TERMS_CHARS])


_STAMPS = re.compile(r"^[ \t]*(?:\[\d+:\d+(?:[.:]\d+)?\][ \t]*)+|<\d+:\d+(?:[.:]\d+)?>[ \t]*", re.M)
_TAG_LINE = re.compile(r"^[ \t]*\[[A-Za-z]+:[^\]]*\][ \t]*$", re.M)


def strip_timestamps(synced: str) -> str:
    text = _STAMPS.sub("", _TAG_LINE.sub("", synced.replace("\r\n", "\n").replace("\r", "\n")))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _text_of(rec: Dict[str, Any]) -> str:
    plain = rec.get("plainLyrics")
    if isinstance(plain, str) and plain.strip():
        return plain.replace("\r\n", "\n").replace("\r", "\n").strip()
    synced = rec.get("syncedLyrics")
    if isinstance(synced, str) and synced.strip():
        return strip_timestamps(synced)
    return ""


def _usable(rec: Any) -> bool:
    return isinstance(rec, dict) and (rec.get("instrumental") is True or bool(_text_of(rec)))


def _fold_name(name: str) -> str:
    out: List[str] = []
    for ch in unicodedata.normalize("NFKD", name):
        if unicodedata.combining(ch) and out and out[-1].isascii() and out[-1].isalpha():
            continue
        out.append(ch)
    bare = unicodedata.normalize("NFC", "".join(out))
    return re.sub(r"\s+", " ", bare.casefold().replace("&", " and ")).strip()


def names_match(rec: Dict[str, Any], terms: Terms) -> bool:
    ours = [_fold_name(s) for s in ((terms.artist,) if terms.artist else (terms.title,)) if s]
    theirs = [_fold_name(str(rec.get(k) or "")) for k in ("artistName", "trackName")]
    return any(a and b and (a in b or b in a) for a in ours for b in theirs)


def choose_result(results: List[Dict[str, Any]], duration: Optional[float] = None,
                  strict: bool = False) -> Optional[Found]:
    usable = [r for r in results if _usable(r)]
    if not usable:
        return None
    pick = usable[0]
    if strict and not duration:
        return None
    if duration:
        near = [(abs(float(r["duration"]) - duration), i) for i, r in enumerate(usable)
                if isinstance(r.get("duration"), (int, float))
                and abs(float(r["duration"]) - duration) <= DURATION_TOLERANCE]
        if near:
            pick = usable[min(near)[1]]
        elif strict:
            return None
    text = _text_of(pick)
    return Found(artist=str(pick.get("artistName") or "").strip(),
                 title=str(pick.get("trackName") or "").strip() or "Unknown title",
                 text=text or None,
                 instrumental=pick.get("instrumental") is True and not text)


def split_pages(text: str, limit: int = PAGE_CHARS) -> List[str]:
    if limit < 2:
        raise ValueError("limit must be at least 2")
    pages: List[str] = []
    current = ""
    for line in text.strip().split("\n"):
        while len(line) > limit:
            cut = line.rfind(" ", 0, limit + 1)
            cut = cut if cut > 0 else limit
            head = line[:cut]
            if (len(head) - len(head.rstrip("\\"))) % 2 == 1 and cut > 1:
                cut -= 1
            if current:
                pages.append(current)
                current = ""
            pages.append(line[:cut].strip())
            line = line[cut:].strip()
            if line[:1] in ("#", ">", "-"):
                line = "\\" + line
        if current and len(current) + 1 + len(line) > limit:
            pages.append(current)
            current = line
        else:
            current = current + "\n" + line if current else line
    if current:
        pages.append(current)
    return [p.strip() for p in pages if p.strip()]


def lyric_pages(escaped_text: str, limit: int = PAGE_CHARS,
                max_pages: int = MAX_PAGES) -> Tuple[List[str], bool]:
    pages = split_pages(escaped_text, limit)
    return pages[:max_pages], len(pages) > max_pages


async def search_lrclib(params: Dict[str, str],
                        client: Optional[httpx.AsyncClient] = None) -> List[Dict[str, Any]]:
    async def go(c: httpx.AsyncClient) -> List[Dict[str, Any]]:
        resp = await c.get(API_URL, params=params, headers={"User-Agent": USER_AGENT})
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            raise ValueError("unexpected reply shape")
        return [r for r in data if isinstance(r, dict)]

    try:
        if client is not None:
            return await asyncio.wait_for(go(client), TIMEOUT)
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as c:
            return await asyncio.wait_for(go(c), TIMEOUT)
    except (httpx.HTTPError, asyncio.TimeoutError, ValueError) as e:
        raise LyricsError("%s: %s" % (type(e).__name__, e)) from e


def same_title(rec: Dict[str, Any], terms: Terms) -> bool:
    ours, artist = _fold_name(terms.title), _fold_name(str(rec.get("artistName") or ""))
    track = _BRACKETED.sub("", str(rec.get("trackName") or ""))
    whole, *parts = [_fold_name(_tidy(name)) for name in (track, *_DASH.split(track))]
    songs, words = set(parts) - {artist}, " %s " % ours
    return ours == whole or ours in songs or (
        not terms.artist and " %s " % artist in words and any(" %s " % song in words for song in songs))


async def find_lyrics(terms: Terms, duration: Optional[float] = None,
                      typed: bool = False) -> Optional[Found]:
    attempts: List[Dict[str, str]] = []
    if terms.artist:
        attempts.append({"track_name": terms.title, "artist_name": terms.artist})
    attempts.append({"q": terms.q})
    fallback: Optional[Found] = None
    for params in attempts:
        results = await search_lrclib(params)
        free_text = "q" in params
        named = [r for r in results if names_match(r, terms)] if free_text else results
        trusted = typed or not (duration or free_text)
        found = choose_result(results) if trusted else choose_result(named, duration, strict=True)
        if found is not None:
            return found
        if fallback is None and not free_text:
            fallback = choose_result(results)
        elif fallback is None:
            fallback = (choose_result(named if terms.artist else [])
                        or choose_result([r for r in results if same_title(r, terms)], duration)
                        or choose_result(results, duration, strict=True))
    return fallback
