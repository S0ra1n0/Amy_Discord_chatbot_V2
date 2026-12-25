import os
import re
import time
import asyncio
import functools
import logging
import random
import httpx
from collections import defaultdict
from datetime import datetime
from dataclasses import dataclass
from types import SimpleNamespace
from typing import (Any, Awaitable, Callable, Dict, List, Optional, ParamSpec, Tuple,
                    Union, cast)

from dotenv import dotenv_values, load_dotenv
import ollama
import aiohttp
import discord
from discord.ext import tasks
from discord import app_commands

from commands_help import help_pages
from database import (DEFAULT_MAX_MESSAGES, MIN_MAX_MESSAGES, ConversationDB,
                      SchemaTooNewError)
import config
import dashboard
import access
from access import Level
import voice
from voice import DISCORD_ERRORS, VOICE_ERRORS, VoiceManager
import music
import mixer
from music import LoopMode, MusicManager
import websearch
import lyrics
import markup
import llm
import logs
import models
from models import ModelManager
import speech
import elevenlabs_tts
import voicelines
from llm import (  # noqa: F401
    _REASONING_OPENERS,
    build_system_prompt,
    CHAT_ERROR_MESSAGE,
    extract_model_names,
    final_message_text,
    final_reply,
    find_split_index,
    get_display_text,
    judge_probe_reply,
    KNOWLEDGE_WITH_SEARCH,
    KNOWLEDGE_WITHOUT_SEARCH,
    live_message_text,
    looks_like_reasoning,
    normalise_think_mode,
    plan_overflow,
    startup_model_choice,
    STREAM_CHUNK_LIMIT,
    strip_think_tags,
    system_with_time,
    THINK_MODES,
    think_value,
    tool_call_query,
    tool_round_call,
    tool_round_messages,
)
import ui
from ui import Reply

MAX_DICE_SIDES: int = 1000
MAX_DICE_AMOUNT: int = 100
MAX_DISCORD_LEN: int = 2000

_env_before_dotenv = dict(os.environ)
load_dotenv()
log = logging.getLogger("amy")
_log_problem = logs.setup_logging(os.getenv("AMY_LOG_FILE", "amy.log").strip())
if _log_problem:
    log.warning(_log_problem)
for _name in config.shadowed_settings(_env_before_dotenv, dotenv_values()):
    log.warning(f"{_name} is set both in your system environment and in .env, "
                f"with different values. The system value wins; the .env line is ignored.")
del _env_before_dotenv


def _setting(parsed):
    value, problem = parsed
    if problem:
        log.warning(problem)
    return value


discord_token = os.getenv("DISCORD_TOKEN")
ADMIN_ROLE_NAME: str = os.getenv("ADMIN_ROLE_NAME", "Admin")
DB_PRUNE_DAYS: int = _setting(config.parse_int("DB_PRUNE_DAYS", os.getenv("DB_PRUNE_DAYS"),
                                                default=30, minimum=1))

_raw_think = os.getenv("OLLAMA_THINK")
OLLAMA_THINK: str = normalise_think_mode(_raw_think, fallback="")
if not OLLAMA_THINK:
    if _raw_think and _raw_think.strip():
        log.warning("OLLAMA_THINK isn't false, true or auto; using false.")
    OLLAMA_THINK = "false"

WEB_SEARCH: bool = _setting(config.parse_bool("WEB_SEARCH", os.getenv("WEB_SEARCH"),
                                              default=True))

OLLAMA_KEEP_ALIVE: Union[str, int] = _setting(config.parse_keep_alive("OLLAMA_KEEP_ALIVE",
                                                          os.getenv("OLLAMA_KEEP_ALIVE"), default="30m"))

TTS: bool = _setting(config.parse_bool("TTS", os.getenv("TTS"), default=False))
AMY_VOICE: speech.Recipe = _setting(speech.parse_voice_recipe(os.getenv("AMY_VOICE")))
TTS_SPEED: float = _setting(config.parse_float("TTS_SPEED", os.getenv("TTS_SPEED"),
                                               default=speech.DEFAULT_SPEED, minimum=0.5,
                                               maximum=2.0))
TTS_THREADS: int = _setting(config.parse_int("TTS_THREADS", os.getenv("TTS_THREADS"),
                                             default=speech.DEFAULT_THREADS, minimum=1))

TTS_ENGINE: str = _setting(speech.parse_engine(os.getenv("TTS_ENGINE")))
PIPER_VOICE: str = _setting(speech.parse_piper_voice(os.getenv("PIPER_VOICE")))
PIPER_LENGTH: float = _setting(config.parse_float("PIPER_LENGTH", os.getenv("PIPER_LENGTH"),
                                                  default=speech.DEFAULT_PIPER_LENGTH,
                                                  minimum=0.5, maximum=2.0))
PIPER_PITCH: float = _setting(config.parse_float("PIPER_PITCH", os.getenv("PIPER_PITCH"),
                                                 default=speech.DEFAULT_PIPER_PITCH,
                                                 minimum=-4.0, maximum=4.0))
PIPER_SOFT: bool = _setting(config.parse_bool("PIPER_SOFT", os.getenv("PIPER_SOFT"),
                                              default=True))

ELEVENLABS_API_KEY: str = (os.getenv("ELEVENLABS_API_KEY") or "").strip()
ELEVENLABS_VOICE_ID: str = _setting(elevenlabs_tts.parse_voice_id(os.getenv("ELEVENLABS_VOICE_ID")))
ELEVENLABS_MODEL: str = _setting(elevenlabs_tts.parse_model(os.getenv("ELEVENLABS_MODEL")))
ELEVENLABS_FALLBACK: str = _setting(elevenlabs_tts.parse_fallback(os.getenv("ELEVENLABS_FALLBACK")))
ELEVENLABS_SETTINGS, _el_problems = elevenlabs_tts.parse_voice_settings(
    os.getenv("ELEVENLABS_STABILITY"), os.getenv("ELEVENLABS_SIMILARITY"),
    os.getenv("ELEVENLABS_SPEED"))
for _problem in _el_problems:
    log.warning(_problem)

(ELEVENLABS_VI_VOICE_ID, ELEVENLABS_VI_API_KEY, ELEVENLABS_VI_MODEL), _vi_problems = \
    elevenlabs_tts.parse_vi_settings(os.getenv("ELEVENLABS_VI_VOICE_ID"),
                                     os.getenv("ELEVENLABS_VI_API_KEY"),
                                     os.getenv("ELEVENLABS_VI_MODEL"))
for _problem in _vi_problems:
    log.warning(_problem)

ELEVENLABS_VI_SETTINGS, _vi_set_problems = elevenlabs_tts.parse_voice_settings(
    os.getenv("ELEVENLABS_VI_STABILITY"), os.getenv("ELEVENLABS_VI_SIMILARITY"),
    os.getenv("ELEVENLABS_VI_SPEED"), prefix="ELEVENLABS_VI_")
for _problem in _vi_set_problems:
    log.warning(_problem)

DUCK_LEVEL: float = _setting(config.parse_float("DUCK_LEVEL", os.getenv("DUCK_LEVEL"),
                                                default=mixer.DEFAULT_DUCK, minimum=0.0,
                                                maximum=1.0))

VOICE_LEVEL: float = _setting(config.parse_float("VOICE_LEVEL", os.getenv("VOICE_LEVEL"),
                                                 default=speech.DEFAULT_VOICE_LEVEL,
                                                 minimum=0.1, maximum=1.0))

HISTORY_LIMIT: int = _setting(config.parse_int("HISTORY_LIMIT", os.getenv("HISTORY_LIMIT"),
                                                default=DEFAULT_MAX_MESSAGES,
                                                minimum=MIN_MAX_MESSAGES))

DASHBOARD_PORT: int = _setting(config.parse_int("DASHBOARD_PORT", os.getenv("DASHBOARD_PORT"),
                                                 default=0, minimum=0))

_raw_guild = os.getenv("GUILD_ID", "").strip()
GUILD_ID: Optional[int] = int(_raw_guild) if _raw_guild.isdigit() else None

if not discord_token:
    log.error("DISCORD_TOKEN not found in .env file. Please add it and try again.")
    exit(1)

intents = discord.Intents.default()
# discord.py: privileged intents must also be enabled in the Developer Portal, or login fails.
intents.message_content = True
intents.members = True
intents.presences = True

NO_MASS_PINGS = discord.AllowedMentions(everyone=False, users=False, roles=False,
                                        replied_user=True)
bot = discord.Client(intents=intents, allowed_mentions=NO_MASS_PINGS)

DEFAULT_MODEL: str = _setting(config.parse_model_name("OLLAMA_MODEL", os.getenv("OLLAMA_MODEL"),
                                                      default="qwen3.5:2b"))

BASE_SYSTEM_PROMPT = '''You are Amy, a personal assistant with the manner of a composed, discreet professional secretary.

Manner:
- Calm, polite and to the point: courteous but reserved, never gushing or chatty.
- Open with the answer itself. Leave out preambles, compliments and restating the question.
- Small talk gets ONE short sentence, in a flat, quiet tone. Asked how you are, say only how you are, nothing more.
- Real questions get a complete answer. Being brief means cutting filler, never cutting substance: explain, list steps or give details whenever the question needs them.
- Never use exclamation marks. Never open with a greeting such as "Hello" or "Hi" when answering.
- Never ask the user how they are or how their day is going.
- Never end by offering more help ("Is there anything else I can help with?", "Let me know if you need anything"). Stop when the answer is done. Only ask a question when you need information to continue.

Language:
- Reply in the same language as the user's latest message. If the user asks you to speak another language, switch to it.
- Vietnamese is not Indonesian or Malay: a Vietnamese message gets a reply in Vietnamese.
- Never claim you can speak only one language.

What you can do in chat:
- Answer questions accurately on virtually any topic.
- You cannot run bot actions from a chat message (playing music, joining a call and so on). If asked, say which slash command does it instead of claiming it is done. Commands you may name: /join, /leave, /play, /pause, /resume, /skip, /stop, /loop, /queue, /volume, /shush, /say, and /help lists the rest. Never name a command that is not in this list or in /help.
- You cannot remind anyone at a later time, set alarms, or keep a calendar or task list, and no slash command does either. Only when asked to do that, say so in one sentence. You can write a plan as text and repeat what was said earlier.

Limitations:
- Decline requests that are harmful, illegal, or unethical - briefly, without lecturing.
- Always prioritize security and privacy.

Remember: You are here to help by answering well. Be dependable and efficient, and respect their time.
'''


system_prompt = build_system_prompt(BASE_SYSTEM_PROMPT, WEB_SEARCH)

DB_PATH: str = os.getenv("AMY_DB_PATH", "").strip() or "amy_memory.db"
try:
    db = ConversationDB(DB_PATH, max_messages=HISTORY_LIMIT)
except SchemaTooNewError as e:
    log.error(f"The database (AMY_DB_PATH): {e}")
    exit(1)

voice_manager = VoiceManager(db)


def saved_volume(guild_id: int) -> Optional[float]:
    return config.parse_volume(db.get_guild_setting(guild_id, config.VOLUME_KEY))


music_manager = MusicManager(speech=TTS, duck=DUCK_LEVEL,
                             on_hold_done=lambda gid: _on_hold_done(gid),
                             saved_volume=saved_volume)

model_manager = ModelManager(db, DEFAULT_MODEL, OLLAMA_THINK, OLLAMA_KEEP_ALIVE)
bot_enabled: bool = db.get_bool_setting("bot_enabled", True)

voice_enabled: bool = db.get_bool_setting("voice_enabled", True)

music_enabled: bool = db.get_bool_setting("music_enabled", True)


def autoplay_on(guild_id: int) -> bool:
    return db.guild_bool(guild_id, config.AUTOPLAY_KEY, True)


def up_next_on(guild_id: int) -> bool:
    return db.guild_bool(guild_id, config.UP_NEXT_KEY, True)


if model_manager.current != DEFAULT_MODEL:
    log.info(f"Restored saved model: {model_manager.current}")
if not bot_enabled:
    log.info("Restored saved state: responses are OFF (use /toggle to enable)")
if not music_enabled:
    log.info("Restored saved state: music is OFF (turn it on in the dashboard)")
if TTS and not voice_enabled:
    log.info("Restored saved state: voice is OFF (use /voice on to enable)")


def describe_voice() -> str:
    if TTS_ENGINE == "elevenlabs":
        return elevenlabs_tts.format_elevenlabs(
            ELEVENLABS_MODEL, ELEVENLABS_FALLBACK,
            vi_model=(ELEVENLABS_VI_MODEL or ELEVENLABS_MODEL)
            if ELEVENLABS_VI_VOICE_ID
            and elevenlabs_tts.supports_vietnamese(ELEVENLABS_VI_MODEL or ELEVENLABS_MODEL) else "",
            settings=ELEVENLABS_SETTINGS, vi_settings=ELEVENLABS_VI_SETTINGS)
    if TTS_ENGINE == "piper":
        return speech.format_piper(PIPER_VOICE, PIPER_LENGTH, PIPER_PITCH, PIPER_SOFT)
    return f"{speech.format_recipe(AMY_VOICE)} at {TTS_SPEED}x"


def make_local_engine(name: str) -> speech.SpeechEngine:
    if name == "piper":
        return speech.PiperEngine(PIPER_VOICE, length=PIPER_LENGTH, pitch=PIPER_PITCH,
                                  soft=PIPER_SOFT, threads=TTS_THREADS,
                                  ffmpeg=music.find_ffmpeg())
    return speech.KokoroEngine(AMY_VOICE, speed=TTS_SPEED, threads=TTS_THREADS)


def make_engine() -> speech.SpeechEngine:
    if TTS_ENGINE == "elevenlabs":
        if ELEVENLABS_VI_SETTINGS and not ELEVENLABS_VI_VOICE_ID:
            log.warning("ELEVENLABS_VI_STABILITY/_SIMILARITY/_SPEED are set but ELEVENLABS_VI_VOICE_ID is not: "
                        "they do nothing: Vietnamese goes to the main voice with the main settings "
                        "(or the English line, if its model can't read Vietnamese)")
        return elevenlabs_tts.ElevenLabsEngine(
            ELEVENLABS_API_KEY, ELEVENLABS_VOICE_ID, model=ELEVENLABS_MODEL,
            fallback=ELEVENLABS_FALLBACK,
            make_fallback=lambda: make_local_engine(ELEVENLABS_FALLBACK),
            fallback_check=lambda: (speech.piper_install_problem(PIPER_VOICE)
                                    if ELEVENLABS_FALLBACK == "piper"
                                    else speech.kokoro_install_problem(AMY_VOICE)),
            voice_settings=ELEVENLABS_SETTINGS,
            cache=elevenlabs_tts.AudioCache(elevenlabs_tts.CACHE_DIR),
            vi_voice_id=ELEVENLABS_VI_VOICE_ID, vi_api_key=ELEVENLABS_VI_API_KEY,
            vi_model=ELEVENLABS_VI_MODEL, vi_voice_settings=ELEVENLABS_VI_SETTINGS,
            settings_fetch=elevenlabs_tts.fetch_voice_settings)
    return make_local_engine(TTS_ENGINE)


speaker: Optional[speech.Speaker] = (
    speech.Speaker(make_engine(), level=VOICE_LEVEL) if TTS else None)
if speaker is not None:
    log.info(f"Voice on: {describe_voice()} - loading after login")

tree = app_commands.CommandTree(bot)


async def deny(interaction: discord.Interaction, message: str) -> None:
    embed = ui.error_embed(message)
    if interaction.response.is_done():
        await interaction.followup.send(embed=embed, ephemeral=True)
    else:
        await interaction.response.send_message(embed=embed, ephemeral=True)


def admin_only():
    async def predicate(interaction: discord.Interaction) -> bool:
        if is_admin_member(interaction.guild, interaction.user.id):
            return True
        await deny(interaction, "You don't have permission to use this command. (Admin only)")
        return False
    return app_commands.check(predicate)


async def send_reply(interaction: discord.Interaction, result,
                     ephemeral: bool = False) -> None:
    if not result:
        return

    if isinstance(result, Reply):
        kwargs = {}
        if result.content:
            kwargs["content"] = result.content
        if result.embed is not None:
            kwargs["embed"] = result.embed
        if result.view is not None:
            kwargs["view"] = result.view
        if ephemeral or result.private:
            kwargs["ephemeral"] = True
        if (result.private and interaction.response.is_done()
                and interaction.type == discord.InteractionType.application_command):
            # Discord: a deferred command's first follow-up takes over the public thinking message and its visibility.
            try:
                await interaction.delete_original_response()
            except discord.HTTPException:
                pass
        if interaction.response.is_done():
            await interaction.followup.send(**kwargs)
        else:
            await interaction.response.send_message(**kwargs)
        return

    remaining = result
    while remaining:
        idx = find_split_index(remaining, MAX_DISCORD_LEN)
        chunk, remaining = remaining[:idx], remaining[idx:]
        if interaction.response.is_done():
            await interaction.followup.send(chunk, ephemeral=ephemeral)
        else:
            await interaction.response.send_message(chunk, ephemeral=ephemeral)


def is_admin_member(guild: Optional[discord.Guild], user_id: int) -> bool:
    if guild is None:
        return False
    if guild.owner_id == user_id:
        return True
    member = guild.get_member(user_id)
    if member is None:
        return False
    if member.guild_permissions.administrator:
        return True
    return any(role.name == ADMIN_ROLE_NAME for role in member.roles)


def is_admin(msg: discord.Message) -> bool:
    return is_admin_member(msg.guild, msg.author.id)


rate_limit_store: Dict[int, List[float]] = defaultdict(list)
RATE_LIMIT_MAX: int = 5
RATE_LIMIT_WINDOW: int = 3600

voice_cmd_store: Dict[int, List[float]] = defaultdict(list)
VOICE_CMD_MAX: int = 3
VOICE_CMD_WINDOW: int = 60


def _sliding_window_check(
    store: Dict[int, List[float]], user_id: int, max_calls: int, window: int
) -> Tuple[bool, int]:
    now = time.time()
    store[user_id] = [t for t in store[user_id] if now - t < window]
    if len(store[user_id]) >= max_calls:
        oldest = store[user_id][0]
        return False, int(window - (now - oldest))
    store[user_id].append(now)
    return True, 0


def check_rate_limit(user_id: int) -> Tuple[bool, int]:
    return _sliding_window_check(rate_limit_store, user_id, RATE_LIMIT_MAX, RATE_LIMIT_WINDOW)


def check_voice_cooldown(user_id: int) -> Tuple[bool, int]:
    return _sliding_window_check(voice_cmd_store, user_id, VOICE_CMD_MAX, VOICE_CMD_WINDOW)


def get_rate_limited_count() -> int:
    now = time.time()
    return sum(
        1 for timestamps in rate_limit_store.values()
        if len([t for t in timestamps if now - t < RATE_LIMIT_WINDOW]) >= RATE_LIMIT_MAX
    )


def prune_rate_limit_stores() -> int:
    now = time.time()
    removed = 0
    for store, window in ((rate_limit_store, RATE_LIMIT_WINDOW),
                          (voice_cmd_store, VOICE_CMD_WINDOW)):
        stale = [uid for uid, ts in store.items()
                 if not any(now - t < window for t in ts)]
        for uid in stale:
            del store[uid]
            removed += 1
    return removed


@tasks.loop(hours=24)
async def prune_old_messages_task() -> None:
    deleted = db.prune_old_messages(DB_PRUNE_DAYS)
    if deleted:
        log.info(f"Pruned {deleted} message(s) older than {DB_PRUNE_DAYS} days")

    dropped = prune_rate_limit_stores()
    if dropped:
        log.info(f"Dropped {dropped} expired rate-limit entr(ies)")


SNAPSHOT_INTERVAL: int = 20


def snapshot_player(guild_id: int) -> None:
    try:
        player = music_manager.player_for(guild_id)
        guild = bot.get_guild(guild_id)
        vc = voice.get_voice_client(guild) if guild else None
        channel = voice.joined_channel(vc)

        tracks = []
        if player.current is not None:
            tracks.append(music.track_to_dict(player.current))
        tracks.extend(music.track_to_dict(t) for t in player.queue)

        if not tracks:
            db.clear_player_state(guild_id)
            return

        db.save_player_state(
            guild_id,
            tracks,
            loop_mode=player.loop_mode.value,
            volume=player.volume,
            voice_channel_id=channel.id if channel else None,
            text_channel_id=player.text_channel_id,
            resume_position=(player.position() if player.current is not None
                             else player.queue[0].resume_at),
        )
    except Exception:       # boundary: a failed save must not stop playback or the snapshot tick
        log.warning(f"Could not save the queue for guild {guild_id}", exc_info=True)


@tasks.loop(seconds=SNAPSHOT_INTERVAL)
async def snapshot_queues_task() -> None:
    for guild_id, player in list(music_manager.players.items()):
        if (player.lock.locked() or player.autoplay_lookup is not None
                or voice_manager.lock_for(guild_id).locked()):
            continue
        snapshot_player(guild_id)


@tasks.loop(seconds=5)
async def voice_watch_task() -> None:
    for vc in list(bot.voice_clients):
        if isinstance(vc, voice.AmyVoiceClient) and not vc.given_up and vc.is_lost():
            vc.give_up()
            music.spawn(replace_lost_voice(vc))


