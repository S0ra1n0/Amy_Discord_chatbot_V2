# music.py
"""Music playback: track resolution, per-guild queues, and the playback engine."""

import logging
import asyncio
import os
import random
import re
import time
import shutil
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

#----Configuration------
# -nostdin stops FFmpeg competing for the console; the reconnect flags keep a stream
# alive through transient network drops instead of ending the track. All verified
# supported by FFmpeg 9.x.
FFMPEG_BEFORE_OPTIONS: str = "-nostdin"
# The reconnect flags are options of FFmpeg's HTTP protocol, not general input options.
# Passing them for a local file makes FFmpeg exit with "Option reconnect not found" before
# it opens anything - the source still constructs, then yields silence, so /play a local
# file failed with no error anywhere. They are only added for http(s) sources now.
FFMPEG_RECONNECT_OPTIONS: str = (
    "-reconnect 1 -reconnect_streamed 1 -reconnect_on_network_error 1 "
    "-reconnect_delay_max 5"
)
FFMPEG_OPTIONS: str = "-vn"

IDLE_DISCONNECT_DELAY: int = 300  # Leave 5 minutes after the queue runs dry
MAX_HISTORY: int = 20   # how far /previous can walk back; in memory, so a restart clears it
MAX_QUEUE_SIZE: int = 100
MAX_PLAYLIST_TRACKS: int = 50  # Cap one playlist so it can't monopolise the queue
SEARCH_RESULTS: int = 5        # Options offered by /search (Discord allows 25 max)
QUEUE_PAGE_SIZE: int = 10

# Emoji used in queue listings, as escapes so the source stays ASCII-safe
NOW_PLAYING_PREFIX: str = "🎵"  # musical note
LOOP_PREFIX: str = "🔁"        # repeat arrows

# Full volume by default so playback can take the cheap opus-passthrough path (see
# build_source). Listeners can still adjust Amy per-user in Discord's own volume slider.
DEFAULT_VOLUME: float = 1.0
# At/above this, volume is effectively unchanged, so no PCM transform is needed
OPUS_PASSTHROUGH_THRESHOLD: float = 0.99
# Seeking to the very end just ends the track, which is a confusing way to spell /skip.
SEEK_END_MARGIN: int = 2
# libopus refuses anything above this (kbps). Lossless local files probe far higher - a WAV
# reports 1536 - and handing that straight to the encoder makes it fail to open, so the
# track plays as silence with the error buried in FFmpeg's stderr.
MAX_OPUS_BITRATE: int = 512


def get_music_dir() -> Optional[str]:
    """The directory local playback is restricted to, or None if the feature is off."""
    raw = os.getenv("MUSIC_DIR")
    if not raw:
        return None
    path = os.path.realpath(raw)
    return path if os.path.isdir(path) else None


def resolve_local_path(query: str) -> Optional[str]:
    """
    Resolve `query` to a file inside MUSIC_DIR, or None if it isn't one.

    Local playback is opt-in and sandboxed on purpose. Treating any /play argument as a
    possible filesystem path would let any member of the server probe the host for files
    (including .env) and have FFmpeg open them. realpath() collapses ".." and symlinks
    before the containment check, so escaping the directory isn't possible, and an
    absolute path outside it is rejected too.
    """
    base = get_music_dir()
    if base is None:
        return None
    candidate = os.path.realpath(os.path.join(base, query))
    if candidate != base and not candidate.startswith(base + os.sep):
        return None
    return candidate if os.path.isfile(candidate) else None


def find_ffmpeg() -> Optional[str]:
    """
    Locate the FFmpeg binary.

    Prefers an explicit FFMPEG_PATH from .env, then falls back to PATH. The explicit
    option matters on Windows, where a fresh install updates PATH but already-running
    processes keep the stale copy until they restart.
    """
    explicit = os.getenv("FFMPEG_PATH")
    if explicit and os.path.isfile(explicit):
        return explicit
    return shutil.which("ffmpeg")
#--------------------------------------


class LoopMode(Enum):
    OFF = "off"
    TRACK = "track"
    QUEUE = "queue"


@dataclass
class Track:
    """
    A queued item. `query` is resolved to a playable stream URL at play time, not at
    enqueue time - YouTube stream URLs expire after a few hours, so resolving a long
    queue up front would leave later tracks pointing at dead links.
    """
    title: str
    query: str
    duration: Optional[int] = None
    requested_by: str = "unknown"
    is_local: bool = False
    thumbnail: Optional[str] = None
    # Who queued it, by id: a display name changes on rename and anyone can be called
    # "Autoplay". None for rows saved before ids were stored. `requested_by` is for display.
    requester_id: Optional[int] = None
    is_autoplay: bool = False


#----Pure Helpers (no Discord/network, unit testable)------
def is_requester(track: Track, user_id: int, user_name: str) -> bool:
    """
    Whether this user queued `track`. By id when the track has one (rename-safe), else by
    name (a row saved before ids were stored). An Autoplay track is owned by nobody, whatever
    name a person has.
    """
    if track.is_autoplay:
        return False
    if track.requester_id is not None:
        return track.requester_id == user_id
    return track.requested_by == user_name



