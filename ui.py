import re
import time
from dataclasses import dataclass
from typing import List, Optional

import discord

import music
from markup import escape_markdown
from music import LoopMode, Track

COLOUR_OK: int = 0x57F287
COLOUR_INFO: int = 0x5865F2
COLOUR_WARN: int = 0xFEE75C
COLOUR_ERROR: int = 0xED4245

# Discord embed limits; over one, the API rejects the whole message:
# https://discord.com/developers/docs/resources/message#embed-object-embed-limits
MAX_EMBED_TITLE: int = 256
MAX_EMBED_DESC: int = 4096
MAX_FIELD_VALUE: int = 1024


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "\u2026"


def _clip_lines(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit - 1)
    return text[:cut + 1] + "\u2026" if cut >= 0 else _clip(text, limit)


def _md_clip(text: str, limit: int) -> str:
    return escape_markdown(_clip(text, limit // 2))


def _requester(track: Track) -> str:
    return _md_clip(track.requested_by, MAX_FIELD_VALUE)


def safe_link_url(url: str) -> Optional[str]:
    if not re.fullmatch(r"https?://\S+", url or ""):
        return None
    return url.replace(")", "%29")


@dataclass
class Reply:
    content: Optional[str] = None
    embed: Optional[discord.Embed] = None
    view: Optional[discord.ui.View] = None
    error: bool = False
    private: bool = False
    public: bool = False


def now_playing_embed(
    track: Track,
    queue_len: int = 0,
    loop_mode: LoopMode = LoopMode.OFF,
    volume: float = 1.0,
    paused: bool = False,
    stopped: bool = False,
    elapsed: Optional[float] = None,
    now: Optional[float] = None,
    filter_name: str = music.FILTER_OFF,
    rate: Optional[float] = None,
) -> discord.Embed:
    if stopped:
        heading, colour = "Playback finished", COLOUR_INFO
    elif paused:
        heading, colour = "Paused", COLOUR_WARN
    else:
        heading, colour = "Now playing", COLOUR_OK

    embed = discord.Embed(
        title=_clip(track.title, MAX_EMBED_TITLE),
        colour=colour,
        url=track.query if track.query.startswith("http") else None,
    )
    embed.set_author(name=heading)
    if elapsed is not None and not stopped:
        value = music.progress_bar(elapsed, track.duration)
        ends = None if paused else music.end_timestamp(
            elapsed, track.duration, time.time() if now is None else now,
            music.filter_rate(filter_name) if rate is None else rate)
        if ends is not None:
            value += f"\nEnds <t:{ends}:R>"
        embed.add_field(name="Position", value=value, inline=False)
    else:
        embed.add_field(name="Duration",
                        value=music.format_duration(track.duration), inline=True)
    embed.add_field(name="Requested by", value=_requester(track), inline=True)
    embed.add_field(name="Volume", value=f"{round(volume * 100)}%", inline=True)

    if queue_len:
        embed.add_field(name="Up next", value=f"{queue_len} track(s)", inline=True)
    if loop_mode is not LoopMode.OFF:
        embed.add_field(name="Loop", value=loop_mode.value, inline=True)
    if not stopped and music.filter_chain(filter_name):
        embed.add_field(name="Filter", value=filter_name, inline=True)
    if track.thumbnail:
        embed.set_thumbnail(url=track.thumbnail)
    return embed


def player_card(player: music.GuildPlayer, paused: bool = False) -> discord.Embed:
    track = player.current
    if track is None:
        raise ValueError("player_card needs a current track")
    return now_playing_embed(track, len(player.queue), player.loop_mode, player.volume,
                             paused=paused, elapsed=player.position(),
                             filter_name=player.active_filter, rate=player.rate)


def queued_embed(track: Track, position: int) -> discord.Embed:
    embed = discord.Embed(
        title=_clip(track.title, MAX_EMBED_TITLE),
        colour=COLOUR_OK,
        url=track.query if track.query.startswith("http") else None,
    )
    embed.set_author(name="Added to queue")
    embed.add_field(name="Duration", value=music.format_duration(track.duration), inline=True)
    embed.add_field(name="Position", value=str(position), inline=True)
    embed.add_field(name="Requested by", value=_requester(track), inline=True)
    if track.thumbnail:
        embed.set_thumbnail(url=track.thumbnail)
    return embed


def playlist_embed(title: str, added: int, skipped: int = 0) -> discord.Embed:
    embed = discord.Embed(
        title=_clip(title, MAX_EMBED_TITLE),
        colour=COLOUR_OK,
    )
    embed.set_author(name="Playlist added")
    embed.add_field(name="Queued", value=f"{added} track(s)", inline=True)
    if skipped:
        embed.add_field(
            name="Skipped", value=f"{skipped} (unavailable or over the limit)", inline=True
        )
    return embed


def queue_embed(
    current: Optional[Track],
    queue,
    loop_mode: LoopMode,
    page: int = 1,
) -> discord.Embed:
    body = music.render_queue(current, queue, loop_mode, page=page)
    embed = discord.Embed(
        description=_clip_lines(body, MAX_EMBED_DESC),
        colour=COLOUR_INFO,
    )
    embed.set_author(name="Queue")
    return embed


# Discord's limit on a select option label
MAX_SELECT_LABEL: int = 100


def search_results_embed(query: str, tracks) -> discord.Embed:
    lines = []
    for i, track in enumerate(tracks, start=1):
        lines.append(
            f"`{i}.` {escape_markdown(track.title)} `[{music.format_duration(track.duration)}]`"
        )
    embed = discord.Embed(
        description=_clip(chr(10).join(lines), MAX_EMBED_DESC),
        colour=COLOUR_INFO,
    )
    embed.set_author(name=f"Results for: {_clip(query, 200)}")
    embed.set_footer(text="Pick one from the menu below")
    return embed


def search_web_embed(query: str, results) -> discord.Embed:
    if not results:
        embed = discord.Embed(
            description="Nothing came back for that search.", colour=COLOUR_WARN)
        embed.set_author(name="Web search")
        return embed

    lines = []
    for i, r in enumerate(results, start=1):
        # Discord may not honour "\]" inside link text, so no bracket may stay in a title
        title = _md_clip(r.title.replace("[", "(").replace("]", ")"), 240)
        url = safe_link_url(r.url)
        lines.append("`%d.` [%s](%s)" % (i, title, url) if url else "`%d.` %s" % (i, title))
        if r.snippet:
            lines.append("_%s_" % _md_clip(r.snippet, 400))
    embed = discord.Embed(
        description=_clip_lines(chr(10).join(lines), MAX_EMBED_DESC), colour=COLOUR_INFO)
    embed.set_author(name="Web search: %s" % _clip(query, 200))
    return embed


def lyrics_embeds(heading: str, pages: List[str], truncated: bool,
                  continues_note: str) -> List[discord.Embed]:
    embeds = []
    for i, page in enumerate(pages, start=1):
        text = page
        if truncated and i == len(pages):
            text = "%s\n\n*%s*" % (page, continues_note)
        suffix = " (%d/%d)" % (i, len(pages)) if len(pages) > 1 else ""
        embed = discord.Embed(title=_clip(heading, MAX_EMBED_TITLE - len(suffix)) + suffix,
                              description=_clip(text, MAX_EMBED_DESC), colour=COLOUR_INFO)
        embed.set_footer(text="Lyrics from LRCLIB")
        embeds.append(embed)
    return embeds


def help_embeds(pages: List[str]) -> List[discord.Embed]:
    return [discord.Embed(description=_clip(page, MAX_EMBED_DESC), colour=COLOUR_INFO)
            for page in pages]


def voice_embed(description: str, colour: int = COLOUR_OK, heading: str = "Voice") -> discord.Embed:
    embed = discord.Embed(description=_clip(description, MAX_EMBED_DESC), colour=colour)
    embed.set_author(name=heading)
    return embed


def info_embed(description: str, heading: str = "Music") -> discord.Embed:
    embed = discord.Embed(description=_clip(description, MAX_EMBED_DESC), colour=COLOUR_INFO)
    embed.set_author(name=heading)
    return embed


def error_embed(description: str, heading: str = "Can't do that") -> discord.Embed:
    embed = discord.Embed(description=_clip(description, MAX_EMBED_DESC), colour=COLOUR_WARN)
    embed.set_author(name=heading)
    return embed
