import logging
import asyncio
import os
import random
import re
import time
import shutil
import subprocess
import urllib.parse
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Coroutine, Deque, Dict, Iterator, List, Optional, Set, Tuple

import discord

import mixer
from logs import log_failure
from markup import escape_markdown

log = logging.getLogger("amy.music")

FFMPEG_BEFORE_OPTIONS: str = "-nostdin"
FFMPEG_RECONNECT_OPTIONS: str = (
    "-reconnect 1 -reconnect_streamed 1 -reconnect_on_network_error 1 "
    "-reconnect_delay_max 5"
)
FFMPEG_OPTIONS: str = "-vn"
FFMPEG_COPY_SEEK_OPTIONS: str = "-copypriorss 0"

IDLE_DISCONNECT_DELAY: int = 300
MAX_HISTORY: int = 20
MAX_QUEUE_SIZE: int = 100
MAX_PLAYLIST_TRACKS: int = 50
PLAY_ORDER_WAIT: float = 30.0
# Discord select menus take at most 25 options.
SEARCH_RESULTS: int = 5
QUEUE_PAGE_SIZE: int = 10

NOW_PLAYING_PREFIX: str = "🎵"
LOOP_PREFIX: str = "🔁"

DEFAULT_VOLUME: float = 1.0
OPUS_PASSTHROUGH_THRESHOLD: float = 0.99
SEEK_END_MARGIN: int = 2
CUT_OFF_MARGIN: int = 10
CUT_OFF_PROGRESS: int = 5
CUT_OFF_LIMIT: int = 3
STREAM_LOOKUPS: int = 4
FIRST_FRAME_TIMEOUT: float = 10.0
FAILURES_IN_A_ROW: int = 3
FAILED_TITLES_SHOWN: int = 5
OPUS_HEADERS = (b"OpusHead", b"OpusTags")
MAX_OPUS_BITRATE: int = 512


def get_music_dir() -> Optional[str]:
    raw = os.getenv("MUSIC_DIR")
    if not raw:
        return None
    path = os.path.realpath(raw)
    return path if os.path.isdir(path) else None


def resolve_local_path(query: str) -> Optional[str]:
    base = get_music_dir()
    if base is None:
        return None
    candidate = os.path.realpath(os.path.join(base, query))
    if candidate != base and not candidate.startswith(base + os.sep):
        return None
    return candidate if os.path.isfile(candidate) else None


def find_ffmpeg() -> Optional[str]:
    explicit = os.getenv("FFMPEG_PATH")
    if explicit and os.path.isfile(explicit):
        return explicit
    return shutil.which("ffmpeg")


class LoopMode(Enum):
    OFF = "off"
    TRACK = "track"
    QUEUE = "queue"


@dataclass
class Track:
    title: str
    query: str
    duration: Optional[int] = None
    requested_by: str = "unknown"
    is_local: bool = False
    thumbnail: Optional[str] = None
    requester_id: Optional[int] = None
    is_autoplay: bool = False
    resume_at: float = 0.0


def is_requester(track: Track, user_id: int, user_name: str) -> bool:
    if track.is_autoplay:
        return False
    if track.requester_id is not None:
        return track.requester_id == user_id
    return track.requested_by == user_name


def format_duration(seconds: Optional[int]) -> str:
    if seconds is None or seconds < 0:
        return "?:??"
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def advance_queue(
    current: Optional[Track],
    queue: Deque[Track],
    mode: LoopMode,
    force_next: bool = False,
) -> Optional[Track]:
    if mode is LoopMode.TRACK and current is not None and not force_next:
        return current
    if mode is LoopMode.QUEUE and current is not None:
        queue.append(current)
    return queue.popleft() if queue else None


def advance_with_history(
    current: Optional[Track],
    queue: Deque[Track],
    history: Deque[Track],
    mode: LoopMode,
    force_next: bool = False,
    going_back: bool = False,
) -> Optional[Track]:
    if going_back:
        if queue:
            return queue.popleft()
        if current is not None:
            history.append(current)
        return None
    nxt = advance_queue(current, queue, mode, force_next=force_next)
    if current is not None and nxt is not current:
        history.append(current)
    return nxt


def step_back(current: Optional[Track], queue: Deque[Track],
              history: Deque[Track]) -> Optional[Track]:
    if not history:
        return None
    prev = history.pop()
    for i in range(len(queue) - 1, -1, -1):
        if queue[i] is prev:
            del queue[i]
            break
    if current is not None:
        queue.appendleft(current)
    prev.resume_at = 0.0
    queue.appendleft(prev)
    return prev


def total_pages(queue_len: int, page_size: int = QUEUE_PAGE_SIZE) -> int:
    if queue_len <= 0:
        return 1
    return (queue_len + page_size - 1) // page_size


def clamp_page(page: int, queue_len: int, page_size: int = QUEUE_PAGE_SIZE) -> int:
    if page < 1:
        return 1
    return min(page, total_pages(queue_len, page_size))


def remove_at(queue: Deque[Track], index: int) -> Optional[Track]:
    if index < 1 or index > len(queue):
        return None
    items = list(queue)
    track = items.pop(index - 1)
    queue.clear()
    queue.extend(items)
    return track