def format_duration(seconds: Optional[int]) -> str:
    """Render seconds as m:ss, or h:mm:ss past an hour. Unknown durations show as '?:??'."""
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
    """
    Pick the next track, applying the loop mode. Mutates `queue`.

    OFF   - drop the finished track, take the next one
    TRACK - replay the finished track
    QUEUE - send the finished track to the back, take the next one

    `force_next` is set when the user explicitly asked to skip. Without it, TRACK loop
    would replay the same song and /skip would appear to do nothing. QUEUE rotation is
    still honoured on a skip, so a skipped track returns later in the cycle.
    """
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
    """
    advance_queue, plus remembering what was left behind for /previous.

    The track being left goes on `history` only when playback actually moves on - not when
    TRACK loop replays it. When `going_back`, step_back has already arranged the queue
    (previous track first, the interrupted one right after), so the front is simply taken:
    recording `current` then would make a second /previous bounce back to it instead of
    walking further back, and QUEUE loop would add a duplicate of it to the rotation.
    """
    if going_back:
        if queue:
            return queue.popleft()
        # The queue was emptied between /previous and this advance (a /clearqueue landing
        # in between). step_back had moved the interrupted track into the queue, so it is
        # now in neither place - record it, or no /previous could ever reach it again.
        if current is not None:
            history.append(current)
        return None
    nxt = advance_queue(current, queue, mode, force_next=force_next)
    if current is not None and nxt is not current:
        history.append(current)
    return nxt


def step_back(current: Optional[Track], queue: Deque[Track],
              history: Deque[Track]) -> Optional[Track]:
    """
    Arrange the queue so the previous track plays next. Returns it, or None if there's none.

    `current` (what's playing now, or None if nothing is) goes back to the front, right after
    the previous track, so going back never loses the song that was interrupted. In QUEUE loop
    the previous track was also rotated into the queue when it finished; that copy is removed
    so going back doesn't leave it in the rotation twice.
    """
    if not history:
        return None
    prev = history.pop()
    # The same Track object can only be in the queue because QUEUE loop rotated it there.
    # It isn't necessarily last: anything /play-ed since sits behind it. Remove the copy
    # nearest the back, by identity - a separately queued request for the same song is a
    # different object and stays.
    for i in range(len(queue) - 1, -1, -1):
        if queue[i] is prev:
            del queue[i]
            break
    if current is not None:
        queue.appendleft(current)
    queue.appendleft(prev)
    return prev


def total_pages(queue_len: int, page_size: int = QUEUE_PAGE_SIZE) -> int:
    """How many pages a queue of this length spans. Always at least 1."""
    if queue_len <= 0:
        return 1
    return (queue_len + page_size - 1) // page_size


def clamp_page(page: int, queue_len: int, page_size: int = QUEUE_PAGE_SIZE) -> int:
    """Clamp a requested page number into the valid range."""
    if page < 1:
        return 1
    return min(page, total_pages(queue_len, page_size))


def remove_at(queue: Deque[Track], index: int) -> Optional[Track]:
    """
    Remove the track at 1-based position `index` and return it.
    Returns None if the position doesn't exist, so callers can report a clean error.
    """
    if index < 1 or index > len(queue):
        return None
    items = list(queue)
    track = items.pop(index - 1)
    queue.clear()
    queue.extend(items)
    return track


def peek_at(queue: Deque[Track], index: int) -> Optional[Track]:
    """Look at the track at 1-based position `index` without removing it."""
    if index < 1 or index > len(queue):
        return None
    return list(queue)[index - 1]


def shuffle_queue(queue: Deque[Track]) -> None:
    """Randomise the pending queue in place. The currently playing track is untouched."""
    items = list(queue)
    random.shuffle(items)
    queue.clear()
    queue.extend(items)


def drop_before(queue: Deque[Track], index: int) -> int:
    """
    Drop everything before 1-based position `index` (used by /skipto).
    Returns how many tracks were discarded; 0 if the position is invalid.
    """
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
    """
    Human-readable queue listing for /queue, one page at a time.

    Positions shown are absolute (page 2 starts at 11) so the numbers line up with
    what /remove and /skipto expect.
    """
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
    """Sum queue duration, or None if any track's length is unknown."""
    total = 0
    for track in queue:
        if track.duration is None:
            return None
        total += track.duration
    return total
#--------------------------------------


#----Track Resolution------
# yt-dlp types its params as a TypedDict; this is an open options bag, so keep it untyped
YTDL_OPTIONS: Any = {
    # Prefer an opus stream so build_source can copy it through untouched
    "format": "bestaudio[acodec=opus]/bestaudio/best",
    "noplaylist": True,
    "quiet": True,
    "no_warnings": True,
    "default_search": "ytsearch",
    "ignoreerrors": True,
    "skip_download": True,
}


# Playlist lookups run "flat": metadata only, no per-video resolution, so a 50-track
# playlist costs one request instead of fifty. Stream URLs are still resolved lazily at
# play time by resolve_stream_url, which is what keeps expiring links from piling up.
YTDL_FLAT_OPTIONS: Any = dict(
    YTDL_OPTIONS,
    noplaylist=False,
    extract_flat=True,
    ignoreerrors=True,
)


def is_playlist_url(query: str) -> bool:
    """
    True only for a genuine playlist URL.

    A share link like watch?v=VIDEO&list=PLAYLIST carries a list id but is a request for
    that one video, so it deliberately returns False - otherwise pasting an ordinary
    YouTube link could dump hundreds of tracks into the queue.
    """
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
        return False        # watch?v=VIDEO&list=... -> that one video
    # youtu.be/VIDEO?list=... carries the video id in the path, not a "v" param
    if parsed.netloc.lower().endswith("youtu.be") and parsed.path.strip("/"):
        return False
    return True


def _ytdl_extract_flat(url: str, first: Optional[int] = None) -> Dict[str, Any]:
    """
    Blocking flat playlist lookup. Always called through an executor. `first` stops after
    that many entries: a YouTube Mix is endless (2,000+ entries, ~25s to page through).
    """
    import yt_dlp

    options: Any = YTDL_FLAT_OPTIONS if first is None else dict(YTDL_FLAT_OPTIONS, playlistend=first)
    with yt_dlp.YoutubeDL(options) as ydl:
        raw = ydl.extract_info(url, download=False)
    if raw is None:
        raise ValueError("no result")
    return dict(raw)