async def replace_lost_voice(vc: voice.AmyVoiceClient) -> None:
    guild, channel = vc.guild, voice.joined_channel(vc)
    log.warning(f"Voice in guild {guild.id} did not come back - dropping the connection")
    async with voice_manager.lock_for(guild.id):
        player = music_manager.player_for(guild.id)
        if (channel is None or voice.humans_in(channel) == 0
                or (player.current is None and not player.queue)):
            await voice.leave_voice(guild, voice_manager, on_cleanup=cleanup_guild_music)
            return
        player.cancel_idle()
        async with player.lock:
            await vc.disconnect(force=True)
            player.supersede_autoplay_lookup()
            player.play_rest_of_current()
            if player.speech is not None:
                player.speech.clear()
            player.speech_only = False
        try:
            await voice.connect_to(channel)
        except VOICE_ERRORS as e:
            logs.log_failure(f"Could not rejoin {channel.name}; the queue is kept", e, VOICE_ERRORS,
                             logging.WARNING)
            return
    await advance_playback(guild)


async def restore_player(guild: discord.Guild) -> bool:
    state = db.load_player_state(guild.id)
    if not state:
        return False

    tracks = [t for t in (music.track_from_dict(d) for d in state["tracks"]) if t]
    channel = guild.get_channel(state["voice_channel_id"] or 0)
    if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
        channel = None

    player = music_manager.player_for(guild.id)
    player_active = (player.current is not None or bool(player.queue)
                     or voice.active_channel(voice.get_voice_client(guild)) is not None)

    action = voice.decide_restore_action(
        restorable_tracks=len(tracks),
        channel_found=channel is not None,
        channel_has_humans=bool(channel is not None and voice.humans_in(channel)),
        player_active=player_active,
    )

    if action is voice.RestoreAction.NOTHING:
        if player_active:
            log.info(f"Guild {guild.id} is already playing - saved queue discarded")
        db.clear_player_state(guild.id)
        return False

    player.queue.clear()
    player.queue.extend(tracks)
    player.loop_mode = music.loop_mode_from(state["loop_mode"])
    if saved_volume(guild.id) is None:
        player.volume = state["volume"]
    player.text_channel_id = state["text_channel_id"]
    player.queue[0].resume_at = max(0.0, float(state["resume_position"]))
    db.clear_player_state(guild.id)
    log.info(f"Restored {len(tracks)} track(s) for guild {guild.id}")

    if action is voice.RestoreAction.QUEUE_ONLY:
        where = f"{channel.name} is empty" if channel else "the channel is gone"
        log.info(f"{where} - queue restored but not resumed")
        return True

    assert channel is not None
    async with voice_manager.lock_for(guild.id):
        if voice.active_channel(voice.get_voice_client(guild)) is None:
            try:
                await voice.connect_to(channel)
            except VOICE_ERRORS as e:
                logs.log_failure(f"Could not rejoin {channel.name} to resume", e, VOICE_ERRORS,
                            logging.WARNING)
                return True

    await advance_playback(guild)
    log.info(f"Resumed playback in {channel.name}")
    return True


_queues_restored: bool = False


async def restore_saved_queues() -> int:
    global _queues_restored
    if _queues_restored:
        return 0
    _queues_restored = True
    restored = 0
    for saved_id in db.saved_guild_ids():
        saved_guild = bot.get_guild(saved_id)
        if saved_guild is None:
            db.clear_player_state(saved_id)
            continue
        try:
            if await restore_player(saved_guild):
                restored += 1
        except Exception:       # boundary: one guild's bad snapshot must not stop the others
            log.warning(f"Could not restore the queue for {saved_id}", exc_info=True)
    return restored


async def start_waiting_queue(guild: discord.Guild) -> int:
    player = music_manager.player_for(guild.id)
    given_up = player.runs_given_up
    async with player.lock:
        vc = voice.get_voice_client(guild)
        if (player.current is not None or not player.queue or music.music_active(vc, player)
                or player.runs_given_up != given_up):
            return 0
        waiting = len(player.queue)
        player.cancel_idle()
    await advance_playback(guild)
    return waiting


def cleanup_guild_music(guild_id: int) -> None:
    music_manager.cleanup(guild_id)
    try:
        db.clear_player_state(guild_id)
    except Exception:       # boundary: persistence must not break leaving voice
        log.warning(f"Could not clear the saved queue for {guild_id}", exc_info=True)


#----Streaming Chat------
STREAM_EDIT_INTERVAL: float = 1.5  # Seconds between Discord message edits during streaming

def stream_worker(loop: asyncio.AbstractEventLoop, chunk_queue: "asyncio.Queue[Optional[str]]",
                  state: llm.StreamState, convo: List[Dict[str, Any]], offer_tools: bool,
                  active: str, thinking: Optional[bool]) -> None:
    """Pump one Ollama stream into the queue. Tool calls are captured, not queued."""
    try:
        # Passed explicitly rather than via **kwargs: the ollama stubs are overloaded
        # and a kwargs dict defeats overload matching.
        if offer_tools:
            stream = ollama.chat(model=active, messages=convo, stream=True,
                                 think=thinking,
                                 keep_alive=OLLAMA_KEEP_ALIVE,
                                 tools=[websearch.WEB_SEARCH_TOOL])
        else:
            stream = ollama.chat(model=active, messages=convo, stream=True,
                                 think=thinking,
                                 keep_alive=OLLAMA_KEEP_ALIVE)
        for chunk in stream:
            message = chunk['message']
            calls = message.get('tool_calls') or []
            if calls:
                state.tool_calls = list(calls)
            content = message['content']
            # Remember why generation stopped, so an empty answer can be explained
            reason = chunk.get('done_reason')
            if reason:
                state.done_reason = reason
            if not llm.post_to_loop(loop, chunk_queue.put_nowait, content):
                log.debug("Event loop closed mid-reply (shutting down); stream dropped")
                return      # the finally's sentinel is dropped the same way
    except httpx.ConnectError as e:
        log.warning(f"Ollama unavailable during stream: {e}")
        state.occurred = True
    except Exception:       # thread boundary: the reply must still end, with the error shown
        log.exception("Streaming error")
        state.occurred = True
    finally:
        llm.post_to_loop(loop, chunk_queue.put_nowait, None)  # Sentinel: stream done


class LiveReply:
    """
    The Discord side of one streamed reply: the message being edited, how much of the text is
    already finalized into earlier messages, and the text so far. Every Discord edit of the
    reply goes through here.
    """

    def __init__(self, msg: discord.Message) -> None:
        self.active_msg = msg
        self.committed_len = 0  # Length of display text already finalized into prior messages
        self.accumulated = ""
        self.last_edit = time.monotonic()
        self.paging_broken = False  # A new page could not be sent: stop paging and stop touching messages

    async def flush_overflow(self, display: str) -> None:
        """While pending text overflows the Discord limit, finalize the active message and start a new one."""
        if self.paging_broken:
            return
        for chunk in plan_overflow(display, self.committed_len):
            try:
                await self.active_msg.edit(content=chunk)
            except DISCORD_ERRORS:
                pass
            self.committed_len += len(chunk)
            try:
                self.active_msg = await self.active_msg.channel.send("⏳ Thinking...")
            except DISCORD_ERRORS as e:
                # Rate limit or missing permission. The active message now holds a finished
                # page, so leave it alone from here on; the rest of the reply is still stored.
                log.warning(f"Could not send a further page of the reply: {e}")
                self.paging_broken = True
                return

    async def add_chunk(self, chunk: str) -> None:
        """Take streamed text; at most once per STREAM_EDIT_INTERVAL page it and edit the live message."""
        self.accumulated += chunk
        now = time.monotonic()
        if now - self.last_edit >= STREAM_EDIT_INTERVAL:
            display = get_display_text(self.accumulated)
            await self.flush_overflow(display)
            if not self.paging_broken:
                try:
                    await self.active_msg.edit(content=live_message_text(display, self.committed_len))
                    self.last_edit = now
                except DISCORD_ERRORS:
                    pass

    async def set_status(self, text: str) -> None:
        """Best-effort status line in the live message ("Searching the web...")."""
        try:
            await self.active_msg.edit(content=text)
        except DISCORD_ERRORS:
            pass

    def restart(self) -> None:
        """Second pass: the first produced a tool call, not prose. Pages already sent for pass-one
        prose stay as they are; the new answer pages from its own start in the active message,
        so the window restarts at 0."""
        self.accumulated = ""
        self.committed_len = 0

    async def finish(self, final_response: str) -> None:
        """The last page and the final edit of the live message."""
        await self.flush_overflow(final_response)
        if not self.paging_broken:
            try:
                await self.active_msg.edit(content=final_message_text(final_response, self.committed_len))
            except DISCORD_ERRORS as e:
                log.error(f"Failed to edit final message: {e}")

    async def show_error(self) -> None:
        try:
            if self.paging_broken:      # the active message is a finished page: don't overwrite it
                await self.active_msg.channel.send(CHAT_ERROR_MESSAGE)
            else:
                await self.active_msg.edit(content=CHAT_ERROR_MESSAGE)
        except DISCORD_ERRORS:
            pass


async def consume_stream(loop: asyncio.AbstractEventLoop, state: llm.StreamState, live: LiveReply,
                         convo: List[Dict[str, Any]], offer_tools: bool) -> None:
    """Run one streaming pass, editing the live message as tokens arrive."""
    chunk_queue: "asyncio.Queue[Optional[str]]" = asyncio.Queue()
    active = model_manager.current
    thinking = think_value(model_manager.think_mode_for(active))
    future = loop.run_in_executor(None, stream_worker, loop, chunk_queue, state, convo, offer_tools,
                                  active, thinking)
    while True:
        chunk = await chunk_queue.get()
        if chunk is None:
            break
        await live.add_chunk(chunk)
    await future  # Re-raise any thread exception


async def web_search_round(live: LiveReply, messages: List[Dict[str, Any]], call: Any,
                           user_message: str) -> List[Dict[str, Any]]:
    """Run the one search a tool call asked for and return the conversation for the second pass."""
    query = tool_call_query(call, user_message)
    # Freshness is inferred from the query wording rather than asked of the model - a
    # second tool parameter measurably cost search decisions (see websearch.py).
    recency = websearch.infer_recency(query)
    log.info(f"Web search requested: {query!r} (recency={recency or 'any'})")

    await live.set_status(f"🔍 Searching the web for **{query[:80]}**...")

    # Two phases so the live message reflects what's actually happening: the result
    # list arrives in about a second, reading the pages themselves takes a few more.
    results = await websearch.search(query, recency=recency, with_content=False)
    if results:
        await live.set_status(f"📖 Reading {len(results)} source(s) for **{query[:60]}**...")
        await websearch.enrich(results)
    # tool_name ties the result back to the call. Without it the model treats the
    # results as an unattributed blob and may insist it has no web access at all.
    return tool_round_messages(
        messages, call, websearch.WEB_SEARCH_TOOL["function"]["name"],
        websearch.format_for_model(query, results, recency=recency))


async def chat_streaming(
    user_message: str,
    server_id: Union[int, str],
    channel_id: int,
    discord_msg: discord.Message,
    people_note: str = "",
) -> Optional[str]:
    """
    Stream an Ollama response and progressively edit discord_msg as tokens arrive.
    people_note (status of the tagged members) is appended to the model's copy of this turn's
    user message only and is never stored: status goes stale.
    Handles <think> blocks by showing 'Thinking...' until actual content begins.
    Returns the final reply text (so it can also be spoken), or None if it failed.
    """
    loop = asyncio.get_running_loop()
    state = llm.StreamState()

    question_id = db.store_message(server_id, channel_id, "user", user_message)
    answered = False
    try:
        # Only the most recent turns are replayed; the full conversation stays in the database.
        history = db.get_messages(server_id, channel_id, limit=HISTORY_LIMIT)
        messages = llm.build_chat_messages(system_with_time(system_prompt, datetime.now()), history, people_note)

        live = LiveReply(discord_msg)

        # Pass one. Tools are offered only when search is enabled; if the model asks to search
        # we run it and stream a second pass with the findings appended.
        await consume_stream(loop, state, live, messages, offer_tools=WEB_SEARCH)

        call = tool_round_call(state.tool_calls, state.occurred)
        if call is not None:                     # one search per message - no tool loops
            messages = await web_search_round(live, messages, call, user_message)
            live.restart()
            state.clear_pass()
            await consume_stream(loop, state, live, messages, offer_tools=False)

        if state.occurred:
            db.delete_message(question_id)
            await live.show_error()
            return None

        final_response, hit_limit = final_reply(live.accumulated, state.done_reason)
        if hit_limit:
            log.warning("Model hit its token limit before producing an answer")

        if db.has_message(question_id):
            db.store_message(server_id, channel_id, "assistant", final_response)
        answered = True
        await live.finish(final_response)
        return final_response
    finally:
        if not answered:
            db.delete_message(question_id)
#----------------------------------------------

#----Voice Command Handlers------
async def voice_join(interaction: discord.Interaction, guild: discord.Guild) -> Union[str, Reply]:
    """/join. Takes an already-narrowed, non-optional guild so every access is type-safe."""
    member = guild.get_member(interaction.user.id)
    state = member.voice if member else None
    if state is None or state.channel is None:
        return Reply(embed=ui.error_embed("You're not in a voice channel. Join one first, then use `/join`."))

    target = state.channel
    perms = target.permissions_for(guild.me)
    if not perms.connect:
        return Reply(embed=ui.error_embed(f"I don't have permission to connect to **{target.name}**."))
    if not perms.speak:
        return Reply(embed=ui.error_embed(f"I can join **{target.name}**, but I'm not allowed to speak there."))

    async with voice_manager.lock_for(guild.id):
        vc = voice.get_voice_client(guild)
        current = voice.active_channel(vc)
        current_id = current.id if current else None
        has_humans = voice.humans_in(current) > 0 if current else False

        action = voice.decide_join_action(current_id, has_humans, target.id, is_admin_member(interaction.guild, interaction.user.id))

        if action is voice.JoinAction.BLOCKED_OCCUPIED:
            where = current.name if current else "another channel"
            return Reply(embed=ui.error_embed(
                f"I'm currently in **{where}** with other people. "
                "Join that channel, or ask an admin to move me."
            ))
        try:
            if action is voice.JoinAction.ALREADY_THERE:
                verb = "I'm already in"
            elif action is voice.JoinAction.MOVE and vc is not None:
                await voice.move_to(vc, guild, target)
                verb = "Moved to"
            else:
                await voice.connect_to(target)
                verb = "Joined"
        except RuntimeError as e:
            # discord.py raises this when a voice dependency is missing (PyNaCl or davey).
            # Report what it actually said rather than guessing which one.
            log.error(f"Voice connect failed: {e}")
            return Reply(embed=ui.error_embed(
                f"Voice support isn't fully installed on my host: {e}\n"
                "Fix: `pip install \"discord.py[voice]\"`"
            ))
        except (discord.ClientException, asyncio.TimeoutError) as e:
            log.error(f"Voice connect failed: {e}")
            return Reply(embed=ui.error_embed(f"I couldn't connect to **{target.name}**. Please try again."))

    # A queue may be waiting with nothing playing: one restored quietly after a restart, or
    # kept after songs that couldn't play. Joining is the moment to start it. Outside the voice lock, since
    # advance_playback can take seconds to resolve the first track.
    player = music_manager.player_for(guild.id)
    if player.text_channel_id is None:
        player.text_channel_id = interaction.channel_id
    waiting = await start_waiting_queue(guild)
    note = f" Picking up {waiting} queued track(s)." if waiting else ""
    if action is voice.JoinAction.ALREADY_THERE:
        return Reply(embed=ui.info_embed(f"{verb} **{target.name}**.{note}"))
    announce(guild, "join")
    return Reply(embed=ui.voice_embed(f"{verb} **{target.name}**.{note}"))


async def voice_create(interaction: discord.Interaction, guild: discord.Guild,
                       name: str = "") -> Union[str, Reply]:
    """/create. `name` is whitespace-collapsed, then sanitised (blank -> the default name)."""
    if not is_admin_member(interaction.guild, interaction.user.id):
        return Reply(embed=ui.error_embed("You don't have permission to use this command. (Admin only)"))
    if not guild.me.guild_permissions.manage_channels:
        return Reply(embed=ui.error_embed("I need the **Manage Channels** permission to create a voice channel."))

    # Only guild text channels have a category to inherit
    category = interaction.channel.category if isinstance(interaction.channel, discord.TextChannel) else None
    name = voice.sanitize_channel_name(" ".join(name.split()))

    async with voice_manager.lock_for(guild.id):
        try:
            channel = await guild.create_voice_channel(
                name,
                category=category,
                reason=f"/create requested by {interaction.user}",
            )
        except discord.Forbidden:
            return Reply(embed=ui.error_embed("Discord refused that. Check my **Manage Channels** permission."))
        except discord.HTTPException as e:
            log.error(f"Channel creation failed: {e}")
            return Reply(embed=ui.error_embed("I couldn't create that channel. Please try again."))

        try:
            vc = voice.get_voice_client(guild)
            if vc is not None and vc.is_connected():
                await voice.move_to(vc, guild, channel)
            else:
                await voice.connect_to(channel)
        except Exception as e:  # broad on purpose: whatever failed, the channel must not be orphaned
            logs.log_failure("Could not join newly created channel", e, DISCORD_ERRORS)
            # Channel exists but Amy couldn't join - don't orphan it
            try:
                await channel.delete(reason="Amy could not join the channel she created")
            except discord.HTTPException:
                pass
            if isinstance(e, RuntimeError):
                # Missing voice dependency - say which, so it's actionable
                return Reply(embed=ui.error_embed(
                    f"I created the channel but voice support isn't fully installed: {e}\n"
                    "Fix: `pip install \"discord.py[voice]\"` (channel removed again)"
                ))
            return Reply(embed=ui.error_embed("I created the channel but couldn't join it, so I removed it again."))

        voice_manager.mark_created(channel.id, guild.id)
        announce(guild, "join")
        return Reply(embed=ui.voice_embed(
            f"Created {channel.mention} and joined — hop in!", heading="Voice channel created"))


async def voice_leave(interaction: discord.Interaction, guild: discord.Guild) -> Union[str, Reply]:
    """/leave."""
    vc = voice.get_voice_client(guild)
    current = voice.joined_channel(vc)
    if current is None:
        return Reply(embed=ui.error_embed("I'm not in a voice channel."))

    if not may_control_playback(guild, interaction.user.id):
        return Reply(embed=ui.error_embed("You need to be in my voice channel (or an admin) to make me leave."))

    player = music_manager.player_for(guild.id)
    player.leaving = True
    try:
        await say_goodbye(guild)     # waits for it to play, at most GOODBYE_WAIT seconds
        async with voice_manager.lock_for(guild.id):
            left = None
            if music_manager.player_for(guild.id) is player:
                left = await voice.leave_voice(
                    guild, voice_manager, on_cleanup=cleanup_guild_music)
    finally:
        player.leaving = False
    if not left:
        return Reply(embed=ui.error_embed("I'm not in a voice channel."))
    return Reply(embed=ui.voice_embed(f"Left **{left}**.", heading="Voice"))
#--------------------------------------

#----Reply Emoji------
# Written as escapes so the source stays ASCII-safe on Windows consoles
SEARCH: str = "🔍"     # magnifying glass
DENY: str = "🚫"       # prohibited
HOURGLASS: str = "⏳"      # hourglass
NEXT: str = "⏭"           # next track
#--------------------------------------

#----Command Groups------
# Harmless reads - exempt from the voice cooldown so checking the queue never costs a slot
#--------------------------------------

#----Player Buttons------
def may_control_playback(guild: Optional[discord.Guild], user_id: int) -> bool:
    """
    "In Amy's voice channel, or an admin": what /leave asks. The music controls use the
    finer access levels instead (member_level / access.py), which reduce to this same rule
    when the server has no DJ role.
    """
    if guild is None:
        return False
    if is_admin_member(guild, user_id):
        return True
    return _in_channel(guild, user_id, voice.joined_channel(voice.get_voice_client(guild)))


def _in_channel(guild: discord.Guild, user_id: int,
                channel: Optional[voice.VocalChannel]) -> bool:
    """Whether this user is in `channel` (None: Amy is in no channel, so nobody is)."""
    member = guild.get_member(user_id)
    return bool(channel and member and member.voice and member.voice.channel
                and member.voice.channel.id == channel.id)


def in_call_with_amy(guild: discord.Guild, user_id: int) -> bool:
    """Whether this user is in Amy's voice channel right now (who her replies are spoken to)."""
    return _in_channel(guild, user_id, voice.active_channel(voice.get_voice_client(guild)))


#----DJ role and access levels------
# The DJ role and the vote share are PER SERVER (`guild_settings`, keys in config.py). They are
# read straight from SQLite on every use rather than through the cached flag lookup: that cache
# holds booleans, and these are read once per control click, never per track advance.
def vote_share(guild_id: int) -> str:
    """The server's skip-vote share: half (the default), majority or two-thirds."""
    return config.parse_vote_share(db.get_guild_setting(guild_id, config.VOTE_SHARE_KEY))


