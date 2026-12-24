import collections
import logging
import threading
import time
import warnings
from typing import Callable, Deque, List, Optional

import discord

from logs import log_failure

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    # audioop is gone in Python 3.13 (https://peps.python.org/pep-0594/); use audioop-lts there
    import audioop

log = logging.getLogger("amy.mixer")

# discord.py: a PCM frame is 20 ms of 48 kHz 16-bit stereo
FRAME_BYTES = 3840
SILENCE = b"\x00" * FRAME_BYTES
DEFAULT_DUCK = 0.55
RAMP_FRAMES = 10
MAX_QUEUED_SECONDS = 30
SLOW_READ_MS = 40
MAX_SLOW_LOGS = 5


class SpeechQueue:
    def __init__(self, max_seconds: float = MAX_QUEUED_SECONDS) -> None:
        self._sentences: Deque[Deque[bytes]] = collections.deque()
        self._lock = threading.Lock()
        self._max_frames = int(max_seconds * 50)
        self.generation = 0

    def add(self, frames: List[bytes]) -> int:
        if not frames:
            return 0
        dropped = 0
        with self._lock:
            self._sentences.append(collections.deque(frames))
            while len(self._sentences) > 1 and self._frame_count() > self._max_frames:
                self._sentences.popleft()
                dropped += 1
        return dropped

    def pop_frame(self) -> Optional[bytes]:
        with self._lock:
            while self._sentences:
                sentence = self._sentences[0]
                if sentence:
                    return sentence.popleft()
                self._sentences.popleft()
            return None

    def clear(self) -> None:
        with self._lock:
            self._sentences.clear()
            self.generation += 1

    def seconds(self) -> float:
        with self._lock:
            return self._frame_count() / 50

    def _frame_count(self) -> int:
        return sum(len(s) for s in self._sentences)

    def __bool__(self) -> bool:
        with self._lock:
            return any(self._sentences)


class Mixer(discord.AudioSource):
    def __init__(self, music: Optional[discord.AudioSource], speech: SpeechQueue,
                 duck: float = DEFAULT_DUCK,
                 on_hold_done: Optional[Callable[[], None]] = None) -> None:
        self.music = music
        self.speech = speech
        self.duck = duck
        self.on_hold_done = on_hold_done
        self.hold_music = False
        self._hold_done_sent = False
        self._music_done = music is None
        self._decoder: Optional[discord.opus.Decoder] = None
        self._pcm = bytearray()
        self._gain = 1.0
        self._opus_out = music is not None and music.is_opus()
        self._frame = 0
        self._slow_logged = 0
        self._failed = False

    def hold(self) -> None:
        self._hold_done_sent = False
        self.hold_music = True

    # discord.py's AudioPlayer calls is_opus() after every read() to decide whether to encode
    def is_opus(self) -> bool:
        return self._opus_out

    def read(self) -> bytes:
        started = time.perf_counter()
        try:
            if self.hold_music:
                return self._held_frame()
            if self._failed:
                return self._plain_music()
            return self._read()
        except Exception as e:      # boundary: discord.py ends the track on any exception
            if not self._failed:
                log_failure("Speech mixing failed, playing this song unmixed", e, (),
                            level=logging.WARNING, logger=log)
            self._failed = True
            if self.hold_music:
                self._opus_out = False
                return SILENCE
            try:
                return self._plain_music()
            except Exception as e2:     # boundary: the music source is broken, end the track
                log_failure("The music source failed too, ending the track", e2, (),
                            level=logging.WARNING, logger=log)
                return b""
        finally:
            self._frame += 1
            ms = (time.perf_counter() - started) * 1000
            if ms > SLOW_READ_MS and self._slow_logged < MAX_SLOW_LOGS:
                self._slow_logged += 1
                log.info(f"Slow audio read: {ms:.0f} ms at frame {self._frame}")

    def cleanup(self) -> None:
        if self.music is not None:
            self.music.cleanup()

    def _held_frame(self) -> bytes:
        voice = self.speech.pop_frame()
        self._opus_out = False
        if voice is not None:
            self._hold_done_sent = False
            return voice
        if not self._hold_done_sent and self.on_hold_done is not None:
            self._hold_done_sent = True
            self.on_hold_done()
        return SILENCE

    def _read(self) -> bytes:
        speaking = bool(self.speech)
        self._step_gain(speaking)
        if not speaking and self._gain >= 1.0 and not self._pcm:
            return self._plain_music()

        self._opus_out = False
        music_pcm = self._music_frame()
        voice = self.speech.pop_frame() if speaking else None
        if music_pcm and self._gain < 1.0:
            music_pcm = audioop.mul(music_pcm, 2, self._gain)
        if music_pcm and voice:
            # audioop.add clips at the 16-bit limits, it never wraps
            return audioop.add(music_pcm, voice, 2)
        return music_pcm or voice or b""

    def _plain_music(self) -> bytes:
        if self._music_done or self.music is None:
            self._opus_out = False
            return b""
        data = self.music.read()
        if not data:
            self._music_done = True
        self._opus_out = self.music.is_opus()
        return data

    def _music_frame(self) -> bytes:
        while len(self._pcm) < FRAME_BYTES and not self._music_done and self.music is not None:
            packet = self.music.read()
            if not packet:
                self._music_done = True
                break
            if self.music.is_opus():
                if self._decoder is None:
                    self._decoder = discord.opus.Decoder()
                try:
                    self._pcm += self._decoder.decode(packet, fec=False)
                except discord.opus.OpusError:
                    continue
            else:
                self._pcm += packet
        if not self._pcm:
            return b""
        if len(self._pcm) < FRAME_BYTES:
            self._pcm += b"\x00" * (FRAME_BYTES - len(self._pcm))
        frame = bytes(self._pcm[:FRAME_BYTES])
        del self._pcm[:FRAME_BYTES]
        return frame

    def _step_gain(self, speaking: bool) -> None:
        target = self.duck if speaking else 1.0
        step = (1.0 - self.duck) / RAMP_FRAMES if self.duck < 1.0 else 1.0
        if self._gain > target:
            self._gain = max(target, self._gain - step)
        elif self._gain < target:
            self._gain = min(target, self._gain + step)


def mixer_of(voice_client: Optional[discord.VoiceClient]) -> Optional[Mixer]:
    source = getattr(voice_client, "source", None) if voice_client is not None else None
    return source if isinstance(source, Mixer) else None


def music_source(voice_client: Optional[discord.VoiceClient]) -> Optional[discord.AudioSource]:
    mixer = mixer_of(voice_client)
    if mixer is not None:
        return mixer.music
    return getattr(voice_client, "source", None) if voice_client is not None else None


def music_paused(voice_client: Optional[discord.VoiceClient]) -> bool:
    if voice_client is None:
        return False
    mixer = mixer_of(voice_client)
    return voice_client.is_paused() or (mixer is not None and mixer.hold_music)