def _ytdl_extract(query: str) -> Dict[str, Any]:
    """Blocking yt-dlp lookup. Always called through an executor."""
    import yt_dlp

    with yt_dlp.YoutubeDL(YTDL_OPTIONS) as ydl:
        raw = ydl.extract_info(query, download=False)
    if raw is None:
        raise ValueError("no result")
    info: Dict[str, Any] = dict(raw)
    # A search returns a playlist wrapper; take the first entry
    if "entries" in info:
        entries = [e for e in info["entries"] if e]
        if not entries:
            raise ValueError("no result")
        info = dict(entries[0])
    return info


async def resolve_metadata(query: str, requested_by: str,
                           requester_id: Optional[int] = None) -> Track:
    """
    Build a Track from a query, URL, or local file path.
    Only fetches title/duration - the stream URL is resolved later, at play time.
    """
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
        # Prefer the canonical page URL so re-resolution at play time stays valid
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
    """
    Resolve a playlist URL into Tracks.

    Returns (playlist_title, tracks, skipped). `skipped` counts both entries yt-dlp
    could not read (private, deleted, age-gated) and those cut by `limit`, so the caller
    can tell the user exactly what did not load.
    """
    loop = asyncio.get_running_loop()
    info = await loop.run_in_executor(None, _ytdl_extract_flat, url)

    raw_entries = info.get("entries") or []
    usable = []
    unavailable = 0
    for entry in raw_entries:
        if not entry:
            unavailable += 1          # ignoreerrors turns failed entries into None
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
    """
    Return the top `limit` search hits so the user can choose, rather than /play silently
    taking the first one. Uses the flat extractor, so all results cost a single request.
    """
    loop = asyncio.get_running_loop()
    info = await loop.run_in_executor(
        None, _ytdl_extract_flat, f"ytsearch{int(limit)}:{query}"
    )

    tracks: List[Track] = []
    for entry in (info.get("entries") or []):
        if not entry:
            continue                      # ignoreerrors turns a failed hit into None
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


#----Autoplay------
AUTOPLAY_REQUESTER: str = "Autoplay"   # shown on the now-playing card
AUTOPLAY_TIMEOUT: float = 20.0         # the Mix lookup; past this, Amy just finishes
AUTOPLAY_CANDIDATES: int = 15          # how many Mix entries are considered
AUTOPLAY_MAX_SECONDS: int = 15 * 60    # a longer entry (a mix, a concert) is not autoplayed
AUTOPLAY_MIN_PLAYED: float = 10.0      # a song that ended sooner than this didn't really play
AUTOPLAY_ATTEMPTS: int = 3             # related songs tried (from one lookup) before giving up
_LIVE_STATUSES = ("is_live", "is_upcoming", "post_live")
_YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")


_lookup_errors: Optional[Tuple[type, ...]] = None


def lookup_errors() -> Tuple[type, ...]:
    """
    What a yt-dlp / FFmpeg lookup is EXPECTED to raise (see logs.log_failure). Resolved on
    first use: importing yt-dlp costs ~0.4 s, which the bot and most test suites never need
    until a lookup has actually run.
    """
    global _lookup_errors
    if _lookup_errors is None:
        from yt_dlp.utils import YoutubeDLError
        _lookup_errors = (YoutubeDLError, ValueError, OSError, asyncio.TimeoutError)
    return _lookup_errors


def youtube_video_id(url: str) -> Optional[str]:
    """
    The 11-character video id in a YouTube link, or None (not YouTube, a playlist or channel
    page, a plain search term). Handles watch?v=, youtu.be/, /shorts/, /embed/, /live/, with
    any extra parameters. The one place ids are read, so "recently played" compares like with
    like whatever form a track's `query` happens to be in.
    """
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
    """YouTube's auto-generated "Mix" playlist for a video (list=RD<id>): related songs."""
    return f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}"


def recent_video_ids(tracks: List[Optional[Track]]) -> Set[str]:
    """Video ids of the tracks given (None and non-YouTube tracks are ignored)."""
    ids: Set[str] = set()
    for track in tracks:
        if track is not None:
            vid = youtube_video_id(track.query)
            if vid:
                ids.add(vid)
    return ids


def autoplay_picks(candidates: List[Track], recent_ids: Set[str],
                   limit: int = AUTOPLAY_ATTEMPTS) -> List[Track]:
    """
    Up to `limit` candidates with a title and a YouTube id that were not played recently and
    are no longer than AUTOPLAY_MAX_SECONDS, in order (the first is the pick, the rest are
    spares if it won't start). An unknown duration is accepted: live streams are dropped
    earlier, in related_tracks, where the entry's live flags are still visible.
    """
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
    """The first of autoplay_picks, or None."""
    picks = autoplay_picks(candidates, recent_ids, 1)
    return picks[0] if picks else None


def played_enough(played: float, duration: Optional[int]) -> bool:
    """
    Whether a song that just ended really played: AUTOPLAY_MIN_PLAYED seconds, or - for a song
    shorter than that - nearly all of it. A stream FFmpeg can't read ends at once; without
    this, autoplay would chain through the Mix every few seconds, forever.
    """
    needed = AUTOPLAY_MIN_PLAYED
    if duration is not None:
        needed = min(needed, max(duration - 1.0, 0.0))
    return played >= needed