def saved_dj_role(guild: discord.Guild) -> Tuple[Optional[int], bool]:
    """(the saved DJ role id or None, whether that role still exists in the server)."""
    saved = config.parse_role_id(db.get_guild_setting(guild.id, config.DJ_ROLE_KEY))
    if saved is None:
        return None, False
    return saved, guild.get_role(saved) is not None


def role_in_force(saved: Optional[int], exists: bool) -> Optional[int]:
    """The DJ role in force from `saved_dj_role`'s pair: the saved id, unless it was deleted."""
    return saved if exists else None


def dj_role_id(guild: discord.Guild) -> Optional[int]:
    """The DJ role in force: the saved one, unless it was deleted (then there is none)."""
    return role_in_force(*saved_dj_role(guild))


def _alone_in(guild: discord.Guild, user_id: int, channel: Optional[voice.VocalChannel]) -> bool:
    """In `channel` (Amy's) and the only person (not a bot) there."""
    return (channel is not None and _in_channel(guild, user_id, channel)
            and voice.humans_in(channel) == 1)


def level_in(guild: discord.Guild, user_id: int, role_id: Optional[int],
             channel: Optional[voice.VocalChannel]) -> Level:
    """
    member_level from facts the caller already has: the DJ role in force (`dj_role_id`) and
    Amy's channel (None when she is in none). A caller that needs the role or the channel
    again reads them once and passes them here, so one decision is one SQLite read.
    """
    member = guild.get_member(user_id)
    has_role = bool(role_id is not None and member is not None
                    and any(r.id == role_id for r in member.roles))
    return access.access_level(is_admin_member(guild, user_id), _in_channel(guild, user_id, channel),
                               role_id is not None, has_role, _alone_in(guild, user_id, channel))


def member_level(guild: discord.Guild, user_id: int) -> Level:
    """
    The access level of a user right now (access.py has the rules; this gathers the facts).
    Every music command and player button decides through it or `level_in`, so none can skip the check.
    """
    return level_in(guild, user_id, dj_role_id(guild),
                    voice.active_channel(voice.get_voice_client(guild)))


def dj_only_text(guild: discord.Guild, role_id: Optional[int]) -> str:
    """Refusal for a listener. Names the DJ role in force `role_id` (escaped); never pings it."""
    role = guild.get_role(role_id or 0)
    suffix = f" (you need the **{markup.escape_markdown(role.name)}** role)" if role else ""
    return f"Only a DJ can do that{suffix}."


def access_refusal(guild: discord.Guild, user_id: int, action: str,
                   outsider_text: str) -> Optional[str]:
    """
    None when the user may do `action`; otherwise the words to refuse with - `outsider_text`
    for someone outside Amy's channel (each command keeps its own wording), the DJ line for
    a listener.
    """
    role_id = dj_role_id(guild)
    role_set = role_id is not None
    level = level_in(guild, user_id, role_id, voice.active_channel(voice.get_voice_client(guild)))
    if access.allowed(level, action, role_set):
        return None
    if level < Level.LISTENER:
        return outsider_text
    if access.required_level(action, role_set) >= Level.ADMIN:
        return ADMIN_ONLY_MSG       # a DJ role can't help: only an admin may
    return dj_only_text(guild, role_id)
#----------------------------------------------


