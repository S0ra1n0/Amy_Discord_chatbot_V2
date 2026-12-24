"""
Lightweight stand-ins for Discord objects.

The command handlers take a `discord.Interaction`, but constructing a real one needs a live
gateway connection. These fakes expose only the handful of attributes the handlers actually
touch (`guild`, `user`, `channel_id`, `followup`), which keeps the command tests offline.
"""
import asyncio
import importlib.util
import os
import socket
import subprocess
import sys
import tempfile
from collections import deque
from contextlib import contextmanager

import aiohttp
import discord
import dotenv

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


REAL_DB = os.path.abspath(os.path.join(PROJ, "amy_memory.db"))


_real_load_dotenv, _real_dotenv_values = dotenv.load_dotenv, dotenv.dotenv_values


def _isolate_dotenv(use_dotenv):
    def load(*_args, **_kwargs):
        loaded = use_dotenv and _real_load_dotenv()
        if not os.environ.get("DISCORD_TOKEN"):
            os.environ["DISCORD_TOKEN"] = "dummy-not-a-real-token"
        return loaded

    dotenv.load_dotenv = load
    dotenv.dotenv_values = _real_dotenv_values if use_dotenv else lambda *_args, **_kwargs: {}


def _isolate_log():
    """Send the bot's log file to a temp file, so a test run never writes amy.log here."""
    current = os.environ.get("AMY_LOG_FILE", "")
    if not (current and os.path.abspath(current).startswith(os.path.abspath(tempfile.gettempdir()))):
        os.environ["AMY_LOG_FILE"] = tempfile.mktemp(prefix="amy_test_", suffix=".log")


def isolate_db(use_dotenv=False):
    """
    Point the bot at a throwaway database. Must run BEFORE the bot is imported.

    The bot reads /model and /toggle from its database at import time, so swapping `amy.db`
    afterwards is too late. Without this the suites ran against the operator's real
    amy_memory.db - and one warm-up test could overwrite their saved /model choice.

    A value already set by the test runner is kept only if it is a temp file; anything else
    (say, an AMY_DB_PATH in the user's own shell pointing at a real database) is replaced.
    """
    _isolate_dotenv(use_dotenv)
    _isolate_log()
    current = os.environ.get("AMY_DB_PATH", "")
    temp_root = os.path.abspath(tempfile.gettempdir())
    if current and os.path.abspath(current).startswith(temp_root):
        return current
    path = tempfile.mktemp(prefix="amy_test_", suffix=".db")
    os.environ["AMY_DB_PATH"] = path
    return path


def assert_isolated_db(amy):
    """Fail loudly if a suite is about to run against the real database."""
    path = getattr(amy.db, "path", None)
    assert path, "ConversationDB has no .path - cannot prove the suite is isolated"
    assert os.path.abspath(path) != REAL_DB, (
        "tests are pointed at the REAL database (%s) - call isolate_db() before "
        "importing the bot" % path)


def load_bot(use_dotenv=False, real_voice=False):
    """Import Amy_chatbot_V2 as a module, with duck-typed voice helpers for the fakes."""
    sys.path.insert(0, PROJ)
    os.chdir(PROJ)
    isolate_db(use_dotenv)
    spec = importlib.util.spec_from_file_location("amy", os.path.join(PROJ, "Amy_chatbot_V2.py"))
    amy = importlib.util.module_from_spec(spec)
    sys.modules["amy"] = amy
    spec.loader.exec_module(amy)
    assert_isolated_db(amy)

    async def discord_answers():
        return True

    discord_answers.real = amy.voice.discord_answers
    amy.voice.discord_answers = discord_answers
    if real_voice:
        return amy

    # The real helpers isinstance-check against discord.VoiceClient / VoiceChannel, which
    # these fakes are not. The narrowing itself is exercised against real types elsewhere;
    # what these tests target is the command decision flow.
    amy.voice.get_voice_client = lambda g: getattr(g, "voice_client", None)

    amy.voice.joined_channel = lambda vc: None if vc is None else vc.channel
    return amy


class Perms:
    def __init__(self, connect=True, speak=True, manage_channels=True, administrator=False):
        self.connect = connect
        self.speak = speak
        self.manage_channels = manage_channels
        self.administrator = administrator