def should_autoplay(*, enabled: bool, last: Optional[Track], force_next: bool,
                    going_back: bool, humans: int, played: float) -> bool:
    """
    Whether an empty queue should be refilled with a related song rather than finishing.
    Only when a YouTube song ENDED on its own (`last` is what just finished: None after /stop,
    /leave and the Stop button, which clear it) with people listening, and the setting is on.
    A /skip of the user's own last song, or a /previous, that finds nothing next is the user
    choosing, so it finishes; a /skip of an AUTOPLAY song moves on to the next related one
    (the user never asked for it). Otherwise the song must have played `played_enough`
    seconds, so a track that can't be streamed doesn't chain through the Mix.
    """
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
    """
    Songs YouTube considers related to `seed`: its Mix, one flat request. Raises ValueError
    for a seed with no video id; yt-dlp and timeout errors propagate - the caller falls back
    to finishing. Entries come back as canonical watch URLs, so ids compare cleanly later.
    """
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
            continue                    # a live stream never ends: not for autoplay
        tracks.append(Track(
            title=title,
            query=f"https://www.youtube.com/watch?v={entry_id}",
            duration=entry.get("duration"),
            requested_by=requested_by,
            is_autoplay=True,
            thumbnail=entry.get("thumbnail"),
        ))
    return tracks
#--------------------------------------


async def resolve_stream_url(track: Track) -> str:
    """Resolve the actual playable URL. Called immediately before playback."""
    if track.is_local:
        # Re-check the sandbox now, not just when the track was queued. A track restored
        # from the saved queue carries an absolute path from a previous run; if MUSIC_DIR
        # has since been unset or moved, that path must not reach FFmpeg.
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
#--------------------------------------


#----Per-guild State------
#----Playback position (pure, unit tested)------
# Nothing tracked where a track was up to, which is why /seek, a progress bar and /replay
# were all impossible. Position is derived from wall-clock rather than read from FFmpeg:
# discord.py exposes no playback cursor, but it plays in real time, so elapsed time since
# the source started IS the position - as long as paused stretches are excluded and any
# seek offset is added back.

def elapsed_seconds(started_at: Optional[float], paused_at: Optional[float],
                    seek_offset: float, now: float, rate: float = 1.0) -> float:
    """
    How far into the track we are, in TRACK seconds.

    `started_at` is when the current source began, `paused_at` freezes the clock while
    paused, and `seek_offset` is where in the track that source was told to start. `rate` is
    the audio filter's speed (nightcore 1.25): the track advances `rate` seconds per wall
    second, so only the wall-clock part is scaled - the seek offset is already track time.
    """
    if started_at is None:
        return 0.0
    end = paused_at if paused_at is not None else now
    return max(0.0, seek_offset + (end - started_at) * rate)


def parse_timestamp(text: str) -> Optional[int]:
    """
    Read a position written as `90`, `1:30` or `1:02:03` into seconds.

    Returns None for anything unparseable, so the command can say so rather than seeking
    somewhere arbitrary. Minutes and seconds above 59 are rejected: "1:75" is a typo, and
    silently treating it as 2:15 would be worse than refusing.
    """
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
    """
    Keep a seek inside the track.

    Seeking past the end would just end the track, which is a confusing way to spell /skip,
    so stop a little short. Live streams have no duration and are left to FFmpeg.
    """
    target = max(0.0, target)
    if duration and duration > 0:
        return min(target, max(0.0, duration - SEEK_END_MARGIN))
    return target


def progress_bar(elapsed: float, duration: Optional[int], width: int = 18) -> str:
    """
    Render `1:03 ─────●──────── 4:20`.

    Without a known duration (live streams) there is no meaningful bar, so it shows the
    elapsed time alone rather than a misleading full one.
    """
    stamp = format_duration(int(elapsed))
    if not duration or duration <= 0:
        return f"{stamp} / live"

    fraction = min(1.0, max(0.0, elapsed / duration))
    filled = min(width - 1, int(fraction * width))
    bar = ("─" * filled) + "●" + ("─" * (width - 1 - filled))
    return f"{stamp} {bar} {format_duration(duration)}"


def end_timestamp(elapsed: float, duration: Optional[int], now: float,
                  rate: float = 1.0) -> Optional[int]:
    """
    Unix time at which the track will end, for Discord's live `<t:N:R>` markup.

    `elapsed` and `duration` are track seconds; the end in WALL time is the time left divided
    by `rate` (nightcore ends sooner, slowed later).

    None when the length is unknown (live stream) or the position is already at or past
    the end, so the card never promises a time it cannot keep.
    """
    if not duration or duration <= 0 or elapsed >= duration:
        return None
    return int(round(now + (duration - max(0.0, elapsed)) / (rate if rate > 0 else 1.0)))


#----Audio filters------
# /filter presets: name -> (FFmpeg -af chain, rate). `rate` is how fast the track moves
# through its own length (see elapsed_seconds). Music only: Amy's voice is mixed in AFTER
# the music source, so it never passes through these. Speed-changing presets resample to
# 48 kHz first, so asetrate always starts from a known rate whatever the file is, and back
# to 48 kHz after, which is what Discord wants. Chains verified against the FFmpeg here by
# feeding a sine tone through each: output length == input / rate (slowed is ~70 ms longer:
# the echo tail).
FILTER_OFF: str = "off"
FILTER_PRESETS: Dict[str, Tuple[str, float]] = {
    FILTER_OFF: ("", 1.0),
    # Low shelf +9 dB at 100 Hz, then a limiter so the boost can't clip
    "bass boost": ("bass=g=9:f=100:w=0.6,alimiter=limit=0.95", 1.0),
    # 48000 * 1.25 = 60000: speed and pitch up together
    "nightcore": ("aresample=48000,asetrate=60000,aresample=48000", 1.25),
    # 48000 * 0.8 = 38400, plus a light echo
    "slowed": ("aresample=48000,asetrate=38400,aresample=48000,aecho=0.8:0.85:70:0.25", 0.8),
}