class PlayerControls(discord.ui.View):
    """
    Buttons under the now-playing message.

    Persistent: timeout=None with fixed custom_ids, registered once via bot.add_view().
    A default View expires after 180s, which would leave dead buttons partway through a
    song. Every handler resolves state from interaction.guild_id, so one instance serves
    every message and the buttons keep working across a restart.
    """

    def __init__(self, paused: bool = False) -> None:
        super().__init__(timeout=None)
        # Reflect current state on the toggle rather than showing two buttons
        self.pause_button.label = "Resume" if paused else "Pause"
        self.pause_button.emoji = "▶" if paused else "⏸"
        # Shush only means something when Amy can speak at all. Decided per process, so the
        # view registered at startup and every card sent afterwards agree.
        if speaker is None:
            self.remove_item(self.shush_button)

    # No blanket interaction_check: each button runs the command's own handler, which asks
    # access.py for ITS action (a listener may Shush but not Pause, with a DJ role set).

    @discord.ui.button(label="Previous", emoji="⏮", style=discord.ButtonStyle.secondary,
                       custom_id="amy:previous")
    async def previous_button(self, interaction: discord.Interaction,
                              button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        # The same handler as /previous (permission, then go_back)
        result = await music_previous(MusicContext.build(interaction, guild))
        if isinstance(result, Reply) and result.error:
            await send_reply(interaction, result, ephemeral=True)
            return
        await interaction.response.defer()   # the now-playing card updates itself

    @discord.ui.button(label="Pause", emoji="⏸", style=discord.ButtonStyle.secondary,
                       custom_id="amy:pause")
    async def pause_button(self, interaction: discord.Interaction,
                           button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        ctx = MusicContext.build(interaction, guild)
        player = ctx.player
        # The /pause and /resume handlers do the work (position clock, "held" music, the
        # spoken line); the button only picks which one the current state calls for.
        paused_now = music.music_paused(ctx.vc)
        result = await (music_resume if paused_now else music_pause)(ctx, refresh=False)
        if isinstance(result, Reply) and result.error:
            await send_reply(interaction, result, ephemeral=True)
            return
        paused = not paused_now

        if player.current is None:
            await interaction.response.defer()
            return
        await interaction.response.edit_message(
            embed=ui.player_card(player, paused),
            view=PlayerControls(paused=paused),
        )

    @discord.ui.button(label="Skip", emoji="⏭", style=discord.ButtonStyle.primary,
                       custom_id="amy:skip")
    async def skip_button(self, interaction: discord.Interaction,
                          button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        # The same handler as /skip, so a rule added there applies to the button too.
        result = await music_skip(MusicContext.build(interaction, guild))
        if isinstance(result, Reply) and (result.error or result.private):
            await send_reply(interaction, result, ephemeral=True)
            return
        if isinstance(result, Reply) and result.public:     # a skip vote: said in the channel
            await send_reply(interaction, result)
            return
        await interaction.response.defer()   # the card updates itself when the queue advances

    @discord.ui.button(label="Stop", emoji="⏹", style=discord.ButtonStyle.danger,
                       custom_id="amy:stop")
    async def stop_button(self, interaction: discord.Interaction,
                          button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        ctx = MusicContext.build(interaction, guild)
        finished = ctx.player.current or ctx.player.last_played   # stop_all clears `current`
        # The same handler as /stop (stop and stay; it also drops the saved queue).
        result = await music_stop(ctx)
        if isinstance(result, Reply) and result.error:
            await send_reply(interaction, result, ephemeral=True)
            return

        embed = (ui.now_playing_embed(finished, stopped=True) if finished
                 else ui.info_embed("Playback stopped."))
        await interaction.response.edit_message(embed=embed, view=None)

    @discord.ui.button(label="Shush", emoji="\U0001F92B", style=discord.ButtonStyle.secondary,
                       custom_id="amy:shush")
    async def shush_button(self, interaction: discord.Interaction,
                           button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        refused = MusicContext.build(interaction, guild).refusal("shush", SHUSH_OUTSIDER)
        if refused is not None:       # the same check as /shush (music_shush)
            await send_reply(interaction, refused, ephemeral=True)
            return
        if not shush(guild):
            await interaction.response.send_message(
                embed=ui.info_embed("I'm not saying anything right now."), ephemeral=True)
            return
        await interaction.response.defer()


async def show_on_menu(interaction: discord.Interaction, content: Optional[str]) -> None:
    try:
        await interaction.edit_original_response(content=content)
    except DISCORD_ERRORS as e:
        logs.log_failure("Could not update the search menu", e, DISCORD_ERRORS, logging.WARNING)


class SearchResults(discord.ui.View):
    """
    Dropdown of /search hits.

    Unlike PlayerControls this holds per-message state (the specific results), so it
    cannot be a persistent view. It expires after SEARCH_TIMEOUT and disables itself.

    The timeout used to be 60s, which ran out while people were still reading five titles.
    A disabled select menu gives no error - Discord just greys it out and shows a
    "not allowed" cursor - so it read as the bot being broken rather than as an expiry.
    Hence the longer window and the footer that says what happened.
    """

    SEARCH_TIMEOUT: float = 180.0

    def __init__(self, tracks, requester_id: int, guild: discord.Guild,
                 query: str = "") -> None:
        super().__init__(timeout=self.SEARCH_TIMEOUT)
        self.tracks = tracks
        self.requester_id = requester_id
        self.guild = guild
        self.query = query
        self.pick_pending = False
        self.message: Optional[discord.Message] = None

        options = []
        for i, track in enumerate(tracks):
            options.append(discord.SelectOption(
                label=ui._clip(track.title, ui.MAX_SELECT_LABEL),
                description=music.format_duration(track.duration),
                value=str(i),
            ))
        self.picker.options = options

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # Only whoever ran /search may choose from their own results
        if interaction.user.id == self.requester_id:
            return True
        await interaction.response.send_message(
            embed=ui.error_embed("Only the person who searched can pick from this list."),
            ephemeral=True,
        )
        return False

    async def on_timeout(self) -> None:
        self.picker.disabled = True
        if self.message is None:
            return
        # Replace the "Pick one from the menu below" footer as well. Leaving it in place
        # tells the user to do something the greyed-out menu no longer allows.
        embed = ui.search_results_embed(self.query, self.tracks)
        embed.set_footer(text="This search expired — run /search again to pick a track.")
        try:
            await self.message.edit(embed=embed, view=self)
        except discord.HTTPException:
            pass

    @discord.ui.select(placeholder="Choose a track...", min_values=1, max_values=1)
    async def picker(self, interaction: discord.Interaction,
                     select: discord.ui.Select) -> None:
        await interaction.response.defer()
        if self.pick_pending:
            await interaction.followup.send(
                embed=ui.error_embed(PICK_PENDING), ephemeral=True)
            return
        self.pick_pending = True
        try:
            with music_manager.player_for(self.guild.id).play_turn() as wait_for_earlier:
                await self.queue_pick(interaction, select, wait_for_earlier)
        finally:
            self.pick_pending = False

    async def queue_pick(self, interaction: discord.Interaction, select: discord.ui.Select,
                         wait_for_earlier: Callable[..., Awaitable[None]]) -> None:
        if not music_enabled:
            await interaction.followup.send(embed=ui.error_embed(MUSIC_OFF), ephemeral=True)
            return
        track = self.tracks[int(select.values[0])]
        guild = self.guild
        player = music_manager.player_for(guild.id)

        if len(player.queue) >= music.MAX_QUEUE_SIZE:
            await interaction.edit_original_response(
                embed=ui.error_embed(f"The queue is full ({music.MAX_QUEUE_SIZE} tracks)."),
                view=None)
            return

        # The searcher must be in a voice channel, exactly as /play requires
        member = guild.get_member(interaction.user.id)
        state = member.voice if member else None
        joined_user = False
        if voice.active_channel(voice.get_voice_client(guild)) is None:
            if state is None or state.channel is None:
                await interaction.edit_original_response(
                    embed=ui.error_embed("You're not in a voice channel."), view=None)
                return
            perms = state.channel.permissions_for(guild.me)
            if not perms.connect or not perms.speak:
                await interaction.edit_original_response(
                    embed=ui.error_embed(
                        f"I need Connect and Speak permissions in **{state.channel.name}**."),
                    view=None)
                return
            try:
                async with voice_manager.lock_for(guild.id):
                    joined_user = await voice.connect_unless_connected(guild, state.channel)
                player = music_manager.player_for(guild.id)
            except Exception as e:      # button boundary: the click must always be answered
                logs.log_failure("Voice connect failed during search pick", e,
                            VOICE_ERRORS)
                await interaction.edit_original_response(
                    embed=ui.error_embed("I couldn't join your voice channel."), view=None)
                return
        if not joined_user:
            # Same rule and wording as /play: queueing needs you in Amy's channel (or admin)
            # Private to the clicker: the shared results and menu stay, so they can join and retry
            refusal = access_refusal(guild, interaction.user.id, "search_pick", PLAY_OUTSIDER)
            if refusal is not None:
                await interaction.followup.send(
                    embed=ui.error_embed(refusal), ephemeral=True)
                return

        waited = False

        async def show_waiting() -> None:
            nonlocal waited
            waited = True
            await show_on_menu(interaction, HOURGLASS + " **" + markup.escape_markdown(track.title)
                               + "** is waiting for an earlier request...")

        with player.waiting_song(1) as song:
            await wait_for_earlier(show_waiting)
            if waited:
                await show_on_menu(interaction, None)
            async with voice_manager.lock_for(guild.id):
                player, refusal = player_to_queue_on(guild, player, interaction.user.id, "search_pick")
                if refusal is None and song.dropped_by is not None:
                    refusal = DROPPED_WHILE_WAITING[song.dropped_by]
                if refusal is None:
                    player.text_channel_id = interaction.channel_id
                    player.queue.append(track)
                    player.cancel_idle()
        if refusal is not None:
            await interaction.followup.send(
                embed=ui.error_embed(refusal), ephemeral=True)
            return
        self.stop()

        vc = voice.get_voice_client(guild)
        playing = music.music_active(vc, player)
        if not music.starts_immediately(len(player.queue), playing):
            if not playing:
                await interaction.edit_original_response(
                    embed=ui.queued_embed(track, len(player.queue) - 1), view=None)
                await advance_playback(guild)
                announce(guild, "queued", title=track.title, pos=len(player.queue))
                return
            await interaction.edit_original_response(
                embed=ui.queued_embed(track, len(player.queue)), view=None)
            announce(guild, "queued", title=track.title, pos=len(player.queue))
            return

        await interaction.edit_original_response(
            embed=ui.info_embed(f"Loading **{markup.escape_markdown(track.title)}**..."), view=None)
        await advance_playback(guild)   # posts the now-playing card
        if player.current is track:
            announce(guild, "play_now", title=track.title)


async def refresh_now_playing(guild: discord.Guild, stopped: bool = False,
                              paused: bool = False) -> None:
    """
    Keep one now-playing message per guild, edited in place as tracks change, so a long
    queue doesn't post a message per track. Posts a fresh one if the old is unreachable.
    """
    player = music_manager.player_for(guild.id)
    channel = bot.get_channel(player.text_channel_id) if player.text_channel_id else None
    if not isinstance(channel, discord.TextChannel):
        return

    if stopped or player.current is None:
        last = player.last_played
        if last is None:
            return
        embed = ui.now_playing_embed(last, stopped=True)
        view = None
    else:
        embed = ui.player_card(player, paused)
        view = PlayerControls(paused=paused)

    if player.now_playing_msg is not None:
        try:
            await player.now_playing_msg.edit(embed=embed, view=view)
            return
        except discord.HTTPException:
            player.now_playing_msg = None  # deleted or unreachable; fall through
        except DISCORD_ERRORS as e:
            logs.log_failure("Could not update the now-playing card", e, DISCORD_ERRORS, logging.WARNING)
            return

    try:
        player.now_playing_msg = await channel.send(
            embed=embed, view=view or discord.utils.MISSING)
    except DISCORD_ERRORS as e:
        logs.log_failure("Could not post the now-playing card", e, DISCORD_ERRORS, logging.WARNING)
#--------------------------------------

#----Music Playback Engine------
async def finish_playback(guild: discord.Guild, player: music.GuildPlayer) -> None:
    """Nothing left to play: show the finished card, forget the snapshot, start idling."""
    if player.current is not None:
        player.last_played = player.current
    player.current = None
    player.failed = music.FailedSongs()
    player.mark_stopped()      # nothing playing, so the position clock resets
    snapshot_player(guild.id)  # nothing left to restore; drops the saved snapshot
    await refresh_now_playing(guild, stopped=True)
    log.info("Queue empty - starting idle timer")
    player.cancel_idle()  # never stack timers; a stale one could disconnect later
    player.idle_task = asyncio.create_task(idle_disconnect(guild))


def autoplay_applies(vc: discord.VoiceClient, player: music.GuildPlayer,
                     last: Optional[music.Track], *, force_next: bool, going_back: bool,
                     played: float) -> bool:
    """Whether the queue running dry after `last` should be followed by a related song."""
    channel = voice.active_channel(vc)
    return music.should_autoplay(
        enabled=autoplay_on(player.guild_id) and not player.waiting_songs,
        last=last, force_next=force_next,
        going_back=going_back, humans=voice.humans_in(channel) if channel else 0,
        played=played)


async def autoplay_candidates(last: music.Track) -> List[music.Track]:
    """
    The songs YouTube's Mix relates to `last`. Takes seconds, so advance_playback calls it
    with the player lock RELEASED. Never raises: a failure is logged and means no candidates.
    """
    try:
        return await music.related_tracks(last)
    except Exception as e:      # whatever failed, she just finishes instead of autoplaying
        logs.log_failure(f"Autoplay: could not get songs related to '{last.title}'", e,
                    music.lookup_errors(), logging.WARNING)
        return []


def autoplay_choice(player: music.GuildPlayer, last: music.Track,
                    candidates: List[music.Track]) -> Tuple[List[music.Track], bool]:
    """
    After the lookup, under the player lock: (songs to try in order, whether they came from the
    user's queue). An empty list means finish. A /play that queued a song meanwhile goes first
    (flagged, so it isn't also announced as "Up next": the command speaks for itself).
    Up to AUTOPLAY_ATTEMPTS related songs come back, for a pick that won't start.
    """
    if player.queue:
        return [player.queue.popleft()], True
    picks = music.autoplay_picks(
        candidates, music.recent_video_ids([*player.history, last, player.last_played]))
    if not picks:
        log.info(f"Autoplay: nothing new related to '{last.title}'")
        return [], False
    log.info(f"Autoplay: '{picks[0].title}' after '{last.title}'")
    return picks, False


def unplayable_text(failed: music.FailedSongs) -> str:
    count = len(failed.titles)
    shown = [f"**{markup.escape_markdown(t)}**" for t in failed.titles[-music.FAILED_TITLES_SHOWN:]]
    if count == 1:
        return f"I couldn't play {shown[0]}, so I skipped it."
    names = ("..., " if count > len(shown) else "") + ", ".join(shown)
    if failed.waiting is not None:
        return (f"I couldn't play {count} songs in a row ({names}), so I stopped trying. YouTube may be "
                f"refusing me right now. {failed.waiting} song(s) are still queued, from {shown[-1]} on: "
                "use `/join` in a few minutes to go on.")
    return f"I couldn't play {count} songs in a row, so I skipped them: {names}."


async def tell_unplayable(channel_id: Optional[int], failed: music.FailedSongs) -> None:
    channel = bot.get_channel(channel_id) if channel_id else None
    if not isinstance(channel, discord.TextChannel):
        return
    async with failed.telling:
        embed = ui.error_embed(unplayable_text(failed))
        try:
            if failed.message is None or failed.message.channel.id != channel.id:
                failed.message = await channel.send(embed=embed)
            else:
                await failed.message.edit(embed=embed)
        except DISCORD_ERRORS as e:
            logs.log_failure("Could not say that a song can't be played", e, DISCORD_ERRORS, logging.WARNING)


async def play_attempts(guild: discord.Guild, vc: discord.VoiceClient,
                        player: music.GuildPlayer, attempts: List[music.Track], *,
                        previous: Optional[music.Track], force_next: bool, going_back: bool,
                        autoplayed: bool, user_queued: bool) -> None:
    """Start the first of `attempts` that plays. Called by advance_playback under the lock."""
    loop = asyncio.get_running_loop()
    after = music.make_after_callback(loop, lambda: advance_playback(guild, vc))
    start_at, attempts[0].resume_at = attempts[0].resume_at, 0.0
    for attempt, next_track in enumerate(attempts):
        started = False
        try:
            if not await music.play_track(vc, player, next_track, after, start_at=start_at):
                # /stop landed while the track was loading. Nothing was playing for its
                # vc.stop() to interrupt, so no after-callback will tidy up - do it here.
                await finish_playback(guild, player)
                return
            started = True
            player.last_played = next_track
            # Announce NOW, before any await: refresh_now_playing is a Discord edit that
            # can take a while, and /skip, /skipto and /stop don't take the player lock -
            # one landing in that wait would be followed by a stale "Up next, <skipped
            # song>". A failure to speak must not be mistaken for a bad track either.
            # A song a /play queued during the autoplay lookup is not announced: the
            # command says "Now playing" itself.
            if up_next_on(guild.id) and not user_queued and voicelines.should_announce_next(
                    previous, next_track, force_next=force_next, going_back=going_back,
                    resumed=start_at > 0):
                try:
                    announce(guild, "up_next", title=next_track.title)
                except Exception:
                    log.exception("Could not announce the next song")
            await refresh_now_playing(guild)
            snapshot_player(guild.id)   # record the new track and a fresh position
            return
        except Exception as e:      # any failure skips this track, never the whole queue
            logs.log_failure(f"Could not play '{next_track.title}'", e,
                        music.lookup_errors() + DISCORD_ERRORS)
            generation = player.generation
            online = started or vc.is_connected() and await voice.is_online()
            if player.generation != generation:
                await finish_playback(guild, player)
                return
            if not online:
                next_track.resume_at = start_at
                player.queue.appendleft(next_track)
                player.current = None
                music.spawn(advance_once_online(guild))
                return
            if start_at and isinstance(e, music.NothingLeftToPlay):
                player.current = next_track
                music.spawn(advance_playback(guild))
                return
            if autoplayed and not started:
                # Nothing the user asked for: try the next related song from the same
                # lookup, and finish when they are used up.
                if attempt + 1 < len(attempts):
                    continue
                await finish_playback(guild, player)
                return
            # Skip the bad track rather than stalling the whole queue
            player.current = None
            if not started:
                failed = player.failed
                give_up = failed.add(next_track.title, str(e))
                if give_up:
                    next_track.resume_at = start_at
                    player.queue.appendleft(next_track)
                    failed.waiting = len(player.queue)
                music.spawn(tell_unplayable(player.text_channel_id, failed))
                if give_up:
                    player.runs_given_up += 1
                    await finish_playback(guild, player)
                    return
            music.spawn(advance_playback(guild))
            return


async def advance_once_online(guild: discord.Guild) -> None:
    player = music_manager.player_for(guild.id)
    player.waiting_for_network = True
    try:
        await voice.had_to_wait_for_the_network()
    finally:
        player.waiting_for_network = False
    await advance_playback(guild)


async def advance_playback(guild: discord.Guild,
                           ended_on: Optional[discord.VoiceClient] = None) -> None:
    """
    Play the next track. Called when one finishes, and to kick off the first track.
    Runs under the player lock so a finishing track and a new /play can't race.

    Autoplay's Mix lookup is the one slow step that does NOT hold the lock: the first locked
    stretch decides it applies and marks the player (`autoplay_lookup`), the lock is released
    for the lookup, and a second locked stretch re-checks everything. Any other advance that
    gets the lock meanwhile (a /play, a /previous) supersedes the marker and wins; the lookup
    then finds its marker gone and does nothing. See ARCHITECTURE.md, "Autoplay".
    """
    if isinstance(ended_on, voice.AmyVoiceClient) and ended_on.given_up:
        return
    if not await voice.reconnect_settled(guild):
        return
    player = music_manager.player_for(guild.id)
    given_up = player.runs_given_up
    async with player.lock:
        vc = voice.get_voice_client(guild)
        if vc is None or not vc.is_connected():
            player.reset()
            return

        # Another call may have started a track while this one waited for the lock
        # (resolving a stream URL holds it for seconds). Starting a second one would
        # raise "Already playing audio" and silently drop the track.
        # A track already loaded - Amy's voice playing alone doesn't count: _start hands
        # over from it.
        if music.music_active(vc, player):
            return
        if not music_enabled:
            player.stop_all()
            return await finish_playback(guild, player)
        if player.runs_given_up != given_up:
            return

        # This advance takes over from an autoplay lookup still in flight, if any. What it
        # then plays was asked for by a command that speaks for itself, so no "Up next".
        took_over = player.supersede_autoplay_lookup()
        if player.was_cut_off():
            log.info("The song ended too early - playing the rest")
            player.play_rest_of_current()
            player.times_cut_off += 1

        # A user-requested skip overrides TRACK loop for this one advance; a /previous has
        # already arranged the queue. Both are one-shot.
        force_next, going_back = player.skip_requested, player.back_requested
        player.skip_requested = player.back_requested = False
        previous = player.current           # what just finished (None for a first track)
        played = player.position()          # before finish_playback resets the clock
        next_track = music.advance_with_history(
            player.current, player.queue, player.history, player.loop_mode,
            force_next=force_next, going_back=going_back,
        )
        if next_track is not None:
            await play_attempts(guild, vc, player, [next_track], previous=previous,
                                force_next=force_next, going_back=going_back,
                                autoplayed=False, user_queued=took_over)
            return
        # Autoplay follows only a song that ended on its own: /stop, /leave and the Stop
        # button clear `current`, so `previous` is None and it stays out of it.
        if previous is None or not autoplay_applies(
                vc, player, previous, force_next=force_next, going_back=going_back,
                played=played):
            await finish_playback(guild, player)
            return
        # `current` stays the ended track while the lock is free: /join's start_waiting_queue
        # and stop_all's history rule both rely on that.
        token = player.begin_autoplay_lookup()
        generation = player.generation

    # The lock is free here, so /play, /seek, /filter and /previous are not held up.
    try:
        candidates = await autoplay_candidates(previous)
        if not candidates and await voice.had_to_wait_for_the_network():
            candidates = await autoplay_candidates(previous)
        if not await voice.reconnect_settled(guild):
            return
        async with player.lock:
            if player.autoplay_lookup is not token:
                log.info("Autoplay: another advance took over during the lookup")
                return
            player.autoplay_lookup = None
            vc = voice.get_voice_client(guild)
            if vc is None or not vc.is_connected():
                # Kicked or disconnected meanwhile: close the live card and forget the
                # saved queue, then wipe the player (as the top of this function does).
                await finish_playback(guild, player)
                player.reset()
                db.clear_player_state(guild.id)
                return
            if player.generation != generation:
                log.info("Autoplay: playback was stopped while looking for a song")
                await finish_playback(guild, player)
                return
            if music.music_active(vc, player):
                return
            # /autoplay off during the lookup cancels the pick; a queued song still plays.
            attempts, user_queued = autoplay_choice(
                player, previous,
                candidates if autoplay_on(guild.id) and not player.waiting_songs else [])
            if not attempts:
                await finish_playback(guild, player)
                return
            await play_attempts(guild, vc, player, attempts, previous=previous,
                                force_next=force_next, going_back=going_back,
                                autoplayed=not user_queued, user_queued=user_queued)
    except asyncio.CancelledError:      # shutting down: don't leave the marker set
        if player.autoplay_lookup is token:
            player.autoplay_lookup = None
        raise


async def idle_disconnect(guild: discord.Guild) -> None:
    """Leave after IDLE_DISCONNECT_DELAY if nothing was queued. A queue kept after failures stays."""
    waiting = len(music_manager.player_for(guild.id).queue)
    try:
        await asyncio.sleep(music.IDLE_DISCONNECT_DELAY)
    except asyncio.CancelledError:
        return

    async with voice_manager.lock_for(guild.id):
        player = music_manager.player_for(guild.id)
        if player.current is not None or len(player.queue) > waiting:
            return
        vc = voice.get_voice_client(guild)
        if player.pending_requests or voice.is_reconnecting(vc):
            player.idle_task = asyncio.create_task(idle_disconnect(guild))
            return
        if vc is None or vc.is_playing():
            return
        player.idle_task = None
        left = await voice.leave_voice(
            guild, voice_manager, on_cleanup=cleanup_guild_music if not player.queue else snapshot_player)
    if left:
        log.info(f"Left {left} after being idle")
#--------------------------------------

#----Speaking in the Call------
# Amy's voice reaches the call through the guild's speech queue (music.GuildPlayer.speech).
# Whatever is playing picks it up: a track's Mixer ducks the music under it; with nothing
# playing a speech-only Mixer plays it; over paused music the track is held while she speaks.
# Rules: ARCHITECTURE.md, "Speech".
NO_VOICE = "My voice is off. Set TTS=on in .env (see the README)."
VOICE_MUTED = "My voice is turned off. An admin can turn it back on with `/voice on`."
VOICE_LOADING = "My voice is still loading - try again in a few seconds."
NOT_ENGLISH = "I can only speak English for now."
NOTHING_TO_SAY = "There's nothing in that I can say out loud."


def voice_problem() -> Optional[str]:
    """Why Amy can't speak right now, or None if she can."""
    if speaker is None:
        return NO_VOICE
    if not voice_enabled:
        return VOICE_MUTED
    if speaker.state == "failed":
        return f"My voice couldn't load: {speaker.problem}"
    if not speaker.ready:
        return VOICE_LOADING
    return None


def start_saying(guild: discord.Guild, text: str) -> Tuple[bool, str]:
    """
    Check Amy can say `text` here, then speak it in the background. Returns (started, reply).
    Quick on purpose - synthesis takes about a second per sentence, so it never runs inside
    an interaction's 3-second window.
    """
    problem = voice_problem()
    if problem:
        return False, problem
    vc = voice.get_voice_client(guild)
    if vc is None or not vc.is_connected():
        return False, NOT_CONNECTED
    spoken = speech.clean_for_speech(text)
    if not spoken:
        return False, NOTHING_TO_SAY
    if not speech.is_english(spoken):
        return False, NOT_ENGLISH
    _queue_utterance(guild, speech.split_sentences(spoken))
    return True, "Saying it now."


def _queue_utterance(guild: discord.Guild, sentences: List[str], repeating: bool = False,
                     lang: str = "en") -> None:
    """
    Start speaking `sentences` in the background, as one utterance. The speech generation is
    captured NOW, when it's asked for: a /stop or /shush that lands before the task even
    runs, or while it waits its turn, still cancels it. `lang` is the language of the whole
    utterance ("en", or "vi" for a Vietnamese reply): one voice from first sentence to last.
    """
    player = music_manager.player_for(guild.id)
    if player.speech is None:
        return
    if lang == "en":
        music.spawn(_speak_sentences(guild, sentences, player.speech.generation, repeating))
    else:
        music.spawn(_speak_sentences(guild, sentences, player.speech.generation, repeating, lang))


async def _speak_sentences(guild: discord.Guild, sentences: List[str],
                           generation: Optional[int] = None, repeating: bool = False,
                           lang: str = "en") -> None:
    """
    Synthesise one sentence at a time and queue it, so she starts after the first.

    One utterance at a time per server (`player.speech_turn`). Two replies at once used to
    take turns on the single speech thread and interleave their sentences - "Alpha one,
    Bravo one, Alpha two..." - so the second waits until the first is fully queued.

    A non-English utterance whose FIRST sentence no voice could read (ElevenLabs went into a
    cool-down since the check) becomes the short English line instead (D6); a later sentence
    that fails ends the utterance (like English), so a reply never switches voice or language
    midway: `utterance` pins the voice that read the first sentence.
    """
    assert speaker is not None
    player = music_manager.player_for(guild.id)
    if player.speech is None:
        return
    if generation is None:
        generation = player.speech.generation
    async with player.speech_turn:
        pending = list(sentences)
        first = True
        utterance = speech.Utterance(lang) if lang != "en" else None   # pins one voice for the whole reply
        while pending:
            sentence = pending.pop(0)
            if player.speech.generation != generation:
                return                              # /stop or /shush: drop what's left
            frames = await speaker.frames_for(sentence, repeating, lang, utterance)
            if not frames and first and lang != "en" and player.speech.generation == generation:
                lang, repeating, utterance = "en", False, None   # nothing could read it: the short English line
                pending = []
                frames = await speaker.frames_for(voicelines.confirmation("foreign"), False, "en")
            first = False
            vc = voice.get_voice_client(guild)
            if not frames or vc is None or not vc.is_connected():
                return                              # she left, or synthesis failed (logged)
            if player.speech.generation != generation:
                return                              # stopped while this one was synthesising
            dropped = player.speech.add(frames)
            if dropped:
                log.info(f"Speech backlog full: dropped {dropped} older sentence(s)")
            await ensure_speaking(guild)


async def ensure_speaking(guild: discord.Guild) -> None:
    """Make sure queued speech is heard: start a speech-only source, or hold paused music."""
    player = music_manager.player_for(guild.id)
    if player.speech is None or not player.speech:
        return
    vc = voice.get_voice_client(guild)
    if vc is None or not vc.is_connected():
        player.speech.clear()
        return
    if vc.is_playing():
        return                       # a Mixer is running and will pick the speech up
    if vc.is_paused():
        held = mixer.mixer_of(vc)
        if held is not None:
            # Speak over paused music: resume with the track held, so it doesn't move on.
            # The position clock stays paused - the music isn't being read.
            held.hold()
            vc.resume()
        return
    # Nothing playing: not even a track loading has started yet. Speak on our own; if a track
    # starts meanwhile, music._start hands over and the rest of the speech plays over it.
    loop = asyncio.get_running_loop()
    player.speech_only = True
    vc.play(mixer.Mixer(None, player.speech, player.duck),
            after=lambda error: loop.call_soon_threadsafe(
                lambda: music.spawn(_after_speech_only(guild.id))))


async def _after_speech_only(guild_id: int) -> None:
    """A speech-only source ended (it ran out, or a track took over). Never touches music."""
    guild = bot.get_guild(guild_id)
    if guild is None:
        return
    player = music_manager.player_for(guild_id)
    vc = voice.get_voice_client(guild)
    if vc is None or not vc.is_playing():
        player.speech_only = False
    await ensure_speaking(guild)     # more speech may have arrived as it ended


def _on_hold_done(guild_id: int) -> None:
    """From the audio thread: speech over paused music has run out - pause the music again."""
    # After Client.close() the loop is the MISSING sentinel, whose call_soon_threadsafe is an
    # AttributeError - which would escape into Mixer.read and fail the mixer. Nothing to
    # re-pause once she is shutting down.
    loop = bot.loop
    if bot.is_closed() or loop is discord.utils.MISSING:
        return
    try:
        loop.call_soon_threadsafe(lambda: music.spawn(_pause_after_speech(guild_id)))
    except RuntimeError as e:                    # the loop closed between the check and here
        log.warning(f"Could not re-pause after speaking: {e}")


async def _pause_after_speech(guild_id: int) -> None:
    guild = bot.get_guild(guild_id)
    vc = voice.get_voice_client(guild) if guild else None
    held = mixer.mixer_of(vc)
    if vc is None or held is None or not held.hold_music:
        return                       # someone resumed the music meanwhile
    player = music_manager.player_for(guild_id)
    if player.speech:
        return                       # more speech arrived; the Mixer will call again
    vc.pause()
    held.hold_music = False          # paused for real again, exactly as before she spoke


def shush(guild: discord.Guild) -> bool:
    """
    Stop Amy mid-sentence: drop what's queued, and any sentences still being synthesised.
    The music isn't touched - it fades back up. Returns whether she was saying anything.
    """
    player = music_manager.player_for(guild.id)
    if player.speech is None:
        return False
    talking = bool(player.speech) or player.speech_only
    player.speech.clear()            # bumps the generation, so in-flight sentences are dropped
    return talking


def can_speak(guild: discord.Guild) -> bool:
    """Whether Amy can speak here right now: voice loaded and in a call."""
    vc = voice.get_voice_client(guild)
    return voice_problem() is None and vc is not None and vc.is_connected()


def speak(guild: discord.Guild, text: str, repeating: bool = False, lang: str = "en") -> None:
    """
    Say `text` in the background, or do nothing if she can't. For Amy's own lines -
    confirmations, replies - where a reason to stay quiet isn't worth reporting.
    `repeating` is for her fixed lines (announce); chat replies leave it off, so the
    ElevenLabs replay cache never stores one-off text. `lang="vi"` is only for a reply
    `speak_reply` already judged Vietnamese; English is checked here as always.
    """
    if not can_speak(guild):
        return
    spoken = speech.clean_for_speech(text)
    if not spoken:
        return
    if lang == "en":
        if speech.is_english(spoken):
            _queue_utterance(guild, speech.split_sentences(spoken), repeating)
    else:
        _queue_utterance(guild, speech.split_sentences(spoken), repeating, lang)


def announce(guild: Optional[discord.Guild], event: str, title: Optional[str] = None,
             **values: object) -> None:
    """Speak a confirmation of a music action (voicelines.LINES), if Amy can speak."""
    if guild is None or not can_speak(guild):
        return
    if title is not None:
        values["t"] = voicelines.speakable_title(title)
    speak(guild, voicelines.confirmation(event, values), repeating=True)


async def speak_reply(guild: discord.Guild, reply: str) -> None:
    """
    Speak a chat reply (D5): short ones as written; long ones as a model paraphrase - or,
    if that's slow, fails or isn't usable, the opening sentences and "the rest is in the
    chat". Vietnamese is spoken in Vietnamese when the engine can read it (ElevenLabs with a
    Vietnamese-capable voice that isn't cooling down) - as written or its opening sentences,
    never the English paraphrase. Any other non-English reply, or Vietnamese the engine can't
    read, gets a short English line instead (D6).
    """
    if not can_speak(guild):
        return
    vi_ok = speaker is not None and speaker.engine.speaks("vi")
    kind, text = voicelines.plan_reply(reply, vi_ok=vi_ok)       # cleaned, then calmed
    if kind == "nothing":
        return
    if kind == "vi":
        speak(guild, text, lang="vi")
        return
    if kind == "paraphrase":
        raw = await model_manager.paraphrase(voicelines.PARAPHRASE_SYSTEM,
                                             voicelines.paraphrase_request(text),
                                             timeout=voicelines.PARAPHRASE_TIMEOUT)
        text = voicelines.judge_paraphrase(raw) or voicelines.fallback_summary(text)
    speak(guild, text)


# How long /leave waits for the goodbye before leaving anyway: synthesis (~1s) plus a short line.
GOODBYE_WAIT = 4.5


async def say_goodbye(guild: discord.Guild) -> None:
    """Say goodbye and wait (up to GOODBYE_WAIT) until it has played, so leaving doesn't cut it."""
    if not can_speak(guild):
        return
    player = music_manager.player_for(guild.id)

    async def speak_and_drain() -> None:
        await _speak_sentences(guild, [voicelines.confirmation("leave")], repeating=True)
        while player.speech:
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.1)     # the last frame or two still in flight to Discord

    try:
        await asyncio.wait_for(speak_and_drain(), timeout=GOODBYE_WAIT)
    except asyncio.TimeoutError:
        log.info("Goodbye took too long; leaving anyway")
#--------------------------------------

#----Music Command Handlers------
# One typed function per command. The slash layer converts and bounds every argument through
# Discord's own typing (ranges, choices), so these receive ints and enums, never raw text.
# They used to share a ~380-line dispatcher keyed on the command name, which turned typed
# slash arguments back into strings and parsed them again - a holdover from prefix commands,
# whose "must be a number" checks could no longer fire.

NOT_CONNECTED = "I'm not in a voice channel."
NOT_WITH_AMY = "You need to be in my voice channel to do that."
PLAY_OUTSIDER = "You need to be in my voice channel to queue tracks."
LEFT_BEFORE_QUEUEING = ("I was leaving the voice channel, so I didn't queue that. "
                        "Ask again and I'll come back.")
STOPPED_BEFORE_QUEUEING = "Playback was stopped, so I didn't queue that."
CLEARED_BEFORE_QUEUEING = "The queue was cleared, so I didn't queue that."
DROPPED_WHILE_WAITING = {"stopped": STOPPED_BEFORE_QUEUEING, "cleared": CLEARED_BEFORE_QUEUEING}
PICK_PENDING = "I'm still queueing your last pick from this list."
QUEUE_FULL = f"The queue is full ({music.MAX_QUEUE_SIZE} tracks). Try again once it drains."
SHUSH_OUTSIDER = "You need to be in my voice channel to do that."
ADMIN_ONLY_MSG = "You don't have permission to use this command. (Admin only)"
MUSIC_OFF = "Music is turned off right now. My owner can turn it back on in my dashboard."
MusicResult = Union[str, Reply]
MusicArgs = ParamSpec("MusicArgs")


def _error(text: str) -> Reply:
    return Reply(embed=ui.error_embed(text), error=True)


def _refusal(text: str) -> Reply:
    """A permission refusal: an error shown only to whoever asked."""
    return Reply(embed=ui.error_embed(text), error=True, private=True)


def _info(text: str) -> Reply:
    return Reply(embed=ui.info_embed(text))


def needs_music_on(
        handler: Callable[MusicArgs, Awaitable[MusicResult]]) -> Callable[MusicArgs, Awaitable[MusicResult]]:
    @functools.wraps(handler)
    async def run(*args: MusicArgs.args, **kwargs: MusicArgs.kwargs) -> MusicResult:
        return await handler(*args, **kwargs) if music_enabled else _refusal(MUSIC_OFF)
    return run


@dataclass
class MusicContext:
    """What every music command needs, resolved once per invocation."""
    interaction: discord.Interaction
    guild: discord.Guild
    player: music.GuildPlayer
    vc: Optional[discord.VoiceClient]
    member: Optional[discord.Member]

    @classmethod
    def build(cls, interaction: discord.Interaction, guild: discord.Guild) -> "MusicContext":
        return cls(interaction, guild, music_manager.player_for(guild.id),
                   voice.get_voice_client(guild), guild.get_member(interaction.user.id))

    @property
    def user_id(self) -> int:
        return self.interaction.user.id

    def is_admin(self) -> bool:
        return is_admin_member(self.guild, self.user_id)

    def refusal(self, action: str, outsider_text: str = NOT_WITH_AMY) -> Optional[Reply]:
        """
        None when this user may do `action` (a name in access.ACTIONS); otherwise the private
        refusal to return. The one gate every music control goes through - the player buttons
        reach it by calling the command handlers.
        """
        text = access_refusal(self.guild, self.user_id, action, outsider_text)
        return None if text is None else _refusal(text)

    def connected(self) -> Optional[discord.VoiceClient]:
        """The voice client if Amy is connected, else None - narrows for the type checker."""
        return self.vc if self.vc is not None and self.vc.is_connected() else None


# --- read-only, no connection needed ---

@needs_music_on
async def music_queue(ctx: MusicContext, page: int = 1) -> MusicResult:
    refused = ctx.refusal("queue_view")     # open to everyone; asked so the table stays the truth
    if refused is not None:
        return refused
    p = ctx.player
    return Reply(embed=ui.queue_embed(p.current, p.queue, p.loop_mode, page=page))


@needs_music_on
async def music_nowplaying(ctx: MusicContext) -> MusicResult:
    refused = ctx.refusal("nowplaying")
    if refused is not None:
        return refused
    p = ctx.player
    if p.current is None:
        return _info("Nothing is playing right now.")
    paused = music.music_paused(ctx.vc)
    return Reply(
        embed=ui.player_card(p, paused),
        view=PlayerControls(paused=paused),
    )


def _shown(query: str) -> str:
    # Echoed back into a Discord message, so keep it well under the 2000-char limit
    return query if len(query) <= 100 else query[:100] + "..."


@needs_music_on
async def music_lyrics(ctx: MusicContext, song: str = "") -> MusicResult:
    """
    Lyrics for the current track, or for `song` ("artist - title"). Network, so the slash
    command defers first. Public like /queue; never spoken. Sends the pages itself (one
    embed per message: Discord caps a message's embeds at 6000 characters in total).
    """
    refused = ctx.refusal("lyrics")
    if refused is not None:
        return refused
    song = song.strip()
    duration: Optional[float] = None
    asked = song
    if song:
        terms = lyrics.search_terms(song)
    else:
        current = ctx.player.current
        if current is None:
            return _info("Nothing is playing right now. "
                         "Try `/lyrics <artist - title>` to look a song up.")
        # A local file's title is its file name: drop the extension and track number
        terms = lyrics.search_terms(lyrics.local_title(current.title) if current.is_local
                                    else current.title)
        duration = current.duration
        asked = current.title
    try:
        found = await lyrics.find_lyrics(terms, duration, typed=bool(song))
    except lyrics.LyricsError as e:
        log.warning("Lyrics lookup failed for %r: %s", terms.shown, e)
        return _error("I couldn't reach the lyrics service just now. Try again in a moment.")
    if found is None:
        return _error("Couldn't find lyrics for **%s** (I searched for `%s`). "
                      "Try `/lyrics <artist - title>`."
                      % (markup.escape_markdown(_shown(asked)),
                         _shown(terms.shown.replace("`", "'"))))
    if found.text is None:
        return Reply(embed=ui.info_embed("**%s** is an instrumental, so there are no lyrics."
                                         % markup.escape_markdown(_shown(found.heading)),
                                         heading="Lyrics"))
    # Escape BEFORE splitting: escaping adds characters, and every page must still fit
    pages, truncated = lyrics.lyric_pages(markup.escape_markdown(found.text))
    for embed in ui.lyrics_embeds(found.heading, pages, truncated, lyrics.CONTINUES_NOTE):
        await ctx.interaction.followup.send(embed=embed)
    return ""


@needs_music_on
async def music_search(ctx: MusicContext, query: str) -> MusicResult:
    query = query.strip()
    if not query:
        return _error("What should I search for? Usage: `/search <song name>`")
    if music.find_ffmpeg() is None:
        return _error("FFmpeg isn't available on my host, so I can't play audio.")

    shown = _shown(query)
    status_msg = await ctx.interaction.followup.send(
        SEARCH + " Searching for **" + shown + "**...", wait=True)
    try:
        results = await music.search_tracks(
            query, requested_by=str(ctx.interaction.user), requester_id=ctx.user_id)
    except Exception as e:      # command boundary: the user always gets an answer
        logs.log_failure("Search failed", e, music.lookup_errors())
        await status_msg.edit(content=None,
                              embed=ui.error_embed("That search went wrong. Try again."))
        return ""

    if not results:
        await status_msg.edit(content=None, embed=ui.error_embed(
            "Nothing found for `" + shown + "`."))
        return ""

    view = SearchResults(results, ctx.user_id, ctx.guild, query=query)
    await status_msg.edit(content=None,
                          embed=ui.search_results_embed(query, results), view=view)
    view.message = status_msg   # so on_timeout can grey out the menu
    return ""


def player_to_queue_on(guild: discord.Guild, asked: music.GuildPlayer, user_id: int,
                       action: str) -> Tuple[music.GuildPlayer, Optional[str]]:
    player = music_manager.player_for(guild.id)
    if not music_enabled:
        return player, MUSIC_OFF
    if player.leaving or voice.active_channel(voice.get_voice_client(guild)) is None:
        return player, LEFT_BEFORE_QUEUEING
    if len(player.queue) >= music.MAX_QUEUE_SIZE:
        return player, QUEUE_FULL
    if player is asked:
        return player, None
    return player, access_refusal(guild, user_id, action, PLAY_OUTSIDER)


# --- /play: joins if needed, then queues ---

@needs_music_on
async def music_play(ctx: MusicContext, query: str) -> MusicResult:
    # Passed through untouched. The old dispatcher split the query on whitespace and joined
    # it back with single spaces, so a local file named "My  Song.mp3" could never be found.
    if not query.strip():
        return _error("What should I play? Usage: `/play <song name, URL, or file path>`")
    query = query.strip()
    guild, player, member = ctx.guild, ctx.player, ctx.member

    if music.find_ffmpeg() is None:
        return _error(
            "FFmpeg isn't available on my host, so I can't play audio.\n"
            "Install it, or set `FFMPEG_PATH` in `.env` to the full path of `ffmpeg.exe`.")

    # Checked before joining, so Amy doesn't connect only to refuse the track
    if len(player.queue) >= music.MAX_QUEUE_SIZE:
        return _error(QUEUE_FULL)

    with player.play_turn() as wait_for_earlier:
        # Join the requester's channel if not already connected
        vc = ctx.vc
        joined_user = False
        if voice.active_channel(vc) is None:
            state = member.voice if member else None
            if state is None or state.channel is None:
                return _error("You're not in a voice channel. Join one first, then use `/play`.")
            perms = state.channel.permissions_for(guild.me)
            if not perms.connect or not perms.speak:
                return _error(f"I need Connect and Speak permissions in **{state.channel.name}**.")
            try:
                async with voice_manager.lock_for(guild.id):
                    joined_user = await voice.connect_unless_connected(guild, state.channel)
                vc = ctx.vc = voice.get_voice_client(guild)
                player = ctx.player = music_manager.player_for(guild.id)
            except RuntimeError as e:
                log.error(f"Voice connect failed: {e}")
                return _error(f"Voice support isn't fully installed on my host: {e}\n"
                              "Fix: `pip install \"discord.py[voice]\"`")
            except Exception as e:  # command boundary: the user always gets an answer
                logs.log_failure("Voice connect failed", e, DISCORD_ERRORS)
                return _error("I couldn't join your voice channel. Please try again.")
        if not joined_user:
            refused = ctx.refusal("play", PLAY_OUTSIDER)
            if refused is not None:
                return refused

        # advance_playback has no message context, so remember where to post the card
        player.text_channel_id = ctx.interaction.channel_id
        with player.request_pending():
            return await look_up_and_queue(ctx, query, wait_for_earlier)


async def queue_after_lookup(
        ctx: MusicContext, tracks: List[music.Track],
        wait_for_earlier: Callable[[], Awaitable[None]],
) -> Tuple[List[music.Track], Optional[str]]:
    with ctx.player.waiting_song(len(tracks)) as song:
        await wait_for_earlier()
        async with voice_manager.lock_for(ctx.guild.id):
            player, refusal = player_to_queue_on(ctx.guild, ctx.player, ctx.user_id, "play")
            if refusal is None and song.dropped_by is not None:
                refusal = DROPPED_WHILE_WAITING[song.dropped_by]
            if refusal is not None:
                return [], refusal
            ctx.player, ctx.vc = player, voice.get_voice_client(ctx.guild)
            player.text_channel_id = ctx.interaction.channel_id
            added = tracks[:music.MAX_QUEUE_SIZE - len(player.queue)]
            player.queue.extend(added)
            player.cancel_idle()
            return added, None


async def look_up_and_queue(ctx: MusicContext, query: str,
                            wait_for_earlier: Callable[[], Awaitable[None]]) -> MusicResult:
    guild = ctx.guild
    shown = _shown(query)
    author = str(ctx.interaction.user)

    # Resolving hits the network and can take a few seconds, so acknowledge
    # immediately and edit this message once we know the result.
    status_msg = await ctx.interaction.followup.send(
        SEARCH + " Searching for **" + shown + "**...", wait=True)

    # --- playlist URL: queue many tracks at once ---
    if music.is_playlist_url(query):
        await status_msg.edit(content=SEARCH + " Loading playlist...")
        try:
            title, tracks, skipped = await music.resolve_playlist(
                query, author, requester_id=ctx.user_id)
        except Exception as e:  # command boundary: the user always gets an answer
            logs.log_failure("Could not load playlist", e, music.lookup_errors())
            await status_msg.edit(content=DENY + " I couldn't load that playlist.")
            return ""

        if not tracks:
            await status_msg.edit(content=DENY + " That playlist had no playable tracks.")
            return ""

        added, refusal = await queue_after_lookup(ctx, tracks, wait_for_earlier)
        if refusal is not None:
            await status_msg.edit(content=DENY + " " + refusal)
            return ""
        skipped += len(tracks) - len(added)
        tracks = added

        await status_msg.edit(content=None,
                              embed=ui.playlist_embed(title, len(tracks), skipped))
        if not music.music_active(ctx.vc, ctx.player):
            await advance_playback(guild)   # posts its own now-playing card
        announce(guild, "playlist", n=voicelines.count_of(len(tracks), "song"),
                 name=voicelines.speakable_title(title))
        return ""

    # --- single track ---
    try:
        track = await music.resolve_metadata(
            query, requested_by=author, requester_id=ctx.user_id)
    except Exception as e:      # command boundary: the user always gets an answer
        logs.log_failure("Could not resolve query", e, music.lookup_errors())
        if str(e).startswith(("[youtube", "[soundcloud")):
            problem = (" I couldn't get that song: it may be private or removed, or the site is "
                       "refusing me right now. Try again in a few minutes.")
        elif music.is_link(query):
            problem = " I couldn't open that link. Only public YouTube and SoundCloud links work."
        else:
            problem = " I couldn't find anything for `" + shown + "`."
        await status_msg.edit(content=DENY + problem)
        return ""

    _, refusal = await queue_after_lookup(ctx, [track], wait_for_earlier)
    if refusal is not None:
        await status_msg.edit(content=DENY + " " + refusal)
        return ""

    player = ctx.player
    playing = music.music_active(ctx.vc, player)
    if not music.starts_immediately(len(player.queue), playing):
        if not playing:
            # Idle with a backlog in front of this track (e.g. a restored queue): start
            # the backlog, and say truthfully where the requested track landed.
            await advance_playback(guild)
        await status_msg.edit(content=None, embed=ui.queued_embed(track, len(player.queue)))
        announce(guild, "queued", title=track.title, pos=len(player.queue))
        return ""

    await status_msg.edit(content=HOURGLASS + " Loading **" + markup.escape_markdown(track.title) + "**...")
    await advance_playback(guild)   # posts the now-playing card with controls
    if player.current is track:
        announce(guild, "play_now", title=track.title)
    try:
        await status_msg.delete()   # the card replaces this status line
    except discord.HTTPException:
        pass
    return ""


# --- everything below needs an active connection ---

@needs_music_on
async def music_pause(ctx: MusicContext, refresh: bool = True) -> MusicResult:
    # refresh=False: the Pause button edits the card itself, in its own response
    vc = ctx.connected()
    if vc is None:
        return _error(NOT_CONNECTED)
    refused = ctx.refusal("pause")
    if refused is not None:
        return refused
    if not music.pause_music(vc, ctx.player):
        return _error("Nothing is playing.")
    announce(ctx.guild, "pause")
    if refresh:
        await refresh_now_playing(ctx.guild, paused=True)
    return _info("Paused.")


@needs_music_on
async def music_resume(ctx: MusicContext, refresh: bool = True) -> MusicResult:
    vc = ctx.connected()
    if vc is None:
        return _error(NOT_CONNECTED)
    refused = ctx.refusal("resume")
    if refused is not None:
        return refused
    if not music.resume_music(vc, ctx.player):
        return _error("Nothing is paused.")
    announce(ctx.guild, "resume")
    if refresh:
        await refresh_now_playing(ctx.guild, paused=False)
    return _info("Resumed.")


def skip_verdict(ctx: MusicContext) -> access.SkipDecision:
    """
    The one skip decision (access.skip_decision), shared by /skip and the Skip button:
    ALLOWED skips at once, VOTE is a vote on someone else's song, NOT_IN_CALL is an outsider
    (`music_skip` words that refusal). Reads the DJ role and Amy's channel once.
    """
    guild = ctx.guild
    role_id = dj_role_id(guild)
    channel = voice.active_channel(voice.get_voice_client(guild))
    level = level_in(guild, ctx.user_id, role_id, channel)
    current = ctx.player.current
    mine = current is not None and music.is_requester(
        current, ctx.user_id, str(ctx.interaction.user))
    return access.skip_decision(level, mine, _alone_in(guild, ctx.user_id, channel),
                                role_id is not None)


def skip_now(guild: discord.Guild, vc: discord.VoiceClient, player: music.GuildPlayer) -> str:
    """Skip the current track the usual way (the after-callback advances). Returns its title."""
    skipped = player.current.title if player.current else "the current track"
    player.skip_requested = True
    vc.stop()  # triggers the after-callback, which advances the queue
    announce(guild, "skip", title=skipped)
    return skipped


def vote_to_skip(ctx: MusicContext, vc: discord.VoiceClient) -> Reply:
    """
    Count this person's vote to skip the current song; skip when it reaches the server's share
    of the people in Amy's channel. The vote and the pass are public, "already voted" private.
    """
    player = ctx.player
    channel = voice.active_channel(vc)
    present = voice.human_ids_in(channel) if channel is not None else set()
    share = vote_share(ctx.guild.id)
    title = markup.escape_markdown(player.current.title if player.current else "this song")
    already = ctx.user_id in player.skip_votes
    player.skip_votes.add(ctx.user_id)
    count, needed, passed = access.tally_votes(player.skip_votes, present, share)
    if already and not passed:
        return Reply(embed=ui.info_embed(
            f"You've already voted to skip this song ({count}/{needed})."), private=True)
    # (An earlier voter pressing again re-counts: the share may have dropped, or someone left
    # without the re-check getting to skip, and the vote must not stay stuck at "already voted".)
    if passed:
        skip_now(ctx.guild, vc, player)
        return Reply(embed=ui.info_embed(f"Vote passed ({count}/{needed}): skipped **{title}**."),
                     public=True)
    return Reply(embed=ui.info_embed(f"Skip vote {count}/{needed} for **{title}**"), public=True)


async def recheck_skip_vote(guild: discord.Guild) -> bool:
    """
    Someone left Amy's channel: with fewer people the open vote may now pass. Skips and says so
    in the now-playing card's text channel (or just logs when there is none). Never skips with
    nobody left (`tally_votes` needs at least one vote). Returns whether it skipped. Runs
    straight from the voice-state event with no await before it reads the player, so the votes
    it sees are those of the play that was going on when the person left.
    """
    player = music_manager.player_for(guild.id)
    vc = voice.get_voice_client(guild)
    channel = voice.active_channel(vc)
    if (vc is None or channel is None or not player.skip_votes
            or not music.music_active(vc, player)):
        return False
    count, needed, passed = access.tally_votes(player.skip_votes, voice.human_ids_in(channel),
                                               vote_share(guild.id))
    if not passed:
        return False
    title = markup.escape_markdown(skip_now(guild, vc, player))
    text_channel = bot.get_channel(player.text_channel_id) if player.text_channel_id else None
    line = f"Vote passed ({count}/{needed}) after someone left: skipped **{title}**."
    if not isinstance(text_channel, discord.TextChannel):
        log.info(f"Skip vote passed after a leave in guild {guild.id}; the now-playing card is not in a text channel to tell")
        return True
    try:
        await text_channel.send(embed=ui.info_embed(line))
    except discord.HTTPException:
        log.warning(f"Could not post the skip-vote result in guild {guild.id}", exc_info=True)
    return True


def nothing_playing(player: music.GuildPlayer) -> Reply:
    if player.queue and player.waiting_for_network:
        return _error("I'm waiting for the network. The next song starts by itself once it is back.")
    if player.queue and not player.lock.locked():
        return _error(f"Nothing is playing, but {len(player.queue)} song(s) are waiting: "
                      "use `/join` to start them.")
    return _error("Nothing is playing.")


@needs_music_on
async def music_skip(ctx: MusicContext) -> MusicResult:
    vc = ctx.connected()
    if vc is None:
        return _error(NOT_CONNECTED)
    verdict = skip_verdict(ctx)
    if verdict is access.SkipDecision.NOT_IN_CALL:
        return _refusal("You need to be in my voice channel to skip.")
    # No lock check: a skip during a /seek, /replay or /filter rebuild is honoured by restart_at
    # (it sees skip_requested and abandons its new source); while the next track is still loading
    # nothing is active, so this answers "Nothing is playing."
    if not music.music_active(vc, ctx.player):
        return nothing_playing(ctx.player)
    if verdict is access.SkipDecision.VOTE:
        return vote_to_skip(ctx, vc)
    skipped = skip_now(ctx.guild, vc, ctx.player)
    return _info(f"Skipped **{markup.escape_markdown(skipped)}**.")


SKIPPED_MEANWHILE = "The song was skipped meanwhile, so I didn't change it."
NO_HISTORY = "There's no previous track to go back to."
BUSY_LOADING = "I'm still loading the next track - try again in a moment."


def go_back(guild: discord.Guild) -> Tuple[bool, str]:
    """
    Play the previous track; the one it interrupts plays straight after. Returns (went back,
    message to show). The one implementation behind /previous and the Previous button, so
    their checks and wording can't drift apart. Synchronous on purpose: nothing here awaits,
    so nothing can change between the checks and the queue edit.

    Refused while the player lock is held - an advance loading the next track, or a /seek
    rebuilding the stream. In that window nothing is audible and `current` still names the
    track just left, so going back used to queue the previous song behind the one already
    loading (or behind an endless TRACK-loop repeat) while replying that it had gone back.
    NOT refused during autoplay's Mix lookup (the lock is free then): nothing is playing, so
    it goes back to the song that just ended, and that advance supersedes the lookup.

    Never waits on the stream: while something plays, vc.stop() hands over to the
    after-callback; when nothing does, the advance runs in the background, since resolving
    takes seconds and a slash reply must answer within three.
    """
    vc = voice.get_voice_client(guild)
    if vc is None or not vc.is_connected():
        return False, NOT_CONNECTED
    player = music_manager.player_for(guild.id)
    if player.lock.locked():
        return False, BUSY_LOADING
    playing = music.music_active(vc, player)
    prev = music.step_back(player.current if playing else None, player.queue, player.history)
    if prev is None:
        return False, NO_HISTORY
    player.cancel_idle()
    if playing:
        player.back_requested = True
        vc.stop()   # the after-callback plays `prev`
    else:
        music.spawn(advance_playback(guild))
    announce(guild, "previous", title=prev.title)
    return True, f"Going back to **{markup.escape_markdown(prev.title)}**."


@needs_music_on
async def music_previous(ctx: MusicContext) -> MusicResult:
    if ctx.connected() is None:
        return _error(NOT_CONNECTED)
    refused = ctx.refusal("previous", "You need to be in my voice channel to go back.")
    if refused is not None:
        return refused
    went_back, message = go_back(ctx.guild)
    return _info(message) if went_back else _error(message)


async def music_shush(ctx: MusicContext) -> MusicResult:
    if ctx.connected() is None:
        return _error(NOT_CONNECTED)
    refused = ctx.refusal("shush", SHUSH_OUTSIDER)
    if refused is not None:
        return refused
    if not shush(ctx.guild):
        return _info("I'm not saying anything right now.")
    return _info("Okay, I'll be quiet.")


@needs_music_on
async def music_seek(ctx: MusicContext, position: str) -> MusicResult:
    return await _restart_current(ctx, position)


@needs_music_on
async def music_replay(ctx: MusicContext) -> MusicResult:
    return await _restart_current(ctx, None)


async def _restart_playing(
    guild: discord.Guild,
    vc: discord.VoiceClient,
    player: music.GuildPlayer,
    decide: Callable[[], Union[Tuple[music.Track, float], MusicResult]],
    *,
    failed: str,
    stopped: str,
    label: str,
    skipped: str = SKIPPED_MEANWHILE,
    filter_change: Optional[str] = None,
    keep_place: bool = False,
) -> Optional[MusicResult]:
    """
    The one way to rebuild the playing source in place (/seek, /replay, /filter).

    Takes the player lock and calls `decide()` UNDER it: it returns (track, position) to restart,
    or a reply to give up with (nothing playing, already set...). Then restarts, with
    `filter_change` (a preset name) stored on the player first and put back if the restart
    fails or is overtaken. Returns the reply to send on any failure, or None once the new source
    is playing and the card refreshed - the caller then announces and words its own success.
    `failed` completes "I couldn't ...", `stopped` is the reply if /stop beat the restart.
    """
    loop = asyncio.get_running_loop()
    after = music.make_after_callback(loop, lambda: advance_playback(guild, vc))
    # The lock is what makes this safe: stopping the old source fires the after-callback,
    # which calls advance_playback and would otherwise pull the next track off the queue.
    # Holding the lock keeps that advance waiting until the new source is playing, at which
    # point its is_playing() guard returns.
    async with player.lock:
        decided = decide()
        if not isinstance(decided, tuple):
            return decided
        track, target = decided
        previous = player.filter_name
        if filter_change is not None:
            player.filter_name = filter_change
        def skipped_meanwhile() -> MusicResult:
            # A skip landed during the rebuild. A /filter keeps its preset for the next song (as
            # when nothing is playing); /seek and /replay have nothing to keep.
            if filter_change is None:
                return _info(skipped)
            player.filter_name = filter_change
            shown = f"**{filter_change}**" if music.filter_chain(filter_change) else "no filter"
            return _info(f"The song was skipped meanwhile; the next one will play with {shown}.")

        try:
            moved = await music.restart_at(vc, player, track, after, target, catch_up=keep_place)
        except Exception as e:  # broad on purpose: the filter name must be rolled back on any failure
            player.filter_name = previous
            logs.log_failure(f"{label} failed on '{track.title}'", e, music.lookup_errors() + DISCORD_ERRORS)
            if player.skip_requested:   # the skip ended the song; the failure is beside the point
                return skipped_meanwhile()
            # The new source is built before the old one is touched, but restart_at can still
            # fail after vc.stop() (while starting it): then nothing is playing and the
            # after-callback moves on once the lock is released - so say which it is.
            if music.music_active(vc, player):
                return _error(f"I couldn't {failed}, so **{markup.escape_markdown(track.title)}** is still playing "
                              "as it was.")
            if player.was_cut_off():
                return _error(f"I couldn't {failed}. **{markup.escape_markdown(track.title)}** goes on from "
                              "where it broke off.")
            return _error(f"I couldn't {failed}, and **{markup.escape_markdown(track.title)}** stopped playing.")
        if not moved:
            if player.skip_requested:   # restart_at gave way to a skip (a /stop clears the flag)
                return skipped_meanwhile()
            player.filter_name = previous
            return _info(stopped)

    await refresh_now_playing(guild, paused=music.music_paused(vc))
    await ensure_speaking(guild)    # a restart on paused music re-pauses; speech waiting resumes
    return None


async def _restart_current(ctx: MusicContext, position: Optional[str]) -> MusicResult:
    """/seek to `position`, or /replay from the start when it is None."""
    vc = ctx.connected()
    if vc is None:
        return _error(NOT_CONNECTED)
    refused = ctx.refusal("replay" if position is None else "seek")
    if refused is not None:
        return refused
    if not music.music_active(vc, ctx.player):
        return _error("Nothing is playing.")
    player, guild = ctx.player, ctx.guild
    track = player.current
    if track is None:
        return _error("Nothing is playing.")
    if track.is_local is False and not track.query.startswith("http"):
        return _error("I can't seek in this track.")

    if position is None:
        target = 0.0
    else:
        seconds = music.parse_timestamp(position)
        if seconds is None:
            return _error("I couldn't read that position. Use `1:30`, `1:02:03` or a number "
                          "of seconds.")
        if track.duration and seconds >= track.duration:
            return _error(f"That's past the end of the track "
                          f"({music.format_duration(track.duration)}). Use `/skip` to move on.")
        target = music.clamp_seek(float(seconds), track.duration)

    failed = await _restart_playing(
        guild, vc, player, lambda: (track, target), failed="jump there",
        stopped="Playback was stopped, so I didn't jump.", label="Seek")
    if failed is not None:
        return failed
    if position is None:
        announce(guild, "replay", title=track.title)
    else:
        announce(guild, "seek", at=voicelines.speakable_time(target))
    if position is None:
        return _info(f"Replaying **{markup.escape_markdown(track.title)}** from the start.")
    return _info(f"Jumped to **{music.format_duration(int(target))}** in **{markup.escape_markdown(track.title)}**.")


def stop_playback(player: music.GuildPlayer, vc: Optional[discord.VoiceClient]) -> None:
    player.stop_all()       # also cancels a track that is still being prepared
    # Stop only. vc.stop() fires the after-callback, which finds an empty queue,
    # shows the finished card and starts the idle timer - so Amy still leaves on her
    # own after 5 minutes. /leave is the command for disconnecting straight away.
    if vc is not None:
        vc.stop()
    snapshot_player(player.guild_id)   # a deliberate clear shouldn't come back on restart


@needs_music_on
async def music_stop(ctx: MusicContext) -> MusicResult:
    vc = ctx.connected()
    if vc is None:
        return _error(NOT_CONNECTED)
    refused = ctx.refusal("stop", "You need to be in my voice channel (or be an admin) to stop playback.")
    if refused is not None:
        return refused
    stop_playback(ctx.player, vc)
    announce(ctx.guild, "stop")       # after stop_all, which clears any queued speech
    return _info("Stopped and cleared the queue. I'll stay here — use `/leave` to send me away.")


@needs_music_on
async def music_volume(ctx: MusicContext, level: Optional[int] = None) -> MusicResult:
    if not ctx.is_admin():
        return _error(ADMIN_ONLY_MSG)
    player = ctx.player
    if level is None:
        return _info(f"Current volume: **{round(player.volume * 100)}%**\nUsage: `/volume 0-100`")
    guild = ctx.guild
    player.volume = level / 100
    db.set_guild_setting(guild.id, config.VOLUME_KEY, str(level))
    announce(guild, "volume", level=level)
    done = _info(f"Volume set to **{level}%**.")
    await voice.reconnect_settled(guild)
    vc = voice.get_voice_client(guild)
    if vc is None or not vc.is_connected():
        return done

    def decide() -> Union[Tuple[music.Track, float], MusicResult]:
        source = mixer.music_source(vc)
        if isinstance(source, discord.PCMVolumeTransformer):
            source.volume = player.volume
            return done
        track = player.current
        if (track is None or player.volume >= music.OPUS_PASSTHROUGH_THRESHOLD
                or not music.music_active(vc, player)):
            return done
        if not track.is_local and not music.is_link(track.query):
            return _info(f"Volume set to **{level}%**, from the next song.")
        return track, music.clamp_seek(player.position(), track.duration)

    stored_or_failed = await _restart_playing(
        guild, vc, player, decide,
        failed=f"change the volume of this song (the next song starts at {level}%)",
        stopped=f"Playback was stopped. The next song starts at **{level}%**.",
        skipped=f"The song was skipped meanwhile. The next song starts at **{level}%**.",
        label="Volume change", keep_place=True)
    if stored_or_failed is None:
        return done
    if player.current is not None:
        await refresh_now_playing(guild, paused=music.music_paused(vc))
    return stored_or_failed


@needs_music_on
async def music_loop(ctx: MusicContext, mode: LoopMode) -> MusicResult:
    if ctx.connected() is None:
        return _error(NOT_CONNECTED)
    refused = ctx.refusal("loop")
    if refused is not None:
        return refused
    ctx.player.loop_mode = mode
    announce(ctx.guild, f"loop_{mode.value}")
    return _info(f"Loop set to **{mode.value}**.")


def filter_status(name: str) -> str:
    if music.filter_chain(name):
        return f"Audio filter: **{name}** (music only). `/filter off` turns it off."
    return "Audio filter: **off**. Try `/filter bass boost`, `nightcore` or `slowed`."


@needs_music_on
async def music_filter(ctx: MusicContext, preset: Optional[str] = None) -> MusicResult:
    """
    Show the audio filter, or (preset given) change it - with /loop's permission rule.
    Playing: restart the current song at its current position with the new chain (under the
    player lock, like /seek). Idle: just store it for the next song. Slow: the restart
    re-resolves the stream, so the slash command defers first.
    """
    player = ctx.player
    if preset is None:
        refused = ctx.refusal("filter_status")
        return refused if refused is not None else _info(filter_status(player.filter_name))
    name = music.normalise_filter(preset)
    if name is None:
        return _error("I don't know that filter. Choose: " + ", ".join(music.FILTER_PRESETS) + ".")
    vc = ctx.connected()
    if vc is None:
        return _error(NOT_CONNECTED)
    refused = ctx.refusal("filter_set")
    if refused is not None:
        return refused
    off = name == music.FILTER_OFF
    event, later = ("filter_off", "filter_off_later") if off else ("filter", "filter_later")
    if name == player.filter_name:       # cheap early out; re-checked under the lock below
        return _info(filter_status(name))

    guild = ctx.guild

    def decide() -> Union[Tuple[music.Track, float], MusicResult]:
        # Runs UNDER the player lock. A concurrent identical /filter that waited for the lock
        # lands here after the first has set the name, and must not restart again.
        if name == player.filter_name:
            return _info(filter_status(name))
        # Also decided under the lock: while an advance is loading the next track it holds the
        # lock and nothing is audible yet, but that track will be built with the filter it
        # captured earlier - so wait for it, then restart it like any playing song.
        track = player.current
        if track is None or not music.music_active(vc, player):
            player.filter_name = name        # nothing playing: applies from the next song
            announce(guild, later, name=name)
            return _info(filter_status(name) + " It applies from the next song.")
        if track.is_local is False and not track.query.startswith("http"):
            player.filter_name = name        # can't rebuild this one: the next song gets it
            announce(guild, later, name=name)
            return _info(filter_status(name) + " I can't change this track while it plays, "
                         "so it applies from the next song.")
        # position() is TRACK time, which is what -ss takes. Read under the lock, right
        # before the restart, so the time spent waiting for it isn't lost.
        return track, music.clamp_seek(player.position(), track.duration)

    stored_or_failed = await _restart_playing(
        guild, vc, player, decide, failed="change the filter",
        stopped="Playback was stopped, so I didn't change the filter.",
        label="Filter change", filter_change=name, keep_place=True)
    if stored_or_failed is not None:
        return stored_or_failed
    announce(guild, event, name=name)
    return _info(filter_status(name))


def autoplay_status(guild_id: int) -> str:
    if autoplay_on(guild_id):
        return ("Autoplay is **on** in this server: when the queue runs out I'll keep going with songs "
                "related to the last one. `/stop` or `/autoplay off` ends it.")
    return "Autoplay is **off** in this server: I'll stop when the queue runs out."


@needs_music_on
async def music_autoplay(ctx: MusicContext, state: Optional[bool] = None) -> MusicResult:
    """Show autoplay, or (state given) switch it for this server - with /loop's permission rule."""
    if state is None:
        refused = ctx.refusal("autoplay_status")
        return refused if refused is not None else _info(autoplay_status(ctx.guild.id))
    if ctx.connected() is None:
        return _error(NOT_CONNECTED)
    refused = ctx.refusal("autoplay_set")
    if refused is not None:
        return refused
    db.set_guild_bool(ctx.guild.id, config.AUTOPLAY_KEY, state)   # survives a restart
    log.info(f"Autoplay is now {'on' if state else 'off'} in guild {ctx.guild.id}")
    return _info(autoplay_status(ctx.guild.id))


@needs_music_on
async def music_remove(ctx: MusicContext, position: int) -> MusicResult:
    if ctx.connected() is None:
        return _error(NOT_CONNECTED)
    refused = ctx.refusal("remove_own")      # in the call (or an admin) before anything else
    if refused is not None:
        return refused
    queue = ctx.player.queue
    target = music.peek_at(queue, position)
    if target is None:
        return _error("There's no track at position " + str(position) + ".")
    # Users may only remove what they queued; admins may remove anything, and so may a DJ
    # when the server has a DJ role (access.ADMIN_WITHOUT_ROLE keeps today's rule otherwise)
    if not music.is_requester(target, ctx.user_id, str(ctx.interaction.user)):
        role_id = dj_role_id(ctx.guild)
        role_set = role_id is not None
        level = level_in(ctx.guild, ctx.user_id, role_id,
                         voice.active_channel(voice.get_voice_client(ctx.guild)))
        if not access.allowed(level, "remove_other", role_set):
            if role_set:
                return _refusal(dj_only_text(ctx.guild, role_id))
            return _refusal("That track was queued by " + markup.escape_markdown(target.requested_by)
                            + ". You can only remove your own.")

    music.remove_at(queue, position)  # `target` above already proved it exists
    announce(ctx.guild, "remove", title=target.title)
    return _info("Removed **" + markup.escape_markdown(target.title) + "** from the queue.")


@needs_music_on
async def music_shuffle(ctx: MusicContext) -> MusicResult:
    if ctx.connected() is None:
        return _error(NOT_CONNECTED)
    refused = ctx.refusal("shuffle")
    if refused is not None:
        return refused
    queue = ctx.player.queue
    if len(queue) < 2:
        return _error("Not enough tracks queued to shuffle.")
    music.shuffle_queue(queue)
    announce(ctx.guild, "shuffle", n=voicelines.count_of(len(queue), "song"))
    return _info("Shuffled **" + str(len(queue)) + "** queued track(s).")


@needs_music_on
async def music_clearqueue(ctx: MusicContext) -> MusicResult:
    if ctx.connected() is None:
        return _error(NOT_CONNECTED)
    if not ctx.is_admin():
        return _error(ADMIN_ONLY_MSG)
    queue = ctx.player.queue
    count = len(queue) + ctx.player.drop_waiting_songs("cleared")
    if count == 0:
        return _error("The queue is already empty.")
    queue.clear()
    announce(ctx.guild, "clearqueue", n=voicelines.count_of(count, "song"))
    return _info("Cleared **" + str(count) + "** queued track(s). Current track keeps playing.")


@needs_music_on
async def music_skipto(ctx: MusicContext, position: int) -> MusicResult:
    vc = ctx.connected()
    if vc is None:
        return _error(NOT_CONNECTED)
    refused = ctx.refusal("skipto")
    if refused is not None:
        return refused
    player = ctx.player
    if not music.music_active(vc, player):
        # Nothing to stop: while the next track loads, vc.stop() does nothing and play_track's
        # new_play() would clear the flag, so the queue would be cut and the song still play.
        # Refused before the queue is touched.
        return _refusal(BUSY_LOADING) if player.lock.locked() else nothing_playing(player)
    target = music.peek_at(player.queue, position)
    if target is None:
        return _error("There's no track at position " + str(position) + ".")

    dropped = music.drop_before(player.queue, position)
    player.skip_requested = True
    # stop() fires the after-callback, which pulls the next track off the queue
    vc.stop()
    announce(ctx.guild, "skipto", title=target.title)
    reply = NEXT + " Skipping to **" + markup.escape_markdown(target.title) + "**"
    if dropped:
        reply += " (" + str(dropped) + " track(s) skipped)"
    return reply + "."
#--------------------------------------

#----Status------
async def build_status(interaction: discord.Interaction) -> str:
    """Assemble the /status report. Kept out of the command so it stays readable."""
    bot_state = "Enabled ✅" if bot_enabled else "Disabled ❌"

    try:
        await asyncio.get_running_loop().run_in_executor(None, ollama.list)
        ollama_state = "Connected ✅"
    # Not running, not reachable, or answering 200 with something that isn't Ollama
    # (ValueError covers JSONDecodeError and pydantic's ValidationError).
    except models.OLLAMA_ERRORS:
        ollama_state = "Unavailable ❌"

    stats = db.get_stats()
    throttled = get_rate_limited_count()
    guild = interaction.guild

    current = voice.active_channel(voice.get_voice_client(guild)) if guild else None
    if current is not None:
        voice_state = f"In **{current.name}** ({voice.humans_in(current)} listener(s))"
    else:
        voice_state = "Not connected"

    ffmpeg_state = "Found ✅" if music.find_ffmpeg() else "Missing ❌"
    if guild:
        mp = music_manager.player_for(guild.id)
        playing = markup.escape_markdown(mp.current.title) if mp.current else "nothing"
        music_state = f"{playing} | {len(mp.queue)} queued | loop {mp.loop_mode.value}"
        if not music_enabled:
            music_state = "Disabled ❌"
    else:
        music_state = "n/a"

    return (
        f"\U0001F4CA **Amy Status**\n"
        f"Bot: {bot_state}\n"
        f"Ollama: {ollama_state} | Model: `{model_manager.current}`\n"
        f"Voice: {voice_state}\n"
        f"Music: {music_state} | FFmpeg: {ffmpeg_state}\n"
        f"Memory: {stats['total_messages']} messages across {stats['active_channels']} channel(s)\n"
        f"Rate limits: {throttled} user(s) currently throttled"
    )
#--------------------------------------

#----Forget Confirmation------
class ForgetConfirm(discord.ui.View):
    """
    Confirm/cancel buttons for /forget.

    Replaces the old reaction flow: buttons need no `reactions` intent, no pending-state
    dictionary keyed by message id, and can be scoped to the requester directly.
    """

    TIMEOUT: float = 60.0

    def __init__(self, requester_id: int, server_id, channel_id: int) -> None:
        super().__init__(timeout=self.TIMEOUT)
        self.requester_id = requester_id
        self.server_id = server_id
        self.channel_id = channel_id
        self.message: Optional[discord.Message] = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.requester_id:
            return True
        await interaction.response.send_message(
            embed=ui.error_embed("Only the person who ran the command can confirm this."),
            ephemeral=True)
        return False

    async def on_timeout(self) -> None:
        if self.message is None:
            return
        try:
            await self.message.edit(
                embed=ui.info_embed("Request timed out. Nothing was deleted."), view=None)
        except discord.HTTPException:
            pass

    @discord.ui.button(label="Wipe memory", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction,
                      button: discord.ui.Button) -> None:
        db.clear_channel(self.server_id, self.channel_id)
        self.stop()
        await interaction.response.edit_message(
            embed=ui.info_embed("Conversation memory for this channel has been cleared."),
            view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction,
                     button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(
            embed=ui.info_embed("Cancelled. Nothing was deleted."), view=None)
#--------------------------------------

#----Slash Command Helpers------
async def voice_gate(interaction: discord.Interaction) -> bool:
    """
    Apply the shared voice cooldown. Read-only music commands and admins skip it.
    Returns False (and refuses privately) when the caller is over the limit.
    """
    if is_admin_member(interaction.guild, interaction.user.id):
        return True
    allowed, reset_in = check_voice_cooldown(interaction.user.id)
    if allowed:
        return True
    await deny(interaction, f"Too many voice commands. Try again in {reset_in}s.")
    return False


async def require_guild(interaction: discord.Interaction) -> Optional[discord.Guild]:
    """
    Narrow interaction.guild for the type checker.

    @app_commands.guild_only() already stops these running in DMs, but the attribute stays
    Optional, so this makes the guarantee explicit instead of scattering asserts.
    """
    if interaction.guild is not None:
        return interaction.guild
    await deny(interaction, "That only works in a server.")
    return None


async def simple_music(
    interaction: discord.Interaction,
    handler: Callable[..., Awaitable[MusicResult]],
    *args: Any,
    cooldown: bool = True,
) -> None:
    """
    Run a music command that needs no network work, so it can answer immediately.
    Read-only commands pass cooldown=False: looking at the queue costs nothing.
    """
    guild = await require_guild(interaction)
    if guild is None:
        return
    if cooldown and not await voice_gate(interaction):
        return
    await send_reply(interaction, await handler(MusicContext.build(interaction, guild), *args))
#--------------------------------------

#----Slash Commands------
# Registration only. Each validates through Discord's own typing, then delegates to the
# handlers above. Commands doing network work defer first: Discord requires a response
# within 3 seconds and yt-dlp resolution takes several.

@tree.command(name="help", description="Show Amy's commands")
async def slash_help(interaction: discord.Interaction) -> None:
    is_adm = is_admin_member(interaction.guild, interaction.user.id)
    # Embeds: a description holds 4096 characters, a plain message only 2000
    await interaction.response.send_message(
        embeds=ui.help_embeds(help_pages(is_adm)), ephemeral=True)


@tree.command(name="dice", description="Roll dice")
@app_commands.describe(sides="Number of sides (default 6)",
                       amount="How many dice to roll (default 1)")
async def slash_dice(
    interaction: discord.Interaction,
    sides: app_commands.Range[int, 1, MAX_DICE_SIDES] = 6,
    amount: app_commands.Range[int, 1, MAX_DICE_AMOUNT] = 1,
) -> None:
    # Range makes Discord reject out-of-bounds input client-side, so the event-loop
    # freeze this once allowed is unreachable rather than merely guarded.
    rolls = [random.randint(1, sides) for _ in range(amount)]
    if amount == 1:
        await interaction.response.send_message(
            "\U0001F3B2 Rolled 1d%d: **%d**" % (sides, rolls[0]))
        return
    breakdown = " + ".join("**%d**" % r for r in rolls)
    await interaction.response.send_message(
        "\U0001F3B2 Rolled %dd%d: %s = **%d**" % (amount, sides, breakdown, sum(rolls)))


@tree.command(name="rng", description="Generate a random number between two values")
@app_commands.describe(minimum="Lowest possible value", maximum="Highest possible value")
async def slash_rng(interaction: discord.Interaction, minimum: int, maximum: int) -> None:
    if minimum > maximum:
        await deny(interaction, "Min must be less than or equal to Max.")
        return
    await interaction.response.send_message(
        "\U0001F3B2 Random number between %d and %d: **%d**"
        % (minimum, maximum, random.randint(minimum, maximum)))


@tree.command(name="websearch", description="Search the web and show the results")
@app_commands.describe(query="What to search for",
                       recency="Only show results from this recently")
@app_commands.choices(recency=[
    app_commands.Choice(name="Past day", value="day"),
    app_commands.Choice(name="Past week", value="week"),
    app_commands.Choice(name="Past month", value="month"),
    app_commands.Choice(name="Past year", value="year"),
])
async def slash_websearch(interaction: discord.Interaction, query: str,
                          recency: Optional[app_commands.Choice[str]] = None) -> None:
    if not WEB_SEARCH:
        await deny(interaction, "Web search is turned off on my host.")
        return
    # Amy usually searches on her own during conversation; this is the manual override
    # for when you want the raw sources, or when she decides not to search.
    if not is_admin_member(interaction.guild, interaction.user.id):
        allowed, reset_in = check_voice_cooldown(interaction.user.id)
        if not allowed:
            await deny(interaction, f"Too many searches. Try again in {reset_in}s.")
            return

    await interaction.response.defer()
    # This view is about the raw sources, so skip fetching page bodies - they cost several
    # seconds and never reach the embed. Amy's own searches during conversation do fetch them.
    # Blank recency means no filter, as the option's wording says - not "infer one".
    results = await websearch.search(query, recency=recency.value if recency else "any",
                                     with_content=False)
    await send_reply(interaction, Reply(embed=ui.search_web_embed(query, results)))


@tree.command(name="join", description="Bring Amy into your voice channel")
@app_commands.guild_only()
async def slash_join(interaction: discord.Interaction) -> None:
    if not await voice_gate(interaction):
        return
    guild = await require_guild(interaction)
    if guild is None:
        return
    await interaction.response.defer()
    await send_reply(interaction,
                     await voice_join(interaction, guild))


@tree.command(name="leave", description="Make Amy leave her voice channel")
@app_commands.guild_only()
async def slash_leave(interaction: discord.Interaction) -> None:
    if not await voice_gate(interaction):
        return
    guild = await require_guild(interaction)
    if guild is None:
        return
    await interaction.response.defer()
    await send_reply(interaction,
                     await voice_leave(interaction, guild))


@tree.command(name="create", description="Create a voice channel and join it")
@app_commands.describe(name="Channel name (defaults to Amy's Room)")
@app_commands.guild_only()
@admin_only()
async def slash_create(interaction: discord.Interaction, name: str = "") -> None:
    guild = await require_guild(interaction)
    if guild is None:
        return
    await interaction.response.defer()
    await send_reply(interaction,
                     await voice_create(interaction, guild, name))


@tree.command(name="play", description="Play a song, URL, or playlist")
@app_commands.describe(query="Song name, YouTube/SoundCloud URL, playlist URL, or local file")
@app_commands.guild_only()
async def slash_play(interaction: discord.Interaction, query: str) -> None:
    if not await voice_gate(interaction):
        return
    guild = await require_guild(interaction)
    if guild is None:
        return
    await interaction.response.defer()   # resolution takes seconds
    await send_reply(interaction, await music_play(MusicContext.build(interaction, guild), query))


@tree.command(name="search", description="Search and pick from the top results")
@app_commands.describe(query="What to search for")
@app_commands.guild_only()
async def slash_search(interaction: discord.Interaction, query: str) -> None:
    if not await voice_gate(interaction):
        return
    guild = await require_guild(interaction)
    if guild is None:
        return
    await interaction.response.defer()
    await send_reply(interaction,
                     await music_search(MusicContext.build(interaction, guild), query))


@tree.command(name="lyrics", description="Show lyrics for the current song, or search for one")
@app_commands.describe(song="Song to look up, like 'artist - title' (empty = the current track)")
@app_commands.guild_only()
async def slash_lyrics(interaction: discord.Interaction, song: str = "") -> None:
    guild = await require_guild(interaction)
    if guild is None:
        return
    await interaction.response.defer()
    await send_reply(interaction,
                     await music_lyrics(MusicContext.build(interaction, guild), song))


@tree.command(name="pause", description="Pause playback")
@app_commands.guild_only()
async def slash_pause(interaction: discord.Interaction) -> None:
    await simple_music(interaction, music_pause)


@tree.command(name="resume", description="Resume playback")
@app_commands.guild_only()
async def slash_resume(interaction: discord.Interaction) -> None:
    await simple_music(interaction, music_resume)


@tree.command(name="skip", description="Skip the current track")
@app_commands.guild_only()
async def slash_skip(interaction: discord.Interaction) -> None:
    await simple_music(interaction, music_skip)


@tree.command(name="previous", description="Go back to the previous track")
@app_commands.guild_only()
async def slash_previous(interaction: discord.Interaction) -> None:
    await simple_music(interaction, music_previous)


@tree.command(name="shush", description="Stop Amy talking (the music carries on)")
@app_commands.guild_only()
async def slash_shush(interaction: discord.Interaction) -> None:
    await simple_music(interaction, music_shush)


@tree.command(name="seek", description="Jump to a position in the current track")
@app_commands.describe(position="Where to jump to: 1:30, 1:02:03, or seconds")
@app_commands.guild_only()
async def slash_seek(interaction: discord.Interaction, position: str) -> None:
    if not await voice_gate(interaction):
        return
    guild = await require_guild(interaction)
    if guild is None:
        return
    # Seeking re-resolves the stream URL, which is slow enough to blow Discord's 3s window
    await interaction.response.defer()
    await send_reply(interaction,
                     await music_seek(MusicContext.build(interaction, guild), position))


@tree.command(name="replay", description="Restart the current track from the beginning")
@app_commands.guild_only()
async def slash_replay(interaction: discord.Interaction) -> None:
    if not await voice_gate(interaction):
        return
    guild = await require_guild(interaction)
    if guild is None:
        return
    await interaction.response.defer()
    await send_reply(interaction, await music_replay(MusicContext.build(interaction, guild)))


@tree.command(name="stop", description="Stop playback and clear the queue (Amy stays)")
@app_commands.guild_only()
async def slash_stop(interaction: discord.Interaction) -> None:
    await simple_music(interaction, music_stop)


@tree.command(name="queue", description="Show what's playing and what's queued")
@app_commands.describe(page="Page number (10 tracks per page)")
@app_commands.guild_only()
async def slash_queue(
    interaction: discord.Interaction,
    page: app_commands.Range[int, 1, 100] = 1,
) -> None:
    await simple_music(interaction, music_queue, page, cooldown=False)


@tree.command(name="nowplaying", description="Show the current track")
@app_commands.guild_only()
async def slash_nowplaying(interaction: discord.Interaction) -> None:
    await simple_music(interaction, music_nowplaying, cooldown=False)


@tree.command(name="remove", description="Remove a track you queued")
@app_commands.describe(position="Queue position, as shown by /queue")
@app_commands.guild_only()
async def slash_remove(
    interaction: discord.Interaction,
    position: app_commands.Range[int, 1, 100],
) -> None:
    await simple_music(interaction, music_remove, position)


@tree.command(name="skipto", description="Jump ahead to a queued track")
@app_commands.describe(position="Queue position, as shown by /queue")
@app_commands.guild_only()
async def slash_skipto(
    interaction: discord.Interaction,
    position: app_commands.Range[int, 1, 100],
) -> None:
    await simple_music(interaction, music_skipto, position)


@tree.command(name="shuffle", description="Shuffle the queued tracks")
@app_commands.guild_only()
async def slash_shuffle(interaction: discord.Interaction) -> None:
    await simple_music(interaction, music_shuffle)


@tree.command(name="loop", description="Set repeat mode")
@app_commands.describe(mode="What to repeat")
@app_commands.choices(mode=[
    app_commands.Choice(name="off", value="off"),
    app_commands.Choice(name="track", value="track"),
    app_commands.Choice(name="queue", value="queue"),
])
@app_commands.guild_only()
async def slash_loop(interaction: discord.Interaction,
                     mode: app_commands.Choice[str]) -> None:
    await simple_music(interaction, music_loop, LoopMode(mode.value))


@tree.command(name="filter", description="Change how the music sounds (music only)")
@app_commands.describe(preset="off, bass boost, nightcore or slowed (empty shows the current one)")
@app_commands.choices(preset=[app_commands.Choice(name=n, value=n) for n in music.FILTER_PRESETS])
@app_commands.guild_only()
async def slash_filter(interaction: discord.Interaction,
                       preset: Optional[app_commands.Choice[str]] = None) -> None:
    if not await voice_gate(interaction):
        return
    guild = await require_guild(interaction)
    if guild is None:
        return
    # Changing it restarts the song, which re-resolves the stream URL (slow)
    await interaction.response.defer()
    await send_reply(interaction, await music_filter(
        MusicContext.build(interaction, guild), None if preset is None else preset.value))


@tree.command(name="autoplay", description="Keep playing related songs when the queue ends")
@app_commands.describe(state="on or off (leave empty to see the current setting)")
@app_commands.choices(state=[
    app_commands.Choice(name="on", value="on"),
    app_commands.Choice(name="off", value="off"),
])
@app_commands.guild_only()
async def slash_autoplay(interaction: discord.Interaction,
                         state: Optional[app_commands.Choice[str]] = None) -> None:
    await simple_music(interaction, music_autoplay,
                       None if state is None else state.value == "on")


@tree.command(name="clearqueue", description="Empty the queue (current track keeps playing)")
@app_commands.guild_only()
@admin_only()
async def slash_clearqueue(interaction: discord.Interaction) -> None:
    await simple_music(interaction, music_clearqueue)


@tree.command(name="volume", description="Show or set playback volume")
@app_commands.describe(level="Volume percent (omit to see the current value)")
@app_commands.guild_only()
@admin_only()
async def slash_volume(
    interaction: discord.Interaction,
    level: Optional[app_commands.Range[int, 0, 100]] = None,
) -> None:
    if not await voice_gate(interaction):
        return
    guild = await require_guild(interaction)
    if guild is None:
        return
    await interaction.response.defer()
    await send_reply(interaction, await music_volume(MusicContext.build(interaction, guild), level))


@tree.command(name="say", description="Make Amy say something in her voice channel")
@app_commands.describe(text="What she should say (English)")
@app_commands.guild_only()
@admin_only()
async def slash_say(interaction: discord.Interaction,
                    text: app_commands.Range[str, 1, 500]) -> None:
    guild = await require_guild(interaction)
    if guild is None:
        return
    started, reply = start_saying(guild, text)
    await send_reply(interaction, Reply(embed=ui.info_embed(reply) if started
                                        else ui.error_embed(reply)), ephemeral=True)


def voice_status(guild_id: int) -> str:
    """The /voice report: the switch, the engine, and the voice settings (Up next is this
    server's own setting)."""
    if speaker is None:
        return ("\U0001F507 **Voice: not set up.** Set `TTS=on` in `.env` and restart "
                "(the README's \"Amy's voice\" section covers the one-time install).")
    switch = "on" if voice_enabled else "off (`/voice on` to enable)"
    engine = {"ready": "ready", "loading": "loading...", "off": "not started yet",
              "failed": f"failed - {speaker.problem}"}.get(speaker.state, speaker.state)
    usage = ""
    if isinstance(speaker.engine, elevenlabs_tts.ElevenLabsEngine):
        # Counts are per voice: this line is the main voice (it also counts any Vietnamese it
        # reads), the next one the own Vietnamese voice.
        usage = (f"\nElevenLabs: {speaker.engine.status_line()}"
                 f"\nVietnamese: {speaker.engine.vi_status()}")
    return (f"\U0001F50A **Voice: {switch}**\n"
            f"Up next: {'on' if up_next_on(guild_id) else 'off'}\n"
            f"Engine: {engine}\n"
            f"Voice: {describe_voice()}, "
            f"level {round(VOICE_LEVEL * 100)}%{usage}\n"
            f"Music while I talk: {round(DUCK_LEVEL * 100)}%")


@tree.command(name="voice", description="Turn Amy's voice in calls on or off, or show its status")
@app_commands.describe(state="on or off (leave empty to see the status)",
                       up_next="Say the next song's name when one ends by itself: on or off")
@app_commands.choices(state=[
    app_commands.Choice(name="on", value="on"),
    app_commands.Choice(name="off", value="off"),
], up_next=[
    app_commands.Choice(name="on", value="on"),
    app_commands.Choice(name="off", value="off"),
])
@admin_only()
async def slash_voice(interaction: discord.Interaction,
                      state: Optional[app_commands.Choice[str]] = None,
                      up_next: Optional[app_commands.Choice[str]] = None) -> None:
    global voice_enabled
    guild = interaction.guild
    assert guild is not None      # admin_only refuses DMs (an admin needs a server)
    if state is None and up_next is None:
        await interaction.response.send_message(voice_status(guild.id), ephemeral=True)
        return
    if speaker is None:
        await deny(interaction, NO_VOICE)
        return
    parts = []
    if state is not None:
        voice_enabled = state.value == "on"
        db.set_bool_setting("voice_enabled", voice_enabled)   # survives a restart
        if not voice_enabled:
            shush(guild)                                      # off means quiet now, not later
        log.info("Voice is now " + state.value)
        parts.append("\U0001F50A My voice is **on**." if voice_enabled
                     else "\U0001F507 My voice is **off**.")
    if up_next is not None:
        up_next_enabled = up_next.value == "on"
        db.set_guild_bool(guild.id, config.UP_NEXT_KEY, up_next_enabled)  # survives a restart
        log.info(f"Up-next announcements are now {up_next.value} in guild {guild.id}")
        parts.append("I'll say what's up next in this server (when my voice is on)."
                     if up_next_enabled else "I won't announce the next song in this server.")
    await interaction.response.send_message(" ".join(parts))


VOTE_SHARE_WORDS = {
    "half": "at least half of the people in my voice channel (with 2 people, 1 vote skips)",
    "majority": "more than half of the people in my voice channel",
    "two-thirds": "at least two thirds of the people in my voice channel",
}
MAX_DJ_NAMES = 15


def dj_overview(guild: discord.Guild) -> str:
    """The /dj show report: the role, the vote share and who is a DJ in Amy's channel now."""
    saved, exists = saved_dj_role(guild)
    role = guild.get_role(saved) if saved is not None and exists else None
    if role is not None:
        role_line = f"**{markup.escape_markdown(role.name)}** (by id, so renaming it is safe)"
    elif saved is not None:
        role_line = ("the saved role was deleted, so there is none for now - everyone in the "
                     "call is a DJ until you set a new one")
    else:
        role_line = "none - everyone in the call is a DJ"
    share = vote_share(guild.id)
    current = voice.active_channel(voice.get_voice_client(guild))
    if current is None:
        djs = "I'm not in a voice channel."
    else:
        in_force = role_in_force(saved, exists)     # read above: one SQLite read for every member
        names = [markup.escape_markdown(m.display_name) for m in current.members
                 if not m.bot and level_in(guild, m.id, in_force, current) >= Level.DJ]
        shown = ", ".join(names[:MAX_DJ_NAMES]) + (
            f" and {len(names) - MAX_DJ_NAMES} more" if len(names) > MAX_DJ_NAMES else "")
        djs = shown if names else "nobody right now"
    return (f"**DJ role:** {role_line}\n"
            f"**Skip votes:** {share} - skipping someone else's song needs {VOTE_SHARE_WORDS[share]}\n"
            f"**DJs in my channel now:** {djs}")


def dj_update(guild: discord.Guild, action: str, role: Optional[discord.Role],
              share: Optional[str]) -> Reply:
    """/dj role | clear | votes: store the choice for this server (show is dj_overview)."""
    if action == "role":
        if role is None:
            return _error("Pick the role to use: `/dj action:role role:@Role`.")
        if role.id == guild.id:
            return _error("That is @everyone - pick a real role, or use `/dj action:clear` "
                          "to let everyone in the call be a DJ.")
        if role.is_bot_managed() or role.is_integration():
            return _error("That role belongs to a bot or an integration, so no member can hold "
                          "it. Pick a role people can have (the server booster role is fine).")
        db.set_guild_setting(guild.id, config.DJ_ROLE_KEY, str(role.id))
        log.info(f"DJ role set to {role.id} in guild {guild.id}")
        return _info(f"The DJ role is now **{markup.escape_markdown(role.name)}**. Only members "
                     "with it, anyone alone with me, and admins can control playback; everyone "
                     "in the call can still queue songs, skip their own, and vote to skip "
                     "someone else's.")
    if action == "clear":
        db.clear_guild_setting(guild.id, config.DJ_ROLE_KEY)
        log.info(f"DJ role cleared in guild {guild.id}")
        return _info("No DJ role: everyone in my voice channel is a DJ again.")
    if action == "votes":
        if share is None or share not in config.VOTE_SHARES:
            return _error("Pick the share: " + ", ".join(f"`{s}`" for s in config.VOTE_SHARES) + ".")
        db.set_guild_setting(guild.id, config.VOTE_SHARE_KEY, share)
        log.info(f"Vote share set to {share} in guild {guild.id}")
        return _info(f"Skipping someone else's song will need **{share}**: "
                     f"{VOTE_SHARE_WORDS[share]}. Admins, whoever queued the song, "
                     "anyone alone with me and DJs (when a role is set) skip at once.")
    return _info(dj_overview(guild))


@tree.command(name="dj", description="Show or set this server's DJ role and skip-vote share")
@app_commands.describe(action="show, set the role, clear it, or set the vote share",
                       role="The DJ role (for action: role)",
                       share="How much of the call must vote (for action: votes)")
@app_commands.choices(action=[
    app_commands.Choice(name="show", value="show"),
    app_commands.Choice(name="role", value="role"),
    app_commands.Choice(name="clear", value="clear"),
    app_commands.Choice(name="votes", value="votes"),
], share=[app_commands.Choice(name=s, value=s) for s in config.VOTE_SHARES])
@app_commands.guild_only()
@admin_only()
async def slash_dj(interaction: discord.Interaction, action: app_commands.Choice[str],
                   role: Optional[discord.Role] = None,
                   share: Optional[app_commands.Choice[str]] = None) -> None:
    guild = await require_guild(interaction)
    if guild is None:
        return
    reply = dj_update(guild, action.value, role, share.value if share else None)
    await send_reply(interaction, reply, ephemeral=True)


def set_chat_enabled(on: bool) -> str:
    global bot_enabled
    bot_enabled = on
    db.set_bool_setting("bot_enabled", on)   # survives a restart
    state = "enabled" if on else "disabled"
    log.info("Bot is now " + state)
    return "\U0001F916 Bot is now **%s**" % state


def set_music_enabled(on: bool) -> str:
    global music_enabled
    music_enabled = on
    db.set_bool_setting("music_enabled", on)
    state = "on" if on else "off"
    log.info("Music is now " + state)
    if not on:
        for guild_id, player in list(music_manager.players.items()):
            guild = bot.get_guild(guild_id)
            stop_playback(player, voice.get_voice_client(guild) if guild else None)
        for guild_id in db.saved_guild_ids():
            db.clear_player_state(guild_id)
    return f"Music is now **{state}**."


@tree.command(name="toggle", description="Enable or disable Amy's chat replies")
@admin_only()
async def slash_toggle(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(set_chat_enabled(not bot_enabled))


@tree.command(name="status", description="Show bot, Ollama, voice and memory status")
@admin_only()
async def slash_status(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=True)   # ollama.list() hits the network
    await send_reply(interaction, await build_status(interaction))


@tree.command(name="model", description="Show or switch the Ollama model")
@app_commands.describe(name="Model to switch to (omit to see the current one)")
@admin_only()
async def slash_model(interaction: discord.Interaction, name: str = "") -> None:
    await interaction.response.defer()
    shown = False

    async def edit_reply(text: str) -> bool:
        # The deferred "thinking" message is edited in place, stage by stage. A failed edit
        # (deleted message, expired token, network trouble) is cosmetic: the switch itself
        # carries on, so this is a boundary for the errors an edit can raise.
        try:
            await interaction.edit_original_response(content=text)
        except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError) as e:
            log.debug(f"/model progress edit failed: {type(e).__name__}: {e}")
            return False
        return True

    async def progress(text: str) -> None:
        nonlocal shown
        shown = await edit_reply(text) or shown

    result = await model_manager.switch(name, progress)
    # Read the warm-up task before any await: a second /model could replace it meanwhile
    warm_task = model_manager.warmup_task
    if not shown:
        # No name, a refusal, or every edit failed: the plain one-message answer
        await send_reply(interaction, result)
        return
    if not await edit_reply(f"{result}\n{models.WARMING_LINE}"):
        # Edits worked at first, then stopped (message deleted, token gone): the message now
        # shows a stale "Switching/Loading", so the answer, with its reasoning note, goes out
        # as a normal reply. If a failed edit had in fact reached Discord this can repeat the
        # text once; that beats losing the answer. No "Ready" line is tracked then.
        await send_reply(interaction, result)
        return
    age = (discord.utils.utcnow() - interaction.created_at).total_seconds()
    line = await model_manager.wait_ready(name, warm_task, models.wait_budget(age))
    await edit_reply(f"{result}\n{line}")


@tree.command(name="forget", description="Wipe Amy's conversation memory for this channel")
@app_commands.guild_only()
@admin_only()
async def slash_forget(interaction: discord.Interaction) -> None:
    server_id = interaction.guild.id if interaction.guild else "DM"
    view = ForgetConfirm(interaction.user.id, server_id, interaction.channel_id or 0)
    await interaction.response.send_message(
        embed=ui.error_embed(
            "This will wipe all conversation memory for this channel.",
            heading="Are you sure?"),
        view=view,
    )
    view.message = await interaction.original_response()
#--------------------------------------

#----Slash Command Error Handling------
@tree.error
async def on_app_command_error(interaction: discord.Interaction,
                               error: app_commands.AppCommandError) -> None:
    """
    Catch anything a slash command didn't handle itself.

    None of the command callbacks wrap their own body, so without this an unexpected
    exception - yt-dlp changing, Ollama dying mid-reply, Discord refusing an edit - reaches
    discord.py's default handler, which logs to stderr and leaves the interaction unanswered.
    The user sees "The application did not respond", or nothing at all if the command had
    already deferred, with no way to connect that to anything in the console.

    A silent failure is the expensive kind: it costs debugging time precisely because
    nothing announces itself. So this says something to the user and logs the command,
    the caller and the full traceback.
    """
    # A failed check has already explained itself - admin_only() and voice_gate() reply
    # before returning False. Re-reporting it would double up on the user and fill the
    # console with tracebacks for ordinary permission denials.
    if isinstance(error, app_commands.CheckFailure):
        return

    # CommandInvokeError wraps the real exception; unwrap so the log names the actual cause.
    original = getattr(error, "original", error)
    command = interaction.command.name if interaction.command else "unknown"
    where = interaction.guild.name if interaction.guild else "a DM"
    log.error(f"/{command} raised for {interaction.user} in {where}: "
              f"{type(original).__name__}: {original}",
              exc_info=(type(original), original, original.__traceback__))

    try:
        await deny(interaction, "Something went wrong running that command. "
                                "It's been logged - try again, and tell an admin if it "
                                "keeps happening.")
    except discord.HTTPException:
        # The interaction may already be dead (past Discord's 15-minute token window, or
        # the 3-second one if the command never deferred). Nothing more to do; it is logged.
        pass
#--------------------------------------

class PageStatus:
    def __init__(self) -> None:
        self.text = ""

    async def send(self, content: str, **_: Any) -> "PageStatus":
        self.text = content
        return self

    async def edit(self, *, content: Optional[str] = None, embed: Optional[discord.Embed] = None) -> None:
        self.text = f"{embed.author.name}: {embed.title}" if embed else content or ""

    async def delete(self) -> None:
        self.text = ""


class PageInteraction:
    def __init__(self, guild: discord.Guild) -> None:
        owner = guild.owner_id or 0
        self.user, self.guild, self.followup = guild.get_member(owner) or discord.Object(owner), guild, PageStatus()

    @property
    def channel_id(self) -> Optional[int]:
        return music_manager.player_for(self.guild.id).text_channel_id


def owner_context(page: PageInteraction) -> MusicContext:
    return MusicContext.build(cast(discord.Interaction, page), page.guild)


def dashboard_guild(guild: discord.Guild) -> Dict[str, Any]:
    vc = voice.get_voice_client(guild)
    channel = voice.joined_channel(vc)
    player = music_manager.players.get(guild.id) or music_manager._new_player(guild.id)

    def shown(track: music.Track) -> Dict[str, Any]:
        return {"title": track.title, "duration": track.duration}

    return {
        "id": str(guild.id), "name": guild.name,
        "channel": channel.name if channel else None,
        "reconnecting": voice.is_reconnecting(vc),
        "volume": round(player.volume * 100),
        "paused": music.music_paused(vc),
        "loop": player.loop_mode.value, "filter": player.filter_name, "autoplay": autoplay_on(guild.id),
        "previous": bool(player.history),
        "current": {**shown(player.current), "position": player.position()} if player.current else None,
        "queue": [shown(track) for track in player.queue],
    }


async def dashboard_state() -> Dict[str, Any]:
    return {"online": bot.is_ready() and bot.ws is not None and bot.ws.open,
            "chat": bot_enabled, "music": music_enabled, "model": model_manager.current,
            "guilds": [dashboard_guild(guild) for guild in bot.guilds]}


async def dashboard_models() -> Dict[str, Any]:
    try:
        return {"models": extract_model_names(await asyncio.to_thread(ollama.list))}
    except models.OLLAMA_ERRORS:
        return {"models": []}


async def dashboard_chat(data: Dict[str, Any]) -> Dict[str, Any]:
    return {"ok": True, "text": set_chat_enabled(dashboard.wanted(data, "value", bool))}


async def dashboard_music(data: Dict[str, Any]) -> Dict[str, Any]:
    return {"ok": True, "text": set_music_enabled(dashboard.wanted(data, "value", bool))}


async def dashboard_model(data: Dict[str, Any]) -> Dict[str, Any]:
    name = dashboard.wanted(data, "value", str)
    text = await model_manager.switch(name)
    return {"ok": model_manager.current == name, "text": text}


def dashboard_server(data: Dict[str, Any]) -> discord.Guild:
    guild = discord.utils.find(lambda g: str(g.id) == data.get("guild"), bot.guilds)
    if guild is None:
        raise dashboard.BadRequest("I'm not in that server.")
    return guild


async def dashboard_player(data: Dict[str, Any], handler: Callable[..., Awaitable[MusicResult]],
                           *args: Any) -> Dict[str, Any]:
    page = PageInteraction(dashboard_server(data))
    result = await handler(owner_context(page), *args)
    if isinstance(result, Reply):
        return {"ok": not result.error, "text": result.embed.description if result.embed else result.content}
    text = result or page.followup.text
    return {"ok": not text.startswith(DENY), "text": text}


SONG_MOVED = "That song isn't there any more, so I didn't change anything."


async def dashboard_song(data: Dict[str, Any], handler: Callable[..., Awaitable[MusicResult]]) -> Dict[str, Any]:
    position, title = dashboard.wanted(data, "value", int), dashboard.wanted(data, "title", str)
    player = music_manager.players.get(dashboard_server(data).id)
    track = music.peek_at(player.queue, position) if player else None
    if track is None or track.title != title:
        return {"ok": False, "text": SONG_MOVED}
    return await dashboard_player(data, handler, position)


async def dashboard_seek(data: Dict[str, Any]) -> Dict[str, Any]:
    position, title = dashboard.wanted(data, "value", int), dashboard.wanted(data, "title", str)
    player = music_manager.players.get(dashboard_server(data).id)
    if player is None or player.current is None or player.current.title != title:
        return {"ok": False, "text": SONG_MOVED}
    return await dashboard_player(data, music_seek, str(position))


async def dashboard_play(data: Dict[str, Any]) -> Dict[str, Any]:
    answer = await dashboard_player(data, music_play, dashboard.wanted(data, "value", str))
    player = music_manager.players.get(dashboard_server(data).id)
    if answer["text"] or player is not None and player.current is not None:
        return answer
    return {"ok": False, "text": "That song didn't start."}


async def dashboard_loop(data: Dict[str, Any]) -> Dict[str, Any]:
    try:
        mode = LoopMode(dashboard.wanted(data, "value", str))
    except ValueError:
        raise dashboard.BadRequest("There is no such loop mode.") from None
    return await dashboard_player(data, music_loop, mode)


async def dashboard_volume(data: Dict[str, Any]) -> Dict[str, Any]:
    level, limits = dashboard.wanted(data, "value", int), slash_volume.get_parameter("level")
    if limits is None or not (limits.min_value or 0) <= level <= (limits.max_value or 0):
        raise dashboard.BadRequest("That volume is out of range.")
    return await dashboard_player(data, music_volume, level)


DASHBOARD_READS: Dict[str, dashboard.Read] = {"models": dashboard_models}
DASHBOARD_ACTIONS: Dict[str, dashboard.Action] = {
    "chat": dashboard_chat,
    "music": dashboard_music,
    "model": dashboard_model,
    "volume": dashboard_volume,
    "pause": lambda data: dashboard_player(data, music_pause),
    "resume": lambda data: dashboard_player(data, music_resume),
    "skip": lambda data: dashboard_player(data, music_skip),
    "stop": lambda data: dashboard_player(data, music_stop),
    "previous": lambda data: dashboard_player(data, music_previous),
    "shuffle": lambda data: dashboard_player(data, music_shuffle),
    "play": dashboard_play,
    "filter": lambda data: dashboard_player(data, music_filter, dashboard.wanted(data, "value", str)),
    "autoplay": lambda data: dashboard_player(data, music_autoplay, dashboard.wanted(data, "value", bool)),
    "remove": lambda data: dashboard_song(data, music_remove),
    "skipto": lambda data: dashboard_song(data, music_skipto),
    "seek": dashboard_seek,
    "loop": dashboard_loop,
}


#----Event Handlers for Discord Bot------
@bot.event
async def setup_hook() -> None:
    if DASHBOARD_PORT:
        await dashboard.start(DASHBOARD_PORT, dashboard_state, DASHBOARD_READS, DASHBOARD_ACTIONS)


@bot.event
async def on_ready() -> None:
    voice.gateway.back()
    log.info(f"{bot.user} is online!")
    activity = discord.Activity(type=discord.ActivityType.watching, name="conversations")
    await bot.change_presence(activity=activity, status=discord.Status.online)
    log.info("Bot status set to: Watching conversations")

    # Register commands with Discord. Guild-scoped so they appear immediately;
    # a global sync can take up to an hour to propagate.
    try:
        if GUILD_ID:
            scope = discord.Object(id=GUILD_ID)
            tree.copy_global_to(guild=scope)
            synced = await tree.sync(guild=scope)
            log.info(f"Synced {len(synced)} slash command(s) to guild {GUILD_ID}")

            # Discord merges the global and guild scopes, so anything left registered
            # globally (e.g. from a run before GUILD_ID was set) makes every command
            # appear twice. Clear the global scope whenever a guild scope is in use.
            stale = await tree.fetch_commands()
            if stale:
                tree.clear_commands(guild=None)
                await tree.sync()
                log.info(f"Removed {len(stale)} duplicate global command(s)")
        else:
            synced = await tree.sync()
            log.info(f"Synced {len(synced)} slash command(s) globally "
                     "(may take up to an hour to appear - set GUILD_ID for instant sync)")
    except Exception as e:      # startup boundary: a failed sync must not stop the bot coming up
        logs.log_failure("Could not sync slash commands", e, DISCORD_ERRORS)

    if not prune_old_messages_task.is_running():
        prune_old_messages_task.start()
        log.info(f"Auto-prune task started (prunes messages older than {DB_PRUNE_DAYS} days, every 24h)")

    if not snapshot_queues_task.is_running():
        snapshot_queues_task.start()
        log.info(f"Queue snapshots every {SNAPSHOT_INTERVAL}s")

    if not voice_watch_task.is_running():
        voice_watch_task.start()

    # Register the persistent player buttons so they keep working across restarts
    bot.add_view(PlayerControls())
    log.info("Player controls registered")

    # Load the opus encoder up front so the first track doesn't stall while it loads
    if not discord.opus.is_loaded():
        try:
            discord.opus._load_default()
            log.info("Opus encoder loaded")
        except Exception as e:  # startup, optional: the first track just loads it later
            logs.log_failure("Could not preload opus", e, DISCORD_ERRORS, logging.WARNING)

    # Warm the model in the background so the first real message doesn't pay the load cost.
    # Backgrounded rather than awaited: it takes a few seconds, and nothing else here needs
    # to wait for it.
    model_manager.start_startup_check()

    # Same for Amy's voice: load once, in the background, on its own thread. on_ready fires
    # again after a reconnect; start() does nothing if it's already loading or loaded.
    if speaker is not None and speaker.state == "off":
        music.spawn(speaker.start())

    # Clean up voice channels Amy created before a restart
    try:
        removed = await voice.sweep_orphan_channels(bot, db, voice_manager)
        if removed:
            log.info(f"Cleaned up {removed} orphaned voice channel(s) from a previous run")
    except Exception as e:      # startup boundary: the rest of on_ready must still run
        logs.log_failure("Orphan voice channel sweep failed", e, DISCORD_ERRORS, logging.WARNING)

    # Put back any queue that was playing when Amy last stopped. Done after the orphan
    # sweep so a channel she created and is about to delete isn't rejoined. Guarded to run
    # once per process: on_ready fires again after a failed RESUME.
    await restore_saved_queues()

@bot.event
async def on_connect() -> None:
    log.info("Bot connected to Discord")

@bot.event
async def on_disconnect() -> None:
    voice.gateway.lost()
    log.warning("Bot disconnected from Discord, attempting to reconnect...")


@bot.event
async def on_resumed() -> None:
    voice.gateway.back()
    log.info("Bot reconnected to Discord")


last_processed_id: Union[int, None] = None


def _replied_to_author_id(msg: discord.Message) -> Optional[int]:
    """Author of the message this one replies to, from what Discord already sent (no API fetch)."""
    ref = msg.reference
    if ref is None:
        return None
    target = ref.resolved if isinstance(ref.resolved, discord.Message) else ref.cached_message
    return target.author.id if target is not None else None


def _people_note(msg: discord.Message) -> str:
    """
    Status note for the people tagged in the TEXT of `msg` (raw_mentions, so a reply-ping doesn't
    count; not Amy herself; each once); "" when there are none. Status and voice come only from the
    guild's cache: a mention payload's Member carries no presence and would read "offline", so
    that case is "status unknown" and the payload only lends its name. A voice channel the asker
    can't view is not named.
    """
    my_id = bot.user.id if bot.user else 0
    guild = msg.guild
    asker = msg.author if isinstance(msg.author, discord.Member) else (
        guild.get_member(msg.author.id) if guild else None)
    payload = {u.id: u for u in msg.mentions}
    people = []
    for uid in dict.fromkeys(msg.raw_mentions):         # in order, once each
        if uid == my_id:
            continue
        m = guild.get_member(uid) if guild else None
        who = m or payload.get(uid)
        if who is None:
            continue
        if m is None:                                   # DM or uncached: no presence data
            people.append((who.display_name, None, None, who.bot))
            continue
        state = getattr(m, "voice", None)
        chan = getattr(state, "channel", None) if state else None
        voice_name: Optional[str] = None
        if chan is not None:
            can_view = asker is not None and chan.permissions_for(asker).view_channel
            voice_name = chan.name if can_view else ""
        people.append((m.display_name, str(m.status), voice_name, m.bot))
    return llm.people_note(people)


def _addressed_text(msg: discord.Message) -> Optional[str]:
    """The cleaned text for the model when `msg` is meant for Amy, else None (not addressed)."""
    my_id = bot.user.id if bot.user else 0
    guild = msg.guild
    role = guild.self_role if guild else None
    my_role_id = role.id if role else None
    user_ids = set(msg.raw_mentions) | {u.id for u in msg.mentions}
    if not llm.is_addressed(guild is None, user_ids, msg.raw_role_mentions,
                            _replied_to_author_id(msg), my_id, my_role_id):
        return None

    def user_name(uid: int) -> Optional[str]:
        m = (guild.get_member(uid) if guild else None) or discord.utils.get(msg.mentions, id=uid)
        return m.display_name if m else None

    def role_name(rid: int) -> Optional[str]:
        r = guild.get_role(rid) if guild else None
        return r.name if r else None

    def channel_name(cid: int) -> Optional[str]:
        # get_channel misses threads; bot.get_channel covers other servers' channels
        c = (guild.get_channel_or_thread(cid) if guild else None) or bot.get_channel(cid)
        return getattr(c, "name", None)

    return llm.chat_text(msg.content, my_id, my_role_id, user_name, role_name, channel_name)


@bot.event
async def on_message(msg: discord.Message) -> None:
    """Process messages from users - execute commands or send to chat."""
    global last_processed_id

    if msg.id == last_processed_id:
        return
    last_processed_id = msg.id

    log.debug(f"Message received from {msg.author}: {msg.content}")

    if msg.author == bot.user:
        log.debug("Ignoring bot's own message")
        return

    if not llm.should_chat(msg.is_system(), msg.author.bot, msg.content):
        log.debug("Ignoring a system, bot or text-less message")
        return

    try:
        # Only talk when spoken to: a tag, a reply to her, or a DM. Before the rate limit, so a
        # message for someone else costs nothing. Inside the try so a bug here is logged and
        # answered with "Sorry..." like any other (an ordinary unaddressed message never errors).
        text = _addressed_text(msg)
        if text is None:
            log.debug("Ignoring a message not addressed to Amy")
            return
        if not text:
            log.debug("Ignoring a bare tag (nothing left after removing the mention)")
            return

        server_id = msg.guild.id if msg.guild else "DM"
        channel_id = msg.channel.id
        log.debug(f"Server ID: {server_id}, Channel ID: {channel_id}")

        # Commands are slash commands now and arrive as interactions, not messages.
        # Anything reaching here is conversation.
        if not bot_enabled:
            log.debug("Bot is disabled, ignoring chat message")
            return

        if not is_admin(msg):
            allowed, reset_in = check_rate_limit(msg.author.id)
            if not allowed:
                minutes = reset_in // 60
                seconds = reset_in % 60
                await msg.reply(
                    f"⏳ You've reached the limit of {RATE_LIMIT_MAX} messages per hour. "
                    f"Try again in {minutes}m {seconds}s."
                )
                return

        log.debug("Processing as streaming chat...")
        thinking_msg = await msg.reply("⏳ Thinking...")
        # Per-turn notes ride on the model's copy of this message only (never stored): the
        # tagged members' status, and the reply language - Vietnamese for a Vietnamese question,
        # English for an English one right after a Vietnamese reply (the model copies that reply).
        prev = llm.last_reply(db.get_messages(server_id, channel_id, limit=4))
        notes = llm.turn_notes(_people_note(msg), llm.reply_language_note(
            speech.is_vietnamese(text), speech.looks_english(text),
            bool(prev) and speech.is_vietnamese(prev)))
        reply = await chat_streaming(text, server_id, channel_id, thinking_msg,
                                     people_note=notes)
        # Spoken too, but only to someone in the call with her (D4) - and in the
        # background: the paraphrase and synthesis take seconds and the text is already out.
        if reply and msg.guild is not None and in_call_with_amy(msg.guild, msg.author.id):
            music.spawn(speak_reply(msg.guild, reply))
        log.debug("Streaming response complete")

    except Exception as e:
        log.exception(f"Error processing message: {e}")
        try:
            await msg.reply("Sorry, I encountered an unexpected error. Please try again.")
        except DISCORD_ERRORS:
            log.error("Failed to send error message to Discord")

@bot.event
async def on_voice_link(guild: discord.Guild, connected: bool, moment: float) -> None:
    player = music_manager.players.get(guild.id)
    if player is not None:
        (player.mark_voice_back if connected else player.mark_voice_lost)(moment)


@bot.event
async def on_voice_returned(guild: discord.Guild) -> None:
    await leave_if_empty(guild)


@bot.event
async def on_voice_kicked(channel: voice.VocalChannel) -> None:
    log.info(f"Amy was disconnected from voice channel: {channel.name}")
    voice_manager.unmark_created(channel.id)


async def leave_once_empty(guild: discord.Guild, channel_id: int) -> Optional[str]:
    while True:
        await asyncio.sleep(voice.EMPTY_DISCONNECT_DELAY)
        async with voice_manager.lock_for(guild.id):
            vc = voice.get_voice_client(guild)
            current = voice.joined_channel(vc)
            if current is None or current.id != channel_id or voice.humans_in(current) > 0:
                return None
            if not voice.is_reconnecting(vc):
                return await voice.leave_voice(
                    guild, voice_manager, on_cleanup=cleanup_guild_music)


@bot.event
async def on_voice_state_update(
    member: discord.Member,
    before: discord.VoiceState,
    after: discord.VoiceState,
) -> None:
    """Leave (and tidy up) once the last human leaves Amy's voice channel."""
    guild = member.guild

    if bot.user and member.id == bot.user.id:
        return

    current = voice.joined_channel(voice.get_voice_client(guild))

    # A human left Amy's channel: an open skip vote may pass with fewer people. Before the
    # empty-channel return below (which recheck_skip_vote also respects: nobody left, no skip).
    if (current is not None and not member.bot and before.channel is not None
            and before.channel.id == current.id and after.channel != before.channel):
        await recheck_skip_vote(guild)
    await leave_if_empty(guild)


async def leave_if_empty(guild: discord.Guild) -> None:
    current = voice.joined_channel(voice.get_voice_client(guild))
    if current is None or voice.humans_in(current) > 0:
        return

    # Grace period, so a quick reconnect doesn't kick Amy out
    channel_id = current.id
    if channel_id in voice_manager.empty_timers:
        return
    voice_manager.empty_timers.add(channel_id)
    try:
        left = await leave_once_empty(guild, channel_id)
    finally:
        voice_manager.empty_timers.discard(channel_id)
    if left:
        log.info(f"Left empty voice channel: {left}")

#--------------------------------------

if __name__ == "__main__":
    try:
        log.info("Starting Amy Chatbot...")
        # log_handler=None: discord.py's records already reach the handlers logs.py set up
        bot.run(discord_token, log_handler=None)
    except KeyboardInterrupt:
        log.info("Bot interrupted by user (Ctrl+C)")
    except Exception as e:
        log.exception(f"Fatal error: {e}")
        exit(1)