class VoiceChannel:
    def __init__(self, id_, name, members=(), perms=None):
        self.id = id_
        self.name = name
        self.members = list(members)
        self._perms = perms or Perms()

    def permissions_for(self, _who):
        return self._perms


class RealVoiceChannel(discord.VoiceChannel):
    """
    A voice channel that satisfies isinstance(x, discord.VoiceChannel) offline.

    Some code paths narrow types with isinstance before acting - restore_player is one -
    so a plain duck-typed fake is invisible to them and those branches went untested. This
    subclasses the real class and skips its __init__ (which needs a gateway connection),
    overriding only the read-only `members` property.
    """

    def __init__(self, id_, name, members=(), perms=None):
        self.id = id_
        self.name = name
        self._fake_members = list(members)
        self._perms = perms or Perms()

    @property
    def members(self):
        return self._fake_members

    def permissions_for(self, _who):
        return self._perms


class VoiceClient:
    def __init__(self, channel):
        self.channel = channel
        self.stopped = False
        self.disconnected = False
        self.moved_to = None
        self.guild = None
        self._paused = False
        self.source = None   # the real one has it; /volume inspects it for a PCM volume stage

    def is_connected(self):
        return not self.disconnected

    def is_playing(self):
        return not self.stopped and not self._paused

    def is_paused(self):
        return self._paused

    def pause(self):
        self._paused = True

    def resume(self):
        self._paused = False

    def stop(self):
        self.stopped = True

    def play(self, source, after=None):
        # Like the real one: playing replaces the source and clears stopped/paused
        self.source = source
        self.after = after
        self.played = getattr(self, "played", []) + [source]
        self.stopped = False
        self._paused = False

    async def move_to(self, ch):
        if self.guild is not None:
            await self.guild.change_voice_state(channel=ch)
        self.moved_to = ch
        self.channel = ch

    async def disconnect(self, force=False):
        self.disconnected = True


class Member:
    def __init__(self, id_, voice_channel=None, is_bot=False, name="user"):
        self.id = id_
        self.bot = is_bot
        self.roles = []
        self.guild_permissions = Perms()
        self._name = name
        self.voice = type("VS", (), {"channel": voice_channel})() if voice_channel else None

    def __str__(self):
        return self._name


class Guild:
    def __init__(self, owner_id, member, voice_client=None, me_perms=None, guild_id=500):
        self.id = guild_id
        self.owner_id = owner_id
        self._member = member
        self.voice_client = voice_client
        self.self_role = None           # Amy's own bot-managed role (none in these fakes)
        self.me = type("Me", (), {"guild_permissions": me_perms or Perms()})()
        self.voice_states = []
        if isinstance(voice_client, VoiceClient):
            voice_client.guild = self

    async def change_voice_state(self, *, channel, self_mute=False, self_deaf=False):
        self.voice_states.append((channel, self_deaf))

    def get_member(self, uid):
        return self._member if self._member is not None and self._member.id == uid else None

    def get_channel(self, cid):
        """Channel lookup for restore paths. Returns None unless one was registered."""
        return getattr(self, "_channels", {}).get(cid)

    def add_channel(self, channel):
        self._channels = getattr(self, "_channels", {})
        self._channels[channel.id] = channel
        return channel


class VoiceSocket:
    seq_ack = -1

    def __init__(self, connection):
        self.connection, self.secret_key = connection, None
        self.dropped = asyncio.get_running_loop().create_future()

    async def poll_event(self):
        if self.secret_key is None:
            self.connection.ip, self.secret_key = "127.0.0.1", [0] * 32
            return
        raise discord.ConnectionClosed(None, shard_id=None, code=await self.dropped)

    def drop(self, code):
        if not self.dropped.done():
            self.dropped.set_result(code)

    async def close(self, code=1000):
        self.drop(code)

    async def speak(self, state):
        return None