def filter_chain(name: str) -> str:
    """The FFmpeg -af chain for a preset; "" for off or an unknown name."""
    return FILTER_PRESETS.get(name, FILTER_PRESETS[FILTER_OFF])[0]


def filter_rate(name: str) -> float:
    """How fast a preset moves through the track (1.0 for off or an unknown name)."""
    return FILTER_PRESETS.get(name, FILTER_PRESETS[FILTER_OFF])[1]


def normalise_filter(name: Optional[str]) -> Optional[str]:
    """A preset name as stored ("bass boost"), or None when `name` is not a preset."""
    key = " ".join((name or "").lower().split())
    return key if key in FILTER_PRESETS else None
#--------------------------------------


class GuildPlayer:
    def __init__(self, guild_id: int) -> None:
        self.guild_id = guild_id
        self.queue: Deque[Track] = deque()
        self.current: Optional[Track] = None
        self.loop_mode: LoopMode = LoopMode.OFF
        self.volume: float = DEFAULT_VOLUME
        self.idle_task: Optional[asyncio.Task] = None
        self.lock: asyncio.Lock = asyncio.Lock()
        # Set by /skip and /skipto, consumed by the next advance so an explicit skip
        # isn't swallowed by TRACK loop mode
        self.skip_requested: bool = False
        # Tracks that finished or were skipped, newest last, for /previous. Bounded so a long
        # session can't grow it forever.
        self.history: Deque[Track] = deque(maxlen=MAX_HISTORY)
        # Set by /previous, consumed by the next advance, like skip_requested
        self.back_requested: bool = False
        # Amy's voice (TTS). `speech` is None when TTS is off, and then nothing is wrapped
        # and playback is exactly as before. It lives here, not on the audio source, so
        # queued speech carries on across /skip. `speech_only` is True while the voice client
        # is playing Amy's voice with no track loaded - see music_active().
        self.speech: Optional[mixer.SpeechQueue] = None
        self.speech_only: bool = False
        # One utterance at a time: a second waits until the first is fully queued, so two
        # replies never interleave their sentences.
        self.speech_turn: asyncio.Lock = asyncio.Lock()
        self.duck: float = mixer.DEFAULT_DUCK
        self.on_hold_done: Optional[Callable[[], None]] = None
        # Where to post the now-playing card, and the live message itself. advance_playback
        # runs from the audio thread's callback and has no message context of its own.
        self.text_channel_id: Optional[int] = None
        self.now_playing_msg: Optional[discord.Message] = None
        self.last_played: Optional[Track] = None   # for the "finished" card once current clears
        # Playback position bookkeeping - see elapsed_seconds above
        self.started_at: Optional[float] = None
        self.paused_at: Optional[float] = None
        self.seek_offset: float = 0.0
        # Audio filter (/filter): a FILTER_PRESETS name, kept across songs until changed or
        # Amy leaves (reset); in memory only.
        self.filter_name: str = FILTER_OFF
        # The filter the playing source was BUILT with (set by _start). What the card shows
        # and what `rate` derives from; `filter_name` is only what the NEXT source will use
        # (they differ for the moment between a /filter and the restart that applies it).
        self.active_filter: str = FILTER_OFF
        # One-shot, set when a saved queue is restored so the first track picks up where it
        # left off. Consumed by the next advance, like skip_requested.
        self.resume_position: float = 0.0
        # Bumped whenever playback is deliberately stopped. Starting a track takes seconds
        # to resolve; a start that finds the generation moved on abandons itself rather
        # than undoing the stop.
        self.generation: int = 0
        # Set (to a fresh token) while autoplay's slow Mix lookup runs with the lock FREE; see
        # advance_playback. `current` still names the ended track meanwhile.
        self.autoplay_lookup: Optional[object] = None
        # Skip votes (Phase 3 of DJ_PLAN.md): the ids of who voted to skip THIS play of a song,
        # and a counter that moves on whenever a play starts (new_play), so a late recheck can
        # tell it is looking at the play that was voted on. In memory only.
        self.skip_votes: Set[int] = set()
        self.play_id: int = 0
        self.pending_requests: int = 0
        self.leaving: bool = False

    def new_play(self) -> None:
        """
        A song (or a /loop replay of it) just started: its skip votes start from zero, and a
        stale skip_requested goes (the advance consumed it before this; a skip that never
        reached an advance must not tag the next song).
        """
        self.play_id += 1
        self.skip_votes.clear()
        self.skip_requested = False

    def begin_autoplay_lookup(self) -> object:
        """Mark a lookup in flight and return its token (the lookup keeps it to re-check)."""
        self.autoplay_lookup = token = object()
        return token

    def supersede_autoplay_lookup(self) -> bool:
        """
        Another advance is taking over from a lookup in flight: clear its marker, so the lookup
        finds it gone and does nothing. Returns whether there was one. The lookup's advance
        already recorded the ended track (on `history`, and as `last_played`), so `current` is
        cleared: the advance then behaves like one on an idle player. Leaving it set made a
        loop mode replay it (TRACK) or rotate it (QUEUE) instead of playing what was queued.
        """
        if self.autoplay_lookup is None:
            return False
        self.autoplay_lookup = None
        self.current = None
        return True

    @contextmanager
    def request_pending(self) -> Iterator[None]:
        self.pending_requests += 1
        try:
            yield
        finally:
            self.pending_requests -= 1

    def cancel_idle(self) -> None:
        if self.idle_task is not None and not self.idle_task.done():
            self.idle_task.cancel()
        self.idle_task = None

    #----Position------
    @property
    def rate(self) -> float:
        """Track seconds per wall second of the source playing NOW (its active_filter's)."""
        return filter_rate(self.active_filter)

    def mark_started(self, offset: float = 0.0, now: Optional[float] = None) -> None:
        """A source just began playing, `offset` track seconds in (set active_filter first)."""
        self.started_at = time.monotonic() if now is None else now
        self.paused_at = None
        self.seek_offset = max(0.0, offset)

    def mark_paused(self, now: Optional[float] = None) -> None:
        """Freeze the clock. Ignored if already paused, so a double pause can't rewind."""
        if self.started_at is not None and self.paused_at is None:
            self.paused_at = time.monotonic() if now is None else now

    def mark_resumed(self, now: Optional[float] = None) -> None:
        """
        Unfreeze, discounting the time spent paused.

        Shifting `started_at` forward by the pause duration keeps the arithmetic in
        elapsed_seconds simple - there is no separate "time paused" total to maintain.
        """
        if self.paused_at is None or self.started_at is None:
            return
        moment = time.monotonic() if now is None else now
        self.started_at += moment - self.paused_at
        self.paused_at = None

    def mark_stopped(self) -> None:
        """Nothing is playing; position goes back to zero."""
        self.started_at = None
        self.paused_at = None
        self.seek_offset = 0.0
        self.active_filter = FILTER_OFF

    def position(self, now: Optional[float] = None) -> float:
        """TRACK seconds into the current track (not wall seconds), excluding paused time."""
        return elapsed_seconds(self.started_at, self.paused_at, self.seek_offset,
                               time.monotonic() if now is None else now, self.rate)

    def stop_all(self) -> None:
        """
        Forget what's playing and queued, and cancel any track still being prepared.

        The one place a deliberate stop happens - /stop and the Stop button used to repeat
        these lines separately, and the generation bump is what stops an in-flight start
        from bringing the music back.
        """
        if self.speech is not None:
            self.speech.clear()   # a deliberate stop silences Amy too
        self.speech_only = False
        # What was playing stays reachable: /previous after an accidental /stop brings it back.
        # While the next track loads, `current` still holds the one just left, which the
        # advance has already recorded - so skip it if it's the newest entry, or /previous
        # would bring the same song back twice.
        if self.current is not None and not (self.history and self.history[-1] is self.current):
            self.history.append(self.current)
        self.queue.clear()
        self.loop_mode = LoopMode.OFF
        self.skip_requested = False
        self.back_requested = False
        self.current = None
        self.resume_position = 0.0
        self.new_play()          # the play is over: its votes go with it
        self.generation += 1     # (a lookup in flight keeps its marker: it sees this and finishes)

    def reset(self) -> None:
        self.cancel_idle()
        self.stop_all()
        self.autoplay_lookup = None      # leaving ends a lookup in flight: it does nothing
        self.now_playing_msg = None
        self.last_played = None
        self.history.clear()      # leaving voice ends the session
        self.filter_name = FILTER_OFF   # /stop keeps the filter; leaving does not
        self.mark_stopped()


