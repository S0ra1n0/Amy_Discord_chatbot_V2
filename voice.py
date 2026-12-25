import asyncio
import logging
import time
import weakref
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set, Union

import aiohttp
import discord
from discord.voice_state import ConnectionFlowState, VoiceConnectionState

from logs import log_failure

log = logging.getLogger("amy.voice")

DISCORD_ERRORS = (discord.DiscordException, aiohttp.ClientError, asyncio.TimeoutError, OSError)
VOICE_ERRORS = DISCORD_ERRORS + (RuntimeError,)  # connect() raises RuntimeError without PyNaCl or davey

DEFAULT_CHANNEL_NAME: str = "Amy's Room"
# Discord's channel name limit
MAX_CHANNEL_NAME_LEN: int = 100
EMPTY_DISCONNECT_DELAY: int = 60
FIRST_CONNECT_TIMEOUT: float = 10.0
CONNECT_TIMEOUT: float = 30.0
LEAVE_TIMEOUT: float = 3.0
RECONNECT_LIMIT: int = 120
RECONNECT_POLL: float = 0.2
RECONNECT_DELAY: float = 2.0
NETWORK_CHECK_TIMEOUT: float = 5.0
RECONNECT_ERRORS = (OSError, aiohttp.ClientError, asyncio.TimeoutError, discord.ConnectionClosed)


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


class GatewayLink:
    def __init__(self) -> None:
        self.up = True
        self.back_at = 0.0
        self.clients: "weakref.WeakSet[AmyVoiceClient]" = weakref.WeakSet()

    def lost(self) -> None:
        self.up = False
        for client in self.clients:
            client.stop_waiting_for_an_answer()

    def back(self) -> None:
        for client in list(self.clients):
            client.register_again()
        self.up, self.back_at = True, time.monotonic()


gateway = GatewayLink()


async def discord_answers() -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection("discord.com", 443), NETWORK_CHECK_TIMEOUT)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


async def is_online() -> bool:
    return gateway.up and await discord_answers()


async def had_to_wait_for_the_network() -> bool:
    waited = False
    while not await is_online():
        waited = True
        await asyncio.sleep(RECONNECT_DELAY)
    return waited


class AmyVoiceConnection(VoiceConnectionState):
    attempt: Optional[asyncio.Timeout] = None

    @property
    def state(self) -> ConnectionFlowState:
        return self._state

    @state.setter
    def state(self, state: ConnectionFlowState) -> None:
        VoiceConnectionState.state.__set__(self, state)
        if isinstance(self.voice_client, AmyVoiceClient):
            self.voice_client.connection_changed(state is ConnectionFlowState.connected)

    async def _voice_disconnect(self) -> None:
        if isinstance(self.voice_client, AmyVoiceClient) and self.voice_client.is_replaced():
            self.state = ConnectionFlowState.disconnected
            return
        await super()._voice_disconnect()

    async def _potential_reconnect(self) -> bool:
        client = self.voice_client
        session_was_dropped = isinstance(client, AmyVoiceClient) and client.in_new_session or not gateway.up
        if not session_was_dropped:
            try:
                async with asyncio.timeout(None) as self.attempt:
                    return await super()._potential_reconnect()
            except asyncio.TimeoutError:
                log.info("The gateway was lost while voice waited for a new server")
            finally:
                self.attempt = None
        self.state = ConnectionFlowState.disconnected
        await asyncio.sleep(RECONNECT_DELAY)
        await self._connect(self.reconnect, self.timeout, True, False, True)
        return True

    async def _connect(self, reconnect: bool, timeout: float, self_deaf: bool, self_mute: bool,
                       resume: bool) -> None:
        if not self._inside_runner():
            await super()._connect(reconnect, timeout, self_deaf, self_mute, resume)
            return
        # discord.py 2.7.1 ends its retries on any error but a timeout, and its 4015 resume never completes
        still_joined = resume
        while True:
            while not gateway.up:
                still_joined = True
                await asyncio.sleep(RECONNECT_POLL)
            if isinstance(self.voice_client, AmyVoiceClient) and not self.voice_client.register_again():
                raise asyncio.CancelledError
            if still_joined:
                await self.disconnect(cleanup=False)
            try:
                async with asyncio.timeout(None) as self.attempt:
                    await super()._connect(reconnect, timeout, self_deaf, self_mute, False)
                self._expecting_disconnect = False
                if isinstance(self.voice_client, AmyVoiceClient):
                    self.voice_client.in_new_session = False
                self.voice_client.client.dispatch("voice_returned", self.guild)
                return
            except RECONNECT_ERRORS as e:
                log_failure("Voice is not back yet, trying again", e, RECONNECT_ERRORS,
                            logging.WARNING, log)
            finally:
                self.attempt = None
            still_joined = True
            await asyncio.sleep(RECONNECT_DELAY)