class VoiceGateway:
    def __init__(self, state):
        self.state, self.seen, self.answering = state, [], asyncio.Event()
        self.answering.set()
        self.up, self.refused = True, []
        self.network, self.vanished = True, []

    async def answers(self):
        return self.network

    def goes_silent(self):
        self.network = False

    def goes_down(self, *voice_clients):
        self.up = self.network = False
        self.state.dispatch("disconnect")
        for client in voice_clients:
            client.ws.drop(1006)

    def comes_back(self):
        self.up = self.network = True
        self.state.dispatch("resumed")

    async def starts_a_new_session(self, listeners=(99,), gap=0.3):
        guild_ids = list(self.state._guilds)
        self.up = self.network = True
        self.state._voice_clients.clear()
        self.state._guilds.clear()
        self.seen.append(None)
        self.state.dispatch("connect")
        await asyncio.sleep(gap / 3)
        for guild_id in guild_ids:
            self.state._add_guild(real_guild(self.state, guild_id=guild_id))
            for user_id in listeners:
                self.moves(user_id, guild_id + 279, guild_id)
        await asyncio.sleep(gap)
        self.state.dispatch("ready")

    async def voice_state(self, guild_id, channel_id, self_mute=False, self_deaf=False):
        if not self.up:
            self.refused.append(channel_id)
            raise aiohttp.ClientConnectionResetError("Cannot write to closing transport")
        if not self.network:
            self.vanished.append(channel_id)
            return
        if guild_id != 500:
            asyncio.get_running_loop().call_soon(self.answer, channel_id, guild_id)
            return
        if channel_id is not None:
            await self.answering.wait()
        asyncio.get_running_loop().call_soon(self.tell, channel_id)

    def tell(self, channel_id):
        if channel_id is None and self.seen[-1:] == [None]:
            return
        already_there = self.seen[-1:] == [channel_id]
        self.seen.append(channel_id)
        self.answer(channel_id, 500, not already_there)

    def answer(self, channel_id, guild_id, new_server=True):
        self.moves(1, channel_id, guild_id)
        if channel_id is not None and new_server:
            self.state.parse_voice_server_update(
                {"guild_id": str(guild_id), "token": "t", "endpoint": "voice.test"})

    def moves(self, user_id, channel_id, guild_id=500):
        self.state.parse_voice_state_update({
            "guild_id": str(guild_id), "user_id": str(user_id), "session_id": "s", "suppress": False,
            "channel_id": channel_id and str(channel_id), "deaf": False, "mute": False,
            "self_deaf": True, "self_mute": False, "self_video": False,
            "request_to_speak_timestamp": None})


class NoDelay:
    def delay(self):
        return 0


def real_guild(state, owner_id=42, permissions=0, guild_id=500):
    def member(user_id, name, bot):
        return {"user": {"id": user_id, "username": name, "discriminator": "0", "avatar": None,
                         "bot": bot},
                "roles": [], "joined_at": "2026-01-01T00:00:00+00:00", "deaf": False,
                "mute": False, "flags": 0}
    return discord.Guild(state=state, data={
        "id": str(guild_id), "name": "Server", "owner_id": str(owner_id), "member_count": 2,
        "roles": [{"id": str(guild_id), "name": "@everyone", "permissions": str(permissions), "position": 0,
                   "color": 0, "colors": {"primary_color": 0}, "hoist": False,
                   "managed": False, "mentionable": False, "flags": 0}],
        "channels": [{"id": str(guild_id + 279), "type": 2, "name": "Made", "position": 0, "bitrate": 64000,
                      "user_limit": 0, "permission_overwrites": []},
                     {"id": "780", "type": 2, "name": "Other", "position": 1, "bitrate": 64000,
                      "user_limit": 0, "permission_overwrites": []},
                     {"id": "77", "type": 0, "name": "chat", "position": 0,
                      "permission_overwrites": []}],
        "members": [member("1", "Amy", True), member("99", "Listener", False)]})


@contextmanager
def gateway_bot(amy, **guild_options):
    bot, state = amy.bot, amy.bot._connection
    real = bot.loop, state.loop, state.user, state._get_websocket
    gateway = VoiceGateway(state)
    bot.loop = state.loop = asyncio.get_running_loop()
    state.user = Member(1, is_bot=True)
    state._get_websocket = lambda guild_id: gateway
    guild = real_guild(state, **guild_options)
    state._add_guild(guild)
    real_ready, real_answers = bot.on_ready, amy.voice.discord_answers

    async def is_ready():
        amy.voice.gateway.back()

    bot.on_ready, amy.voice.discord_answers = is_ready, gateway.answers
    try:
        yield guild, gateway
    finally:
        state._guilds.clear()
        bot.on_ready, amy.voice.discord_answers = real_ready, real_answers
        bot.loop, state.loop, state.user, state._get_websocket = real