class MusicManager:
    def __init__(self, speech: bool = False, duck: float = mixer.DEFAULT_DUCK,
                 on_hold_done: Optional[Callable[[int], None]] = None) -> None:
        self.players: Dict[int, GuildPlayer] = {}
        self.speech = speech                    # TTS on: give each player a speech queue
        self.duck = duck
        self.on_hold_done = on_hold_done        # called with the guild id, from the audio thread

    def player_for(self, guild_id: int) -> GuildPlayer:
        if guild_id not in self.players:
            self.players[guild_id] = self._new_player(guild_id)
        return self.players[guild_id]

    def _new_player(self, guild_id: int) -> GuildPlayer:
        player = GuildPlayer(guild_id)
        if self.speech:
            player.speech = mixer.SpeechQueue()
            player.duck = self.duck
            if self.on_hold_done is not None:
                callback = self.on_hold_done
                player.on_hold_done = lambda: callback(guild_id)
        return player

    def cleanup(self, guild_id: int) -> None:
        """Drop all playback state for a guild. Safe to call when nothing is playing."""
        player = self.players.pop(guild_id, None)
        if player is not None:
            player.reset()
#--------------------------------------


#----Playback Engine------
def starts_immediately(queue_len_after_add: int, playing: bool) -> bool:
    """
    Whether a track just added to the queue will be the one that plays next.

    Only true when nothing is playing AND it is alone in the queue. With a backlog in front
    of it - a queue restored after a restart, say - the backlog's head plays first, so the
    reply must say "queued at #N" rather than "Loading <this track>".
    """
    return not playing and queue_len_after_add == 1


def track_to_dict(track: Track) -> Dict[str, Any]:
    """Flatten a Track for storage. Every field is already a plain scalar."""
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
    """
    Rebuild a Track from a stored row, or None if the row can't make one.

    Deliberately forgiving: a restored queue comes from a database that an older version
    wrote, and one unreadable row should cost that one track, not the whole restore. Only
    title and query are essential - a track with no query can never be played.
    """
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
    # A row saved before is_autoplay existed: Autoplay's name with no id was Autoplay.
    is_autoplay = bool(data.get("is_autoplay")) or (
        requester_id is None and requested_by == AUTOPLAY_REQUESTER)

    return Track(title=title, query=query, duration=duration,
                 requested_by=requested_by, is_local=bool(data.get("is_local")),
                 thumbnail=thumbnail, requester_id=requester_id, is_autoplay=is_autoplay)


def loop_mode_from(value: Any) -> LoopMode:
    """Read a stored loop mode, falling back to OFF for anything unrecognised."""
    try:
        return LoopMode(str(value).strip().lower())
    except (ValueError, AttributeError):
        return LoopMode.OFF