def peek_at(queue: Deque[Track], index: int) -> Optional[Track]:
    if index < 1 or index > len(queue):
        return None
    return list(queue)[index - 1]


def shuffle_queue(queue: Deque[Track]) -> None:
    items = list(queue)
    random.shuffle(items)
    queue.clear()
    queue.extend(items)


def drop_before(queue: Deque[Track], index: int) -> int:
    if index < 1 or index > len(queue):
        return 0
    dropped = index - 1
    for _ in range(dropped):
        queue.popleft()
    return dropped


def render_queue(
    current: Optional[Track],
    queue: Deque[Track],
    loop_mode: LoopMode,
    page: int = 1,
    page_size: int = QUEUE_PAGE_SIZE,
) -> str:
    lines: List[str] = []
    if current is not None:
        lines.append(NOW_PLAYING_PREFIX + " **Now playing:** " + escape_markdown(current.title)
                     + " `[" + format_duration(current.duration) + "]`")
        lines.append("   requested by " + escape_markdown(current.requested_by))
    else:
        lines.append(NOW_PLAYING_PREFIX + " **Nothing is playing.**")

    if queue:
        pages = total_pages(len(queue), page_size)
        page = clamp_page(page, len(queue), page_size)
        start_i = (page - 1) * page_size

        lines.append("")
        total = total_duration(queue)
        header = "**Up next (" + str(len(queue)) + " track(s)"
        if total is not None:
            header += ", " + format_duration(total) + " total"
        header += ") — page " + str(page) + "/" + str(pages) + ":**"
        lines.append(header)

        for offset, track in enumerate(list(queue)[start_i:start_i + page_size]):
            position = start_i + offset + 1
            lines.append("`" + str(position) + ".` " + escape_markdown(track.title)
                         + " `[" + format_duration(track.duration) + "]` — "
                         + escape_markdown(track.requested_by))
        if pages > 1:
            lines.append("_Use `/queue <page>` to see more (1-" + str(pages) + ")._")

    if loop_mode is not LoopMode.OFF:
        lines.append("")
        lines.append(LOOP_PREFIX + " Loop: **" + loop_mode.value + "**")

    return "\n".join(lines)


def total_duration(queue: Deque[Track]) -> Optional[int]:
    total = 0
    for track in queue:
        if track.duration is None:
            return None
        total += track.duration
    return total


YTDL_OPTIONS: Any = {
    "format": "bestaudio[acodec=opus]/bestaudio/best",
    "noplaylist": True,
    "quiet": True,
    "no_warnings": True,
    "allowed_extractors": ["youtube.*", "soundcloud.*"],
    "ignoreerrors": True,
    "skip_download": True,
}


YTDL_FLAT_OPTIONS: Any = dict(
    YTDL_OPTIONS,
    noplaylist=False,
    extract_flat=True,
    ignoreerrors=True,
)


def is_link(query: str) -> bool:
    return query.strip().lower().startswith(("http://", "https://"))


def _is_single_video_path(path: str) -> bool:
    return path.startswith(("/shorts/", "/live/"))


def lookup_text(query: str) -> str:
    if not is_link(query):
        return "ytsearch:" + query
    parts = urllib.parse.urlsplit(query.strip())
    if _is_single_video_path(parts.path):
        parts = parts._replace(query="")
    return parts._replace(netloc=parts.netloc.lower()).geturl()