socket_problems, HANGS = [], object()


async def fake_voice_socket(connection, **options):
    if socket_problems:
        await asyncio.sleep(0.1)
        problem = socket_problems.pop(0)
        if problem is HANGS:
            await asyncio.sleep(60)
        raise problem
    return VoiceSocket(connection)


FORBIDDEN = ("elevenlabs", "discord")
hosts, processes = [], []
_getaddrinfo, _Popen = socket.getaddrinfo, subprocess.Popen


class TrackedPopen(_Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        processes.append(self)


def guarded_getaddrinfo(host, *args, **kwargs):
    name = (host.decode() if isinstance(host, bytes) else str(host)).lower()
    hosts.append(name)
    if any(word in name for word in FORBIDDEN):
        raise OSError("this suite never contacts " + name)
    return _getaddrinfo(host, *args, **kwargs)


def forbidden_lookups():
    return [name for name in hosts if any(word in name for word in FORBIDDEN)]


def fake_discord(capture_packet, post_card):
    socket.getaddrinfo, subprocess.Popen = guarded_getaddrinfo, TrackedPopen
    discord.voice_state.ExponentialBackoff = NoDelay
    discord.voice_state.DiscordVoiceWebSocket.from_connection_state = fake_voice_socket
    discord.VoiceClient._get_voice_packet = capture_packet
    discord.TextChannel.send = post_card


def main_checkout():
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            cwd=PROJ, capture_output=True, text=True).stdout.strip()
    return os.path.dirname(common) if common else PROJ


def piper_voice():
    import speech
    beside_main = os.path.join(main_checkout(), os.path.relpath(speech.PIPER_MODEL, PROJ))
    for path in (os.getenv("PIPER_VOICE"), speech.PIPER_MODEL, beside_main):
        if path and speech.piper_install_problem(path) is None:
            return path
    return None


def chat_model():
    import ollama
    try:
        loaded = [m.model for m in ollama.ps().models]
        installed = [m.model for m in ollama.list().models]
    except (ConnectionError, OSError, ollama.ResponseError):
        return None, False
    wanted = os.getenv("OLLAMA_MODEL") or "qwen3.5:2b"
    if loaded:
        return loaded[0], True
    return (wanted if wanted in installed else next(iter(installed), None)), False


def set_environment(**settings):
    for name in list(os.environ):
        if name.startswith("ELEVENLABS_") or name in ("GUILD_ID", "MUSIC_DIR", "WEB_SEARCH"):
            del os.environ[name]
    os.environ.update(DISCORD_TOKEN="dummy-not-a-real-token", TTS_ENGINE="piper", **settings)


class SentMessage:
    """What followup.send returns - editable and deletable, like a WebhookMessage."""
    def __init__(self, content=None, embed=None, view=None):
        self.content = content
        self.embed = embed
        self.view = view
        self.deleted = False
        self.edits = []

    async def edit(self, content=None, embed=None, view=None):
        self.content = content
        self.embed = embed
        self.view = view
        self.edits.append((content, embed))

    async def delete(self):
        self.deleted = True

    async def add_reaction(self, emoji):
        pass


class Followup:
    def __init__(self, owner):
        self._owner = owner

    async def send(self, content=None, *, embed=None, view=None, ephemeral=False, wait=False):
        m = SentMessage(content, embed, view)
        m.kind, m.ephemeral = "followup", ephemeral
        self._owner.sent.append(m)
        return m if wait else None