def clamp_bitrate(bitrate: Optional[int]) -> Optional[int]:
    """
    Hold a probed bitrate inside the range libopus will accept.

    Lossless sources probe well above the encoder's ceiling, and the failure is silent:
    FFmpeg cannot open the encoder, writes nothing, and the track plays as silence.
    """
    if bitrate is None:
        return None
    return max(1, min(int(bitrate), MAX_OPUS_BITRATE))


def seek_before_options(start_at: float, source: str = "") -> str:
    """
    Build FFmpeg's input options for a source and an optional start offset.

    `-ss` goes *before* the input so FFmpeg seeks by container index instead of decoding
    and discarding everything up to that point - the difference between instant and
    several seconds on a long track.

    The reconnect flags are added only for http(s) sources. They belong to FFmpeg's HTTP
    protocol, and handing them a local path makes it refuse the input outright.
    """
    parts = []
    if start_at > 0:
        parts.append(f"-ss {start_at:.3f}")
    parts.append(FFMPEG_BEFORE_OPTIONS)
    if source.lower().startswith(("http://", "https://")):
        parts.append(FFMPEG_RECONNECT_OPTIONS)
    return " ".join(parts)


def source_options(filter_name: str = FILTER_OFF) -> str:
    """FFmpeg's output options: video off, plus the preset's -af chain when a filter is on."""
    chain = filter_chain(filter_name)
    return f"{FFMPEG_OPTIONS} -af {chain}" if chain else FFMPEG_OPTIONS


async def build_source(
    stream_url: str, volume: float, ffmpeg: Optional[str], start_at: float = 0.0,
    filter_name: str = FILTER_OFF,
) -> discord.AudioSource:
    """
    Build an audio source, picking the cheapest path that still honours `volume`.

    At full volume it uses FFmpegOpusAudio.from_probe, which copies an already-opus
    stream straight through - no decode to PCM and no re-encode. YouTube serves opus,
    so this skips nearly all transcoding and markedly reduces CPU, which is what causes
    stuttering on a loaded machine.

    Below full volume that isn't possible: PCMVolumeTransformer needs PCM samples to
    scale, so it falls back to decoding. Quieter playback therefore costs more CPU.

    `start_at` begins playback that many seconds into the track, which is how /seek and
    /replay work - there is no way to move an already-playing source, so they rebuild it.
    `start_at` is TRACK time (-ss is applied to the input, before any filter).

    A filter (`filter_name`, see FILTER_PRESETS) changes the samples, so it can never take the
    opus-passthrough path: it always decodes to PCM, where /volume works as well.
    """
    executable = ffmpeg or "ffmpeg"
    before = seek_before_options(start_at, stream_url)
    options = source_options(filter_name)

    if volume >= OPUS_PASSTHROUGH_THRESHOLD and not filter_chain(filter_name):
        try:
            # This is what from_probe does internally, split open so the probed bitrate can
            # be clamped before it reaches libopus - see clamp_bitrate.
            codec, bitrate = await discord.FFmpegOpusAudio.probe(
                stream_url, method="fallback", executable=executable)
            return discord.FFmpegOpusAudio(
                stream_url,
                codec=codec,
                bitrate=clamp_bitrate(bitrate),
                executable=executable,
                before_options=before,
                options=options,
            )
        except Exception as e:
            # Fallback boundary: probing can fail on odd sources in ways discord.py/FFmpeg
            # don't type (PCM always works), so the cause is logged, not swallowed.
            log_failure("Opus probe failed, using PCM", e,
                        lookup_errors() + (discord.ClientException,), level=logging.WARNING, logger=log)

    source = discord.FFmpegPCMAudio(
        stream_url,
        executable=executable,
        before_options=before,
        options=options,
    )
    return discord.PCMVolumeTransformer(source, volume=volume)


async def prepare_source(track: Track, volume: float, start_at: float = 0.0,
                         filter_name: str = FILTER_OFF) -> discord.AudioSource:
    """
    Resolve `track` and build its audio source - the slow part, seconds over the network.

    Kept separate from starting playback so callers can have the new source in hand before
    touching what is already playing: if this raises, nothing has been disturbed.
    """
    stream_url = await resolve_stream_url(track)
    return await build_source(stream_url, volume, find_ffmpeg(), start_at, filter_name)


def _discard(source: discord.AudioSource) -> None:
    """Release a source that will never play. FFmpeg sources hold a running process."""
    try:
        source.cleanup()
    except Exception:       # best-effort cleanup of a source that never played
        log.debug("Could not release an unused audio source", exc_info=True)


def _start(voice_client: discord.VoiceClient, player: GuildPlayer, track: Track,
           source: discord.AudioSource, on_finished: Callable[[Optional[Exception]], None],
           start_at: float, filter_name: str = FILTER_OFF) -> None:
    """
    Hand a ready source to the voice client and record it on the player. `filter_name` is the
    filter the source was BUILT with (not necessarily the player's now): it sets the clock rate.
    """
    player.current = track
    player.cancel_idle()
    if player.speech is not None:
        if player.speech_only:
            # Amy is speaking with no track loaded. Stop that source; the speech queue lives
            # on the player, so what's left of her sentence continues over the music.
            player.speech_only = False
            voice_client.stop()
        source = mixer.Mixer(source, player.speech, player.duck, player.on_hold_done)
    voice_client.play(source, after=on_finished)
    player.active_filter = filter_name
    player.mark_started(start_at)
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
    """
    Resolve `track` and start playing it, `start_at` seconds in. Returns whether it started.

    Returns False without playing anything if playback was stopped while the source was
    being prepared - otherwise a /stop pressed during those seconds would be undone the
    moment the source was ready.
    """
    generation = player.generation
    filter_name = player.filter_name      # captured: the source and its clock must agree
    source = await prepare_source(track, player.volume, start_at, filter_name)
    if player.generation != generation:
        _discard(source)
        log.info(f"Not starting {track.title}: playback was stopped while it loaded")
        return False
    _start(voice_client, player, track, source, on_finished, start_at, filter_name)
    player.new_play()   # not in _start: /seek and /filter rebuild the SAME play through restart_at
    return True