def is_playlist_url(query: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(query.strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False

    params = urllib.parse.parse_qs(parsed.query)
    if "list" not in params:
        return False
    if "v" in params:
        return False
    if parsed.netloc.lower().endswith("youtu.be") and parsed.path.strip("/"):
        return False
    if _is_single_video_path(parsed.path):
        return False
    return True


class _YtdlErrors:
    def __init__(self) -> None:
        self.reason = "no result"

    def debug(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        pass

    def error(self, message: str) -> None:
        line = re.sub(r"\x1b\[[0-9;]*m", "", message).removeprefix("ERROR: ").split("\n")[0]
        self.reason = re.sub(r"https?://\S+", "<link>", line)


def _ytdl_extract_flat(url: str, first: Optional[int] = None) -> Dict[str, Any]:
    import yt_dlp

    errors = _YtdlErrors()
    options: Any = dict(YTDL_FLAT_OPTIONS, logger=errors)
    if first is not None:
        options["playlistend"] = first
    with yt_dlp.YoutubeDL(options) as ydl:
        raw = ydl.extract_info(url, download=False)
    if raw is None:
        raise ValueError(errors.reason)
    return dict(raw)


def _ytdl_extract(query: str) -> Dict[str, Any]:
    import yt_dlp

    errors = _YtdlErrors()
    options: Any = dict(YTDL_OPTIONS, logger=errors)
    with yt_dlp.YoutubeDL(options) as ydl:
        raw = ydl.extract_info(lookup_text(query), download=False)
    if raw is None:
        raise ValueError(errors.reason)
    info: Dict[str, Any] = dict(raw)
    if "entries" in info:
        entries = [e for e in info["entries"] if e]
        if not entries:
            raise ValueError(errors.reason)
        info = dict(entries[0])
    return info


async def resolve_metadata(query: str, requested_by: str,
                           requester_id: Optional[int] = None) -> Track:
    local = resolve_local_path(query)
    if local is not None:
        return Track(
            title=os.path.basename(local),
            query=local,
            duration=None,
            requested_by=requested_by,
            requester_id=requester_id,
            is_local=True,
        )

    loop = asyncio.get_running_loop()
    info = await loop.run_in_executor(None, _ytdl_extract, query)
    return Track(
        title=info.get("title") or "Unknown title",
        query=info.get("webpage_url") or query,
        duration=info.get("duration"),
        requested_by=requested_by,
        requester_id=requester_id,
        thumbnail=info.get("thumbnail"),
    )


async def resolve_playlist(
    url: str, requested_by: str, limit: int = MAX_PLAYLIST_TRACKS,
    requester_id: Optional[int] = None,
) -> Tuple[str, List[Track], int]:
    loop = asyncio.get_running_loop()
    info = await loop.run_in_executor(None, _ytdl_extract_flat, lookup_text(url))

    raw_entries = info.get("entries") or []
    usable = []
    unavailable = 0
    for entry in raw_entries:
        if not entry:
            unavailable += 1
            continue
        page = entry.get("url") or entry.get("webpage_url") or entry.get("id")
        title = entry.get("title")
        if not page or not title:
            unavailable += 1
            continue
        usable.append((title, page, entry.get("duration"), entry.get("thumbnail")))

    over_limit = max(0, len(usable) - limit)
    tracks = [
        Track(title=title, query=page, duration=duration,
              requested_by=requested_by, requester_id=requester_id, thumbnail=thumb)
        for title, page, duration, thumb in usable[:limit]
    ]
    playlist_title = info.get("title") or "playlist"
    return playlist_title, tracks, unavailable + over_limit


async def search_tracks(
    query: str, requested_by: str, limit: int = SEARCH_RESULTS,
    requester_id: Optional[int] = None,
) -> List[Track]:
    loop = asyncio.get_running_loop()
    info = await loop.run_in_executor(
        None, _ytdl_extract_flat, f"ytsearch{int(limit)}:{query}"
    )

    tracks: List[Track] = []
    for entry in (info.get("entries") or []):
        if not entry:
            continue
        page = entry.get("url") or entry.get("webpage_url") or entry.get("id")
        title = entry.get("title")
        if not page or not title:
            continue
        tracks.append(Track(
            title=title,
            query=page,
            duration=entry.get("duration"),
            requested_by=requested_by,
            requester_id=requester_id,
            thumbnail=entry.get("thumbnail"),
        ))
    return tracks


AUTOPLAY_REQUESTER: str = "Autoplay"
AUTOPLAY_TIMEOUT: float = 20.0
AUTOPLAY_CANDIDATES: int = 15
AUTOPLAY_MAX_SECONDS: int = 15 * 60
AUTOPLAY_MIN_PLAYED: float = 10.0
AUTOPLAY_ATTEMPTS: int = 3
_LIVE_STATUSES = ("is_live", "is_upcoming", "post_live")
_YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")


_lookup_errors: Optional[Tuple[type, ...]] = None


def lookup_errors() -> Tuple[type, ...]:
    global _lookup_errors
    if _lookup_errors is None:
        from yt_dlp.utils import YoutubeDLError
        _lookup_errors = (YoutubeDLError, ValueError, OSError, asyncio.TimeoutError)
    return _lookup_errors


def youtube_video_id(url: str) -> Optional[str]:
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https"):
        return None
    host = (parsed.hostname or "").lower()
    if not any(host == h or host.endswith("." + h) for h in _YOUTUBE_HOSTS):
        return None
    if host.endswith("youtu.be"):
        candidate = parsed.path.strip("/").split("/")[0]
    else:
        parts = [p for p in parsed.path.split("/") if p]
        if parts and parts[0] in ("shorts", "embed", "live", "v") and len(parts) > 1:
            candidate = parts[1]
        else:
            candidate = (urllib.parse.parse_qs(parsed.query).get("v") or [""])[0]
    return candidate if _YOUTUBE_ID.match(candidate) else None


def mix_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}"


def recent_video_ids(tracks: List[Optional[Track]]) -> Set[str]:
    ids: Set[str] = set()
    for track in tracks:
        if track is not None:
            vid = youtube_video_id(track.query)
            if vid:
                ids.add(vid)
    return ids


def autoplay_picks(candidates: List[Track], recent_ids: Set[str],
                   limit: int = AUTOPLAY_ATTEMPTS) -> List[Track]:
    picks: List[Track] = []
    for track in candidates:
        vid = youtube_video_id(track.query)
        if track.duration is not None and track.duration > AUTOPLAY_MAX_SECONDS:
            continue
        if vid and track.title and vid not in recent_ids:
            picks.append(track)
            if len(picks) >= limit:
                break
    return picks


def pick_autoplay(candidates: List[Track], recent_ids: Set[str]) -> Optional[Track]:
    picks = autoplay_picks(candidates, recent_ids, 1)
    return picks[0] if picks else None


def played_enough(played: float, duration: Optional[int]) -> bool:
    needed = AUTOPLAY_MIN_PLAYED
    if duration is not None:
        needed = min(needed, max(duration - 1.0, 0.0))
    return played >= needed


def should_autoplay(*, enabled: bool, last: Optional[Track], force_next: bool,
                    going_back: bool, humans: int, played: float) -> bool:
    if not (enabled and last is not None and not last.is_local
            and youtube_video_id(last.query) is not None
            and not going_back and humans > 0):
        return False
    if force_next:
        return last.is_autoplay
    return played_enough(played, last.duration)


async def related_tracks(seed: Track, requested_by: str = AUTOPLAY_REQUESTER,
                         limit: int = AUTOPLAY_CANDIDATES,
                         timeout: float = AUTOPLAY_TIMEOUT) -> List[Track]:
    vid = youtube_video_id(seed.query)
    if vid is None:
        raise ValueError("not a YouTube track")
    loop = asyncio.get_running_loop()
    info = await asyncio.wait_for(
        loop.run_in_executor(None, _ytdl_extract_flat, mix_url(vid), limit), timeout)
    tracks: List[Track] = []
    for entry in (info.get("entries") or [])[:limit]:
        if not entry:
            continue
        entry_id = entry.get("id") or youtube_video_id(entry.get("url") or "")
        title = entry.get("title")
        if not entry_id or not _YOUTUBE_ID.match(str(entry_id)) or not title:
            continue
        if entry.get("is_live") or entry.get("live_status") in _LIVE_STATUSES:
            continue
        tracks.append(Track(
            title=title,
            query=f"https://www.youtube.com/watch?v={entry_id}",
            duration=entry.get("duration"),
            requested_by=requested_by,
            is_autoplay=True,
            thumbnail=entry.get("thumbnail"),
        ))
    return tracks


async def resolve_stream_url(track: Track) -> str:
    if track.is_local:
        path = resolve_local_path(track.query)
        if path is None:
            raise ValueError("local playback is off, or this file is outside MUSIC_DIR")
        return path

    loop = asyncio.get_running_loop()
    info = await loop.run_in_executor(None, _ytdl_extract, track.query)
    url = info.get("url")
    if not url:
        raise ValueError(f"could not resolve a stream for {track.title}")
    return url


def elapsed_seconds(started_at: Optional[float], paused_at: Optional[float],
                    seek_offset: float, now: float, rate: float = 1.0) -> float:
    if started_at is None:
        return 0.0
    end = paused_at if paused_at is not None else now
    return max(0.0, seek_offset + (end - started_at) * rate)


def parse_timestamp(text: str) -> Optional[int]:
    text = (text or "").strip()
    if not text:
        return None

    parts = text.split(":")
    if len(parts) > 3:
        return None
    try:
        numbers = [int(p) for p in parts]
    except ValueError:
        return None
    if any(n < 0 for n in numbers):
        return None
    if len(numbers) > 1 and any(n > 59 for n in numbers[1:]):
        return None

    total = 0
    for n in numbers:
        total = total * 60 + n
    return total


def clamp_seek(target: float, duration: Optional[int]) -> float:
    target = max(0.0, target)
    if duration and duration > 0:
        return min(target, max(0.0, duration - SEEK_END_MARGIN))
    return target


def progress_bar(elapsed: float, duration: Optional[int], width: int = 18) -> str:
    stamp = format_duration(int(elapsed))
    if not duration or duration <= 0:
        return f"{stamp} / live"

    fraction = min(1.0, max(0.0, elapsed / duration))
    filled = min(width - 1, int(fraction * width))
    bar = ("─" * filled) + "●" + ("─" * (width - 1 - filled))
    return f"{stamp} {bar} {format_duration(duration)}"


def end_timestamp(elapsed: float, duration: Optional[int], now: float,
                  rate: float = 1.0) -> Optional[int]:
    if not duration or duration <= 0 or elapsed >= duration:
        return None
    return int(round(now + (duration - max(0.0, elapsed)) / (rate if rate > 0 else 1.0)))


FILTER_OFF: str = "off"
FILTER_PRESETS: Dict[str, Tuple[str, float]] = {
    FILTER_OFF: ("", 1.0),
    "bass boost": ("bass=g=9:f=100:w=0.6,alimiter=limit=0.95", 1.0),
    "nightcore": ("aresample=48000,asetrate=60000,aresample=48000", 1.25),
    "slowed": ("aresample=48000,asetrate=38400,aresample=48000,aecho=0.8:0.85:70:0.25", 0.8),
}


def filter_chain(name: str) -> str:
    return FILTER_PRESETS.get(name, FILTER_PRESETS[FILTER_OFF])[0]


def filter_rate(name: str) -> float:
    return FILTER_PRESETS.get(name, FILTER_PRESETS[FILTER_OFF])[1]


def normalise_filter(name: Optional[str]) -> Optional[str]:
    key = " ".join((name or "").lower().split())
    return key if key in FILTER_PRESETS else None


class NothingLeftToPlay(ValueError):
    pass


class FailedSongs:
    def __init__(self) -> None:
        self.reasons: List[str] = []
        self.titles: List[str] = []
        self.waiting: Optional[int] = None
        self.message: Optional[discord.Message] = None
        self.telling: asyncio.Lock = asyncio.Lock()

    def add(self, title: str, reason: str) -> bool:
        self.titles.append(title)
        self.reasons.append(re.sub(r"^\[[^]]+\] \S+: ", "", reason))
        latest = self.reasons[-FAILURES_IN_A_ROW:]
        return len(latest) == FAILURES_IN_A_ROW and len(set(latest)) == 1


class WaitingSong:
    def __init__(self, count: int) -> None:
        self.count = count
        self.dropped_by: Optional[str] = None


class GuildPlayer:
    def __init__(self, guild_id: int) -> None:
        self.guild_id = guild_id
        self.queue: Deque[Track] = deque()
        self.current: Optional[Track] = None
        self.loop_mode: LoopMode = LoopMode.OFF
        self.volume: float = DEFAULT_VOLUME
        self.idle_task: Optional[asyncio.Task] = None
        self.retry: Optional[asyncio.Task] = None
        self.source_end: List[float] = []
        self.lock: asyncio.Lock = asyncio.Lock()
        self.skip_requested: bool = False
        self.history: Deque[Track] = deque(maxlen=MAX_HISTORY)
        self.back_requested: bool = False
        self.speech: Optional[mixer.SpeechQueue] = None
        self.speech_only: bool = False
        self.speech_turn: asyncio.Lock = asyncio.Lock()
        self.duck: float = mixer.DEFAULT_DUCK
        self.on_hold_done: Optional[Callable[[], None]] = None
        self.text_channel_id: Optional[int] = None
        self.now_playing_msg: Optional[discord.Message] = None
        self.last_played: Optional[Track] = None
        self.started_at: Optional[float] = None
        self.paused_at: Optional[float] = None
        self.voice_lost_at: Optional[float] = None
        self.seek_offset: float = 0.0
        self.filter_name: str = FILTER_OFF
        self.active_filter: str = FILTER_OFF
        self.times_cut_off: int = 0
        self.waiting_for_network: bool = False
        self.generation: int = 0
        self.autoplay_lookup: Optional[object] = None
        self.skip_votes: Set[int] = set()
        self.play_id: int = 0
        self.pending_requests: int = 0
        self.play_turns: Set["asyncio.Future[None]"] = set()
        self.waiting_songs: Set[WaitingSong] = set()
        self.leaving: bool = False
        self.failed: FailedSongs = FailedSongs()

    def new_play(self) -> None:
        self.play_id += 1
        self.failed = FailedSongs()
        self.skip_votes.clear()
        self.skip_requested = False

    def begin_autoplay_lookup(self) -> object:
        self.autoplay_lookup = token = object()
        return token

    def supersede_autoplay_lookup(self) -> bool:
        if self.autoplay_lookup is None:
            return False
        self.autoplay_lookup = None
        self.current = None
        return True

    def take_over_retry(self) -> None:
        if self.retry is not None and self.retry is not asyncio.current_task():
            self.retry.cancel()
        self.retry = None

    @contextmanager
    def request_pending(self) -> Iterator[None]:
        self.pending_requests += 1
        try:
            yield
        finally:
            self.pending_requests -= 1

    @contextmanager
    def play_turn(self) -> Iterator[Callable[..., Coroutine[Any, Any, None]]]:
        earlier = set(self.play_turns)
        loop = asyncio.get_running_loop()
        turn = loop.create_future()
        self.play_turns.add(turn)

        def release() -> None:
            if not turn.done():
                turn.set_result(None)
                self.play_turns.discard(turn)

        expiry = loop.call_later(PLAY_ORDER_WAIT, release)

        async def wait_for_earlier(
                on_wait: Optional[Callable[[], Coroutine[Any, Any, None]]] = None) -> None:
            if all(done.done() for done in earlier):
                return
            if on_wait is not None:
                await on_wait()
            await asyncio.wait(earlier)

        try:
            yield wait_for_earlier
        finally:
            expiry.cancel()
            release()

    @contextmanager
    def waiting_song(self, count: int) -> Iterator[WaitingSong]:
        song = WaitingSong(count)
        self.waiting_songs.add(song)
        try:
            yield song
        finally:
            self.waiting_songs.discard(song)

    def drop_waiting_songs(self, reason: str) -> int:
        songs, self.waiting_songs = self.waiting_songs, set()
        for song in songs:
            song.dropped_by = reason
        return sum(song.count for song in songs)

    def cancel_idle(self) -> None:
        if self.idle_task is not None and not self.idle_task.done():
            self.idle_task.cancel()
        self.idle_task = None

    @property
    def rate(self) -> float:
        return filter_rate(self.active_filter)

    def mark_started(self, offset: float = 0.0, now: Optional[float] = None) -> None:
        self.started_at = time.monotonic() if now is None else now
        self.paused_at = self.voice_lost_at = None
        self.seek_offset = max(0.0, offset)

    def mark_paused(self, now: Optional[float] = None) -> None:
        if self.started_at is not None and self.paused_at is None:
            self.paused_at = time.monotonic() if now is None else now

    def mark_resumed(self, now: Optional[float] = None) -> None:
        frozen_at = self.frozen_at
        if self.paused_at is None or self.started_at is None or frozen_at is None:
            return
        self.paused_at = None
        if self.voice_lost_at is not None:
            self.voice_lost_at = frozen_at
        else:
            self.started_at += (time.monotonic() if now is None else now) - frozen_at

    @property
    def frozen_at(self) -> Optional[float]:
        return min((t for t in (self.paused_at, self.voice_lost_at) if t is not None), default=None)

    def mark_voice_lost(self, now: float) -> None:
        if self.voice_lost_at is None:
            self.voice_lost_at = now

    def mark_voice_back(self, now: float) -> None:
        frozen_at = self.frozen_at
        if self.voice_lost_at is None or self.started_at is None or frozen_at is None:
            return
        self.voice_lost_at = None
        if self.paused_at is not None:
            self.paused_at = frozen_at
        else:
            self.started_at += now - frozen_at

    def mark_stopped(self) -> None:
        self.started_at = None
        self.paused_at = self.voice_lost_at = None
        self.seek_offset = 0.0
        self.source_end = []
        self.active_filter = FILTER_OFF

    def position(self, now: Optional[float] = None) -> float:
        if self.source_end:
            return self.source_end[0]
        return elapsed_seconds(self.started_at, self.frozen_at, self.seek_offset,
                               time.monotonic() if now is None else now, self.rate)

    def was_cut_off(self) -> bool:
        track, position = self.current, self.position()
        return (track is not None and track.duration is not None and not track.is_local
                and not self.skip_requested and not self.back_requested
                and self.times_cut_off < CUT_OFF_LIMIT
                and self.started_at is not None and position >= self.seek_offset + CUT_OFF_PROGRESS
                and position < track.duration - CUT_OFF_MARGIN)

    def play_rest_of_current(self) -> None:
        if self.current is not None:
            self.current.resume_at = self.position()
            self.queue.appendleft(self.current)
            self.current = None
            self.mark_stopped()

    def stop_all(self) -> None:
        if self.speech is not None:
            self.speech.clear()
        self.speech_only = False
        if self.current is not None and not (self.history and self.history[-1] is self.current):
            self.history.append(self.current)
        self.queue.clear()
        self.drop_waiting_songs("stopped")
        self.loop_mode = LoopMode.OFF
        self.skip_requested = False
        self.back_requested = False
        self.current = None
        self.new_play()
        self.generation += 1

    def reset(self) -> None:
        self.cancel_idle()
        self.stop_all()
        self.autoplay_lookup = None
        self.now_playing_msg = None
        self.last_played = None
        self.history.clear()
        self.filter_name = FILTER_OFF
        self.mark_stopped()


class MusicManager:
    def __init__(self, speech: bool = False, duck: float = mixer.DEFAULT_DUCK,
                 on_hold_done: Optional[Callable[[int], None]] = None,
                 saved_volume: Optional[Callable[[int], Optional[float]]] = None) -> None:
        self.players: Dict[int, GuildPlayer] = {}
        self.saved_volume = saved_volume
        self.speech = speech
        self.duck = duck
        self.on_hold_done = on_hold_done

    def player_for(self, guild_id: int) -> GuildPlayer:
        if guild_id not in self.players:
            self.players[guild_id] = self._new_player(guild_id)
        return self.players[guild_id]

    def _new_player(self, guild_id: int) -> GuildPlayer:
        player = GuildPlayer(guild_id)
        volume = self.saved_volume(guild_id) if self.saved_volume is not None else None
        if volume is not None:
            player.volume = volume
        if self.speech:
            player.speech = mixer.SpeechQueue()
            player.duck = self.duck
            if self.on_hold_done is not None:
                callback = self.on_hold_done
                player.on_hold_done = lambda: callback(guild_id)
        return player

    def cleanup(self, guild_id: int) -> None:
        player = self.players.pop(guild_id, None)
        if player is not None:
            player.reset()


def starts_immediately(queue_len_after_add: int, playing: bool) -> bool:
    return not playing and queue_len_after_add == 1


def track_to_dict(track: Track) -> Dict[str, Any]:
    return {
        "title": track.title,
        "query": track.query,
        "duration": track.duration,
        "requested_by": track.requested_by,
        "is_local": track.is_local,
        "thumbnail": track.thumbnail,
        "requester_id": track.requester_id,
        "is_autoplay": track.is_autoplay,
    }


def track_from_dict(data: Dict[str, Any]) -> Optional[Track]:
    if not isinstance(data, dict):
        return None
    title = data.get("title")
    query = data.get("query")
    if not isinstance(title, str) or not isinstance(query, str) or not title or not query:
        return None

    duration = data.get("duration")
    if not isinstance(duration, int) or duration < 0:
        duration = None
    requested_by = data.get("requested_by")
    if not isinstance(requested_by, str) or not requested_by:
        requested_by = "unknown"
    thumbnail = data.get("thumbnail")
    if not isinstance(thumbnail, str) or not thumbnail:
        thumbnail = None

    requester_id = data.get("requester_id")
    if isinstance(requester_id, bool) or not isinstance(requester_id, int):
        requester_id = None
    is_autoplay = bool(data.get("is_autoplay")) or (
        requester_id is None and requested_by == AUTOPLAY_REQUESTER)

    return Track(title=title, query=query, duration=duration,
                 requested_by=requested_by, is_local=bool(data.get("is_local")),
                 thumbnail=thumbnail, requester_id=requester_id, is_autoplay=is_autoplay)


def loop_mode_from(value: Any) -> LoopMode:
    try:
        return LoopMode(str(value).strip().lower())
    except (ValueError, AttributeError):
        return LoopMode.OFF


def clamp_bitrate(bitrate: Optional[int]) -> Optional[int]:
    if bitrate is None:
        return None
    return max(1, min(int(bitrate), MAX_OPUS_BITRATE))


def seek_before_options(start_at: float, source: str = "") -> str:
    parts = []
    if start_at > 0:
        parts.append(f"-ss {start_at:.3f}")
    parts.append(FFMPEG_BEFORE_OPTIONS)
    if source.lower().startswith(("http://", "https://")):
        parts.append(FFMPEG_RECONNECT_OPTIONS)
    return " ".join(parts)


def source_options(filter_name: str = FILTER_OFF) -> str:
    chain = filter_chain(filter_name)
    return f"{FFMPEG_OPTIONS} -af {chain}" if chain else FFMPEG_OPTIONS


def probe_codec(source: str, executable: str) -> Tuple[Optional[str], Optional[int]]:
    try:
        said = subprocess.run(
            [executable, "-nostdin", "-hide_banner", "-i", source], stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=FIRST_FRAME_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        raise asyncio.TimeoutError("the stream sent nothing") from None
    codec = re.search(r"Stream #0.*?Audio: (\w+)", said)
    bitrate = re.search(r"(\d+) kb/s", said, re.IGNORECASE)
    return codec and codec[1], bitrate and max(int(bitrate[1]), MAX_OPUS_BITRATE)


async def build_source(
    stream_url: str, volume: float, ffmpeg: Optional[str], start_at: float = 0.0,
    filter_name: str = FILTER_OFF,
) -> discord.AudioSource:
    executable = ffmpeg or "ffmpeg"
    before = seek_before_options(start_at, stream_url)
    options = source_options(filter_name)

    if volume >= OPUS_PASSTHROUGH_THRESHOLD and not filter_chain(filter_name):
        try:
            codec, bitrate = await asyncio.get_running_loop().run_in_executor(
                None, probe_codec, stream_url, executable)
            return discord.FFmpegOpusAudio(
                stream_url,
                codec=codec,
                bitrate=clamp_bitrate(bitrate),
                executable=executable,
                before_options=before,
                options=f"{options} {FFMPEG_COPY_SEEK_OPTIONS}" if start_at > 0 else options,
            )
        except asyncio.TimeoutError:
            raise
        except Exception as e:  # boundary: not every probe failure is typed, and PCM still works
            log_failure("Opus probe failed, using PCM", e,
                        lookup_errors() + (discord.ClientException,), level=logging.WARNING, logger=log)

    source = discord.FFmpegPCMAudio(
        stream_url,
        executable=executable,
        before_options=before,
        options=options,
    )
    return discord.PCMVolumeTransformer(source, volume=volume)


def _read_past_headers(source: discord.AudioSource) -> bytes:
    while True:
        frame = source.read()
        if not frame.startswith(OPUS_HEADERS):
            return frame


def _put_back(source: discord.AudioSource, frame: bytes) -> None:
    def read_again() -> bytes:
        del source.read
        return frame

    source.read = read_again


def _reached_the_end(source: discord.AudioSource) -> bool:
    process = getattr(getattr(source, "original", source), "_process", None)
    try:
        return process is not None and process.wait(1) == 0
    except subprocess.TimeoutExpired:
        return False


def _starts_with_sound(source: discord.AudioSource) -> bool:
    frame = _read_past_headers(source)
    if frame:
        _put_back(source, frame)
    elif _reached_the_end(source):
        raise NothingLeftToPlay("there is no sound from that position on")
    return bool(frame)


async def _source_with_sound(track: Track, volume: float, start_at: float,
                             filter_name: str) -> Optional[discord.AudioSource]:
    stream_url = await resolve_stream_url(track)
    source = await build_source(stream_url, volume, find_ffmpeg(), start_at, filter_name)
    sound = False
    try:
        sound = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(
            None, _starts_with_sound, source), FIRST_FRAME_TIMEOUT)
    finally:
        if not sound:
            _discard(source)
    return source if sound else None


async def prepare_source(
    track: Track, volume: float, start_at: float = 0.0, filter_name: str = FILTER_OFF,
    wanted: Callable[[], bool] = lambda: True,
) -> Optional[discord.AudioSource]:
    for _ in range(1 if track.is_local else STREAM_LOOKUPS):
        try:
            source = await _source_with_sound(track, volume, start_at, filter_name)
        except Exception:       # boundary: a failure only matters while the song is wanted
            if wanted():
                raise
            return None
        if source is not None:
            return source
        if not wanted():
            return None
        log.warning(f"FFmpeg got no sound for {track.title}")
    raise ValueError("no sound came out of it")


def _discard(source: Optional[discord.AudioSource]) -> None:
    if source is None:
        return
    try:
        source.cleanup()
    except Exception:       # boundary: releasing a source that never played is best effort
        log.debug("Could not release an unused audio source", exc_info=True)


def _drop_heard_frames(source: discord.AudioSource, position: float, step: float,
                       heard: Callable[[], float], wanted: Callable[[], bool], end_from: float) -> float:
    dropped = 0
    while wanted() and position + dropped * step < heard():
        if not source.read():
            if position + dropped * step < end_from or not _reached_the_end(source):
                raise ValueError("the new stream broke off")
            break
        dropped += 1
    return position + dropped * step


async def _catch_up(source: discord.AudioSource, position: float, step: float,
                    heard: Callable[[], float], wanted: Callable[[], bool], end_from: float) -> float:
    caught_up = False
    try:
        position = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(
            None, _drop_heard_frames, source, position, step, heard, wanted, end_from), FIRST_FRAME_TIMEOUT)
        caught_up = True
    finally:
        if not caught_up:
            _discard(source)
    return position


def _start(voice_client: discord.VoiceClient, player: GuildPlayer, track: Track,
           source: discord.AudioSource, on_finished: Callable[[Optional[Exception]], None],
           start_at: float, filter_name: str = FILTER_OFF) -> None:
    player.current = track
    player.cancel_idle()
    if player.speech is not None:
        if player.speech_only:
            player.speech_only = False
            voice_client.stop()
        source = mixer.Mixer(source, player.speech, player.duck, player.on_hold_done)
    source_end: List[float] = []

    def finished(error: Optional[Exception]) -> None:
        source_end.append(player.position())
        on_finished(error)

    voice_client.play(source, after=finished)
    player.active_filter = filter_name
    player.mark_started(start_at)
    player.source_end = source_end
    log.info(f"Now playing: {track.title}"
             + (f" (from {format_duration(int(start_at))})" if start_at else "")
             + (f" [{filter_name}]" if filter_chain(filter_name) else ""))


async def play_track(
    voice_client: discord.VoiceClient,
    player: GuildPlayer,
    track: Track,
    on_finished: Callable[[Optional[Exception]], None],
    start_at: float = 0.0,
) -> bool:
    generation = player.generation
    filter_name = player.filter_name
    source = await prepare_source(track, player.volume, start_at, filter_name,
                                  lambda: player.generation == generation)
    if source is None or player.generation != generation:
        _discard(source)
        log.info(f"Not starting {track.title}: playback was stopped while it loaded")
        return False
    _start(voice_client, player, track, source, on_finished, start_at, filter_name)
    if start_at == 0:
        player.times_cut_off = 0
    player.new_play()
    return True


async def restart_at(
    voice_client: discord.VoiceClient,
    player: GuildPlayer,
    track: Track,
    on_finished: Callable[[Optional[Exception]], None],
    position: float,
    catch_up: bool = False,
) -> bool:
    generation = player.generation
    filter_name = player.filter_name
    if player.skip_requested:
        log.info(f"Not seeking {track.title}: it was already skipped")
        return False

    def wanted() -> bool:
        return player.generation == generation and not player.skip_requested

    source = await prepare_source(track, player.volume, position, filter_name, wanted)
    if source is not None and catch_up:
        step = discord.opus.Encoder.FRAME_LENGTH / 1000 * filter_rate(filter_name)
        end_from = track.duration - CUT_OFF_MARGIN if track.duration else 0.0
        position = await _catch_up(source, position, step, player.position, wanted, end_from)
    if player.generation != generation:
        _discard(source)
        log.info(f"Not seeking {track.title}: playback was stopped while it loaded")
        return False
    if source is None or player.skip_requested:
        _discard(source)
        log.info(f"Not seeking {track.title}: it was skipped while the new source loaded")
        return False
    if not voice_client.is_connected():
        _discard(source)
        raise discord.ClientException("voice dropped while the new source loaded")
    was_paused = music_paused(voice_client)
    voice_client.stop()
    _start(voice_client, player, track, source, on_finished, position, filter_name)
    player.times_cut_off = 0
    if was_paused:
        voice_client.pause()
        player.mark_paused()
    return True


def music_active(voice_client: Optional[discord.VoiceClient], player: GuildPlayer) -> bool:
    return (voice_client is not None and not player.speech_only
            and (voice_client.is_playing() or voice_client.is_paused()))


def music_paused(voice_client: Optional[discord.VoiceClient]) -> bool:
    return mixer.music_paused(voice_client)


def pause_music(voice_client: discord.VoiceClient, player: GuildPlayer) -> bool:
    if not music_active(voice_client, player) or music_paused(voice_client):
        return False
    voice_client.pause()
    player.mark_paused()
    return True


def resume_music(voice_client: discord.VoiceClient, player: GuildPlayer) -> bool:
    held = mixer.mixer_of(voice_client)
    if held is not None and held.hold_music:
        held.hold_music = False
    elif music_active(voice_client, player) and voice_client.is_paused():
        voice_client.resume()
    else:
        return False
    player.mark_resumed()
    return True


_background: Set["asyncio.Task[Any]"] = set()


def spawn(coro: Coroutine[Any, Any, Any]) -> "asyncio.Task[Any]":
    task = asyncio.ensure_future(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


def make_after_callback(
    loop: asyncio.AbstractEventLoop,
    advance: Callable[[], Coroutine[Any, Any, None]],
) -> Callable[[Optional[Exception]], None]:
    def _after(error: Optional[Exception]) -> None:
        if error:
            log.error(f"Playback error: {error}")
        try:
            loop.call_soon_threadsafe(lambda: spawn(advance()))
        except RuntimeError as e:
            log.warning(f"Could not schedule next track: {e}")

    return _after
