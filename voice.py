import asyncio
import logging
from enum import Enum
from typing import Any, Callable, Dict, Optional, Set, Union

import discord

from logs import log_failure

log = logging.getLogger("amy.voice")

DISCORD_ERRORS = (discord.DiscordException, asyncio.TimeoutError, OSError)
VOICE_ERRORS = DISCORD_ERRORS + (RuntimeError,)  # connect() raises RuntimeError without PyNaCl or davey

DEFAULT_CHANNEL_NAME: str = "Amy's Room"
# Discord's channel name limit
MAX_CHANNEL_NAME_LEN: int = 100
EMPTY_DISCONNECT_DELAY: int = 60


class JoinAction(Enum):
    ALREADY_THERE = "already_there"
    CONNECT = "connect"
    MOVE = "move"
    BLOCKED_OCCUPIED = "blocked_occupied"


class RestoreAction(Enum):
    NOTHING = "nothing"
    QUEUE_ONLY = "queue_only"
    RESUME = "resume"


def sanitize_channel_name(raw: str) -> str:
    name = " ".join(raw.split()).strip()
    if not name:
        return DEFAULT_CHANNEL_NAME
    return name[:MAX_CHANNEL_NAME_LEN]


def decide_join_action(
    current_channel_id: Optional[int],
    current_channel_has_humans: bool,
    target_channel_id: int,
    requester_is_admin: bool,
) -> JoinAction:
    if current_channel_id is None:
        return JoinAction.CONNECT
    if current_channel_id == target_channel_id:
        return JoinAction.ALREADY_THERE
    if current_channel_has_humans and not requester_is_admin:
        return JoinAction.BLOCKED_OCCUPIED
    return JoinAction.MOVE


def decide_restore_action(
    restorable_tracks: int,
    channel_found: bool,
    channel_has_humans: bool,
    player_active: bool = False,
) -> RestoreAction:
    if player_active or restorable_tracks <= 0:
        return RestoreAction.NOTHING
    if not channel_found or not channel_has_humans:
        return RestoreAction.QUEUE_ONLY
    return RestoreAction.RESUME


VocalChannel = Union[discord.VoiceChannel, discord.StageChannel]


def get_voice_client(guild: discord.Guild) -> Optional[discord.VoiceClient]:
    vc = guild.voice_client
    return vc if isinstance(vc, discord.VoiceClient) else None


def joined_channel(vc: Optional[discord.VoiceClient]) -> Optional[VocalChannel]:
    channel = None if vc is None else vc.channel
    return channel if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)) else None


def active_channel(vc: Optional[discord.VoiceClient]) -> Optional[VocalChannel]:
    return None if is_reconnecting(vc) else joined_channel(vc)


def is_reconnecting(vc: Optional[discord.VoiceClient]) -> bool:
    return vc is not None and not vc.is_connected()


def humans_in(channel: VocalChannel) -> int:
    return sum(1 for m in channel.members if not m.bot)


def human_ids_in(channel: VocalChannel) -> Set[int]:
    return {m.id for m in channel.members if not m.bot}


class AmyVoiceClient(discord.VoiceClient):
    async def on_voice_state_update(self, data: Any) -> None:
        guild, channel = self.guild, self.channel
        # discord.py 2.7.1 leaves this set after its own reconnect, and then misreads a 4014 close
        self._connection._disconnected.clear()
        await super().on_voice_state_update(data)
        if guild.voice_client is not self:
            self.client.dispatch("voice_kicked", channel)


async def connect_to(channel: VocalChannel) -> discord.VoiceClient:
    return await channel.connect(cls=AmyVoiceClient, self_deaf=True)


async def connect_unless_connected(guild: discord.Guild, channel: VocalChannel) -> bool:
    if active_channel(get_voice_client(guild)) is not None:
        return False
    await connect_to(channel)
    return True


async def move_to(vc: discord.VoiceClient, guild: discord.Guild, channel: VocalChannel) -> None:
    await vc.move_to(channel)
    arrived = active_channel(vc)
    if arrived is None or arrived.id != channel.id:
        return
    try:
        await guild.change_voice_state(channel=channel, self_deaf=True)
    except DISCORD_ERRORS as e:
        log_failure("Moved, but could not self-deafen", e, DISCORD_ERRORS, logging.WARNING, log)


class VoiceManager:
    def __init__(self, db=None) -> None:
        self.db = db
        self.bot_created: Set[int] = set()
        self.empty_timers: Set[int] = set()
        self._locks: Dict[int, asyncio.Lock] = {}

    def lock_for(self, guild_id: int) -> asyncio.Lock:
        if guild_id not in self._locks:
            self._locks[guild_id] = asyncio.Lock()
        return self._locks[guild_id]

    def mark_created(self, channel_id: int, guild_id: int) -> None:
        self.bot_created.add(channel_id)
        if self.db:
            self.db.add_bot_voice_channel(channel_id, guild_id)

    def unmark_created(self, channel_id: int) -> None:
        self.bot_created.discard(channel_id)
        if self.db:
            self.db.remove_bot_voice_channel(channel_id)

    def is_bot_created(self, channel_id: int) -> bool:
        return channel_id in self.bot_created


async def leave_voice(
    guild: discord.Guild,
    manager: VoiceManager,
    on_cleanup: Optional[Callable[[int], None]] = None,
) -> Optional[str]:
    vc = get_voice_client(guild)
    channel = active_channel(vc)
    if vc is None or channel is None:
        if on_cleanup is not None:
            on_cleanup(guild.id)
        return None

    name = channel.name
    made_by_amy = manager.is_bot_created(channel.id)
    await vc.disconnect(force=False)

    if on_cleanup is not None:
        on_cleanup(guild.id)

    if made_by_amy:
        try:
            await channel.delete(reason="Amy created this channel and has now left")
        except DISCORD_ERRORS as e:
            log_failure("Left, but could not delete the channel Amy made", e, DISCORD_ERRORS,
                        logging.WARNING, log)
        manager.unmark_created(channel.id)

    return name


async def sweep_orphan_channels(bot: discord.Client, db, manager: VoiceManager) -> int:
    if db is None:
        return 0

    deleted = 0
    for channel_id, _guild_id in db.get_bot_voice_channels():
        channel = bot.get_channel(channel_id)
        if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            db.remove_bot_voice_channel(channel_id)
            continue

        if humans_in(channel) == 0:
            try:
                await channel.delete(reason="Orphaned Amy voice channel cleaned up on startup")
                deleted += 1
            except discord.HTTPException:
                pass
            db.remove_bot_voice_channel(channel_id)
        else:
            manager.bot_created.add(channel_id)

    return deleted