async def restart_at(
    voice_client: discord.VoiceClient,
    player: GuildPlayer,
    track: Track,
    on_finished: Callable[[Optional[Exception]], None],
    position: float,
) -> bool:
    """
    Restart `track` at `position`. Backs /seek and /replay. Returns whether it restarted (False
    when /stop or a skip landed while the new source was being built; `skip_requested` tells which).

    An audio source has no seek of its own, so the only way to move is to build a new one
    with an input offset and swap it in. Order matters:

      1. Build the new source FIRST, while the old one keeps playing. It used to stop first,
         so a failed resolve left nothing playing, the after-callback advanced the queue, and
         the track was silently dropped while the user was told the seek had failed.
      2. Abandon it if playback was stopped meanwhile (see play_track).
      3. Only then stop the old source and start the new one. Stopping fires the old
         after-callback, which would advance the queue - so the caller holds the player lock
         across this call, and that advance finds the new source playing and does nothing.
      4. Keep a paused track paused. Seeking used to start the music for everyone.
    """
    generation = player.generation
    was_paused = music_paused(voice_client)
    filter_name = player.filter_name      # captured: the source and its clock must agree
    if player.skip_requested:
        # Already skipped (this call waited on the lock behind a skip): don't resolve a stream
        # only to throw it away. The same reasoning as the check after the build, below.
        log.info(f"Not seeking {track.title}: it was already skipped")
        return False
    # raises: nothing changed
    source = await prepare_source(track, player.volume, position, filter_name)
    if player.generation != generation:
        _discard(source)
        log.info(f"Not seeking {track.title}: playback was stopped while it loaded")
        return False
    if player.skip_requested:
        # A /skip, a passed vote or a /skipto landed while the source was building: its vc.stop()
        # already ended the old source and queued the advance (which waits for the caller's lock).
        # Starting the rebuilt source now would carry the song on and swallow the skip. The flag
        # is cleared at every play start, so set here means "since this play began".
        _discard(source)
        log.info(f"Not seeking {track.title}: it was skipped while the new source loaded")
        return False
    voice_client.stop()
    _start(voice_client, player, track, source, on_finished, position, filter_name)
    if was_paused:
        voice_client.pause()
        player.mark_paused()
    return True


def music_active(voice_client: Optional[discord.VoiceClient], player: GuildPlayer) -> bool:
    """
    Whether a TRACK is loaded (playing or paused). Not the same as the voice client playing:
    with TTS on, it can be playing Amy's voice alone, and /skip, /seek or a new advance must
    not treat that as a song.
    """
    return (voice_client is not None and not player.speech_only
            and (voice_client.is_playing() or voice_client.is_paused()))


def music_paused(voice_client: Optional[discord.VoiceClient]) -> bool:
    """Whether the music is paused - including while Amy speaks over it (mixer.music_paused)."""
    return mixer.music_paused(voice_client)


def pause_music(voice_client: discord.VoiceClient, player: GuildPlayer) -> bool:
    """Pause the track. Returns False if there's no playing track to pause."""
    if not music_active(voice_client, player) or music_paused(voice_client):
        return False
    voice_client.pause()
    player.mark_paused()          # paused time must not count towards the position
    return True


def resume_music(voice_client: discord.VoiceClient, player: GuildPlayer) -> bool:
    """
    Resume the track. Returns False if it isn't paused. If Amy is speaking over the paused
    music, the music simply stops being held - she carries on over it, ducked.
    """
    held = mixer.mixer_of(voice_client)
    if held is not None and held.hold_music:
        held.hold_music = False
    elif music_active(voice_client, player) and voice_client.is_paused():
        voice_client.resume()
    else:
        return False
    player.mark_resumed()
    return True


# Background tasks are held here until they finish. asyncio itself keeps only a weak
# reference to a task, and the Python docs warn that an unreferenced task can be garbage
# collected before it completes. In practice a task waiting on a lock or I/O is kept alive by
# that wait, so this is about not depending on it rather than a bug seen in the wild.
_background: Set["asyncio.Task[Any]"] = set()


def spawn(coro: Coroutine[Any, Any, Any]) -> "asyncio.Task[Any]":
    """Start `coro` as a task and hold a reference to it until it finishes. Loop thread only."""
    task = asyncio.ensure_future(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


def make_after_callback(
    loop: asyncio.AbstractEventLoop,
    advance: Callable[[], Coroutine[Any, Any, None]],
) -> Callable[[Optional[Exception]], None]:
    """
    Build the `after=` callback for VoiceClient.play.

    discord.py runs this on a separate thread, so it must hand control back to the event
    loop rather than touching async state directly - doing otherwise is the classic music
    bot bug where the queue silently stops advancing.
    """
    def _after(error: Optional[Exception]) -> None:
        if error:
            log.error(f"Playback error: {error}")
        try:
            # The coroutine is created on the loop's own thread, inside the callback, so a
            # loop that has already closed never leaves an un-awaited coroutine behind.
            loop.call_soon_threadsafe(lambda: spawn(advance()))
        except RuntimeError as e:  # "Event loop is closed": shutdown in progress
            log.warning(f"Could not schedule next track: {e}")

    return _after