class AmyVoiceClient(discord.VoiceClient):
    lost_at: Optional[float] = None
    given_up: bool = False
    kicked: bool = False
    in_new_session: bool = False

    def __init__(self, client: discord.Client, channel: Any) -> None:
        super().__init__(client, channel)
        gateway.clients.add(self)

    def create_connection_state(self) -> VoiceConnectionState:
        return AmyVoiceConnection(self)

    def connection_changed(self, connected: bool) -> None:
        if connected == (self.lost_at is None):
            return
        now = time.monotonic()
        self.lost_at = None if connected else now
        self.client.dispatch("voice_link", self.guild, connected, now)

    def send_audio_packet(self, data: bytes, *, encode: bool = True) -> None:
        if encode and not self.encoder:
            self.encoder = discord.opus.Encoder()
        super().send_audio_packet(data, encode=encode)

    def wait_until_connected(self, timeout: Optional[float] = None) -> bool:
        player = self._player
        while (not self.is_connected() and not self.given_up
               and player is not None and self._player is player):
            time.sleep(RECONNECT_POLL)
        return self.is_connected()

    def is_lost(self) -> bool:
        if self.lost_at is None or not gateway.up:
            return False
        runner = self._connection._runner
        return (runner is not None and runner.done()
                or time.monotonic() - max(self.lost_at, gateway.back_at) >= RECONNECT_LIMIT)

    def is_replaced(self) -> bool:
        return self._state._get_voice_client(self.guild.id) not in (None, self)

    def register_again(self) -> bool:
        if self.is_replaced():
            self.given_up = True
        if self.given_up:
            return False
        if self._state._get_voice_client(self.guild.id) is None:
            self.in_new_session = True
        channel = self.client.get_channel(self.channel.id)
        if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            self.channel = channel
        self._state._add_voice_client(self.guild.id, self)
        return True

    def stop_waiting_for_an_answer(self) -> None:
        connection = self._connection
        if isinstance(connection, AmyVoiceConnection) and connection.attempt is not None:
            connection.attempt.reschedule(self.loop.time())
            connection.attempt = None

    def cleanup(self) -> None:
        gateway.clients.discard(self)
        if not self.is_replaced():
            super().cleanup()

    def give_up(self) -> None:
        self.given_up = True
        for retrying in (self._connection._runner, self._connection._connector):
            if retrying is not None:
                retrying.cancel()

    async def disconnect(self, *, force: bool = False) -> None:
        self.give_up()
        if self.guild.voice_client is self:
            await super().disconnect(force=True)
            return
        deadline = time.monotonic() + LEAVE_TIMEOUT
        while (self.guild.voice_client is None and self.guild.me.voice is not None
               and time.monotonic() < deadline):
            await asyncio.sleep(RECONNECT_POLL)

    async def on_voice_state_update(self, data: Any) -> None:
        guild, channel = self.guild, self.channel
        # discord.py 2.7.1 leaves this set after its own reconnect, and then misreads a 4014 close
        self._connection._disconnected.clear()
        moved_to = guild.get_channel(int(data["channel_id"] or 0))
        if (self._connection.state is ConnectionFlowState.disconnected
                and isinstance(moved_to, (discord.VoiceChannel, discord.StageChannel))):
            self.channel = moved_to
        await super().on_voice_state_update(data)
        if guild.voice_client is not self:
            self.kicked = True
            if self._connection._runner is not None:
                self._connection._runner.cancel()
            self.client.dispatch("voice_kicked", channel)


async def reconnect_settled(guild: discord.Guild) -> bool:
    vc = None
    while not (isinstance(vc, AmyVoiceClient) and vc.given_up):
        vc = guild.voice_client
        if gateway.up if vc is None else not isinstance(vc, AmyVoiceClient) or vc.is_connected():
            return True
        await asyncio.sleep(RECONNECT_POLL)
    return False


async def connect_to(channel: VocalChannel) -> discord.VoiceClient:
    tried: List[AmyVoiceClient] = []

    def first_try(client: discord.Client, target: Any) -> AmyVoiceClient:
        tried.append(AmyVoiceClient(client, target))
        return tried[0]

    try:
        return await channel.connect(cls=first_try, timeout=FIRST_CONNECT_TIMEOUT, self_deaf=True)
    except asyncio.TimeoutError:
        if tried[0].kicked:
            raise
    finally:
        for client in tried:
            client._connection.timeout = CONNECT_TIMEOUT
    log.warning("Voice connection timed out, trying once more")
    return await channel.connect(cls=AmyVoiceClient, timeout=CONNECT_TIMEOUT, self_deaf=True)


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
    channel = joined_channel(vc)
    if vc is None or channel is None:
        if on_cleanup is not None:
            on_cleanup(guild.id)
        return None

    name = channel.name
    made_by_amy = manager.is_bot_created(channel.id)
    await vc.disconnect(force=True)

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