class Response:
    def __init__(self, owner):
        self._owner = owner
        self._done = False

    def is_done(self):
        return self._done

    async def defer(self, ephemeral=False):
        self._done = True

    async def send_message(self, content=None, *, embed=None, view=None, ephemeral=False):
        self._done = True
        m = SentMessage(content, embed, view)
        m.kind, m.ephemeral = "send", ephemeral
        self._owner.sent.append(m)

    async def edit_message(self, content=None, embed=None, view=None):
        self._done = True
        m = SentMessage(content, embed, view)
        m.kind, m.ephemeral = "edit", False
        self._owner.sent.append(m)


class Interaction:
    """Stands in for discord.Interaction across the command tests."""
    def __init__(self, user, guild, channel_id=77):
        self.user = user
        self.guild = guild
        self.channel_id = channel_id
        self.type = discord.InteractionType.application_command   # a button click is .component
        self.channel = type("C", (), {"id": channel_id, "category": None})()
        self.sent = []
        self.response = Response(self)
        self.followup = Followup(self)
        self.deleted_original = 0        # delete_original_response calls
        self.delete_raises = None        # an exception instance to raise from it
        self.original_edits = []         # contents passed to edit_original_response
        self.edit_raises = None          # an exception instance to raise from it ...
        self.edit_raises_after = 0       # ... once this many edits have gone through
        self.on_edit = None              # async callback(content) run after each edit
        self.created_at = discord.utils.utcnow()    # when the interaction (token) began

    async def edit_original_response(self, content=None, embed=None, view=None):
        if self.edit_raises is not None and len(self.original_edits) >= self.edit_raises_after:
            raise self.edit_raises
        self.original_edits.append(content)
        if embed is not None:
            m = SentMessage(content, embed, view)
            m.kind, m.ephemeral = "edit", False
            self.sent.append(m)
        if self.on_edit is not None:
            await self.on_edit(content)     # lets a test run something while an edit is in flight

    async def delete_original_response(self):
        self.deleted_original += 1
        if self.delete_raises is not None:
            raise self.delete_raises


def text_of(result, interaction=None):
    """
    Flatten a handler's return value into searchable text.

    Handlers return a str, a ui.Reply, or "" when they sent their own message - in the last
    case the text lives on the interaction, so pass it in to include what was sent.
    """
    parts = []

    def add_embed(e):
        if e is None:
            return
        parts.extend([e.title or "", e.description or ""])
        if e.author:
            parts.append(e.author.name or "")
        for f in e.fields:
            parts.extend([f.name or "", str(f.value or "")])

    if isinstance(result, str):
        parts.append(result)
    elif result is not None:
        parts.append(getattr(result, "content", "") or "")
        add_embed(getattr(result, "embed", None))

    if interaction is not None:
        for m in interaction.sent:
            parts.append(m.content or "")
            add_embed(m.embed)

    return chr(10).join(p for p in parts if p)


def run_music(amy, command, args=None, user=None, guild=None, interaction=None):
    """
    Drive a music command the way the slash layer does, returning flattened text.
    `args` are the typed values the slash command would pass (ints, a LoopMode, one query
    string) - handed over as-is, never stringified, exactly like Discord's conversion.
    """
    interaction = interaction or Interaction(user, guild)
    handler = getattr(amy, "music_" + command)
    ctx = amy.MusicContext.build(interaction, interaction.guild)
    result = asyncio.run(handler(ctx, *(args or [])))
    return text_of(result, interaction)


def run_voice(amy, command, args=None, user=None, guild=None, interaction=None):
    """Drive a voice command the way the slash layer does, returning flattened text."""
    interaction = interaction or Interaction(user, guild)
    handler = getattr(amy, "voice_" + command)
    extra = [" ".join(str(a) for a in args)] if command == "create" else []
    result = asyncio.run(handler(interaction, interaction.guild, *extra))
    return text_of(result, interaction)


def make_track(amy, title, duration=60, who="userA"):
    return amy.music.Track(title=title, query=title, duration=duration, requested_by=who)


def seed_queue(amy, guild_id, titles, owners=None, current="playing"):
    """Reset a guild's player and fill its queue. Returns the player."""
    owners = owners or {}
    amy.music_manager.cleanup(guild_id)
    p = amy.music_manager.player_for(guild_id)
    p.queue = deque([make_track(amy, t, who=owners.get(t, "userA")) for t in titles])
    if current:
        p.current = make_track(amy, current)
    return p
