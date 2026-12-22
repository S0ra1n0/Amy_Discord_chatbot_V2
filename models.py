import asyncio
import logging
import time
from typing import Awaitable, Callable, List, Optional, Tuple, Union

import httpx
import ollama

import logs
from database import ConversationDB
from llm import (extract_model_names, judge_probe_reply, normalise_think_mode,
                 startup_model_choice, think_value)

log = logging.getLogger("amy.models")

OLLAMA_ERRORS = (httpx.HTTPError, OSError, ValueError, ollama.ResponseError)

PROBE_MAX_TOKENS: int = 256
PROBE_TIMEOUT: float = 60.0
PROBE_KEEP_ALIVE: str = "2m"
PARAPHRASE_MAX_TOKENS: int = 120

WARM_WAIT_TIMEOUT: float = 600.0
INTERACTION_TOKEN_LIFE: float = 14 * 60.0

WARMING_LINE ="⏳ Warming up..."
WARM_FAILED_LINE = "⚠️ Couldn't preload it; the first reply will be slower"
WARM_SUPERSEDED_LINE = "ℹ️ Another model was chosen meanwhile."
WARM_TIMEOUT_LINE = "⚠️ Still loading in the background; the first reply may be slower"

ProgressCallback = Callable[[str], Awaitable[None]]


def switch_progress_text(stage: str, name: str, previous: Optional[str] = None) -> str:
    if stage == "switching":
        text = f"\U0001F9E0 Switching to `{name}`..."
        if previous and previous != name:
            text += f" releasing `{previous}`"
        return text
    if stage == "loading":
        return (f"⏳ Loading `{name}` into memory... "
                f"(this can take a while on a big model)")
    raise ValueError(f"unknown switch stage: {stage!r}")


def ready_line(ok: bool, seconds: float) -> str:
    if ok:
        return f"✅ Ready (loaded in {seconds:.1f}s)"
    return WARM_FAILED_LINE


def wait_budget(token_age: float, cap: float = WARM_WAIT_TIMEOUT,
                token_life: float = INTERACTION_TOKEN_LIFE) -> float:
    return max(0.0, min(cap, token_life - token_age))


def set_model_residency(name: str, keep_alive: Union[str, int]) -> None:
    ollama.chat(model=name, messages=[], keep_alive=keep_alive)


class ModelManager:
    def __init__(self, db: ConversationDB, default: str, think_default: str,
                 keep_alive: Union[str, int]) -> None:
        self.db = db
        self.default = default
        self.think_default = think_default
        self.keep_alive = keep_alive
        self.current: str = db.get_setting("model") or default
        self.warmup_task: Optional[asyncio.Task] = None
        self.last_warm_seconds: float = 0.0

    def think_mode_for(self, model_name: str) -> str:
        return normalise_think_mode(
            self.db.get_setting(f"think_mode:{model_name}"), fallback=self.think_default)

    async def probe_think_mode(self, model_name: str) -> Optional[str]:
        probe = [{"role": "user", "content": "What is 2 + 2? Answer in one short sentence."}]

        def ask(mode: str) -> Tuple[str, str]:
            reply = ollama.chat(model=model_name, messages=probe,
                                think=think_value(mode), keep_alive=PROBE_KEEP_ALIVE,
                                options={"num_predict": PROBE_MAX_TOKENS})
            message = reply["message"]
            return ((message.get("content") or "").strip(),
                    (message.get("thinking") or "").strip())

        loop = asyncio.get_running_loop()
        for mode in dict.fromkeys((self.think_default, "auto")):
            try:
                content, thinking = await asyncio.wait_for(
                    loop.run_in_executor(None, ask, mode), timeout=PROBE_TIMEOUT)
            except asyncio.TimeoutError:
                log.warning(f"Probing {model_name} in '{mode}' mode timed out "
                            f"after {PROBE_TIMEOUT}s")
                return None
            except OLLAMA_ERRORS + (KeyError, AttributeError, TypeError) as e:
                logs.log_failure(f"Could not probe {model_name} in '{mode}' mode", e,
                                 OLLAMA_ERRORS, level=logging.WARNING, logger=log)
                return None

            if judge_probe_reply(content, thinking):
                return mode
            log.info(f"{model_name} gave no usable reply in '{mode}' mode")
        return None

    async def _report(self, progress: Optional[ProgressCallback], text: str) -> None:
        if progress is None:
            return
        try:
            await progress(text)
        except Exception as e:      # boundary: progress is cosmetic, the switch must finish
            logs.log_failure("Could not show /model progress", e, (),
                             level=logging.WARNING, logger=log)

    async def switch(self, name: str, progress: Optional[ProgressCallback] = None) -> str:
        if not name:
            return (f"\U0001F9E0 Current model: `{self.current}` "
                    f"(reasoning: {self.think_mode_for(self.current)})\nPass a name to switch.")

        loop = asyncio.get_running_loop()
        try:
            available = await loop.run_in_executor(None, ollama.list)
        except OLLAMA_ERRORS as e:
            return f"\U0001F6AB Could not reach Ollama to verify the model: {e}"

        model_names = extract_model_names(available)
        if name not in model_names:
            names_list = ", ".join(f"`{n}`" for n in model_names) or "none installed"
            return f"\U0001F6AB Model `{name}` not found. Installed models: {names_list}"

        previous = self.current
        await self._report(progress, switch_progress_text("switching", name, previous))
        if previous and previous != name:
            try:
                await loop.run_in_executor(None, set_model_residency, previous, 0)
                log.info(f"Released {previous} from memory")
            except OLLAMA_ERRORS as e:
                log.warning(f"Could not release {previous}: {e}")

        await self._report(progress, switch_progress_text("loading", name))
        working = await self.probe_think_mode(name)

        self.current = name
        self.db.set_setting("model", name)
        if working:
            self.db.set_setting(f"think_mode:{name}", working)
        log.info(f"Model switched to {name} (reasoning: {working or 'unverified'})")

        self.warmup_task = asyncio.create_task(self.warm(name))

        note = ""
        if working is None:
            note = ("\n⚠️ I couldn't confirm how it handles reasoning. If replies come out "
                    "rambling or very slow, switch back.")
        elif working != self.think_default:
            note = (f"\nℹ️ This one needs `{working}` reasoning mode rather than the usual "
                    f"`{self.think_default}`, so I've set that for it.")
        return f"\U0001F9E0 Model switched to `{name}`{note}"

    async def wait_ready(self, name: str, task: Optional[asyncio.Task] = None,
                         timeout: float = WARM_WAIT_TIMEOUT) -> str:
        task = task or self.warmup_task
        if task is None:
            return WARM_FAILED_LINE
        try:
            ok = await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        except asyncio.TimeoutError:
            return WARM_TIMEOUT_LINE
        except Exception as e:      # boundary: only a closing line, warm() itself swallows errors
            logs.log_failure(f"Warm-up of '{name}' ended badly", e, (),
                             level=logging.WARNING, logger=log)
            return WARM_FAILED_LINE
        if self.current != name or self.warmup_task is not task:
            return WARM_SUPERSEDED_LINE
        return ready_line(bool(ok), self.last_warm_seconds)

    def preload(self, name: str) -> None:
        set_model_residency(name, self.keep_alive)

    async def warm(self, name: Optional[str] = None) -> bool:
        target = name or self.current
        started = time.monotonic()
        try:
            await asyncio.get_running_loop().run_in_executor(None, self.preload, target)
        except Exception as e:      # boundary: a failed warm-up must never stop the bot
            logs.log_failure(f"Could not warm '{target}', the first reply will be slower", e,
                             OLLAMA_ERRORS + (asyncio.TimeoutError,), level=logging.WARNING, logger=log)
            return False
        self.last_warm_seconds = time.monotonic() - started
        log.info(f"Model '{target}' warmed in {self.last_warm_seconds:.1f}s "
                 f"(stays loaded for {self.keep_alive})")
        return True

    async def verify_restored(self) -> None:
        saved = self.current
        loaded = await self.warm(saved)
        if loaded or saved == self.default:
            return

        try:
            listing = await asyncio.get_running_loop().run_in_executor(None, ollama.list)
            installed: Optional[List[str]] = extract_model_names(listing)
        except OLLAMA_ERRORS:
            installed = None

        chosen = startup_model_choice(saved, self.default, loaded, installed)
        if chosen == saved:
            reason = "Ollama isn't reachable yet" if installed is None else "it's installed"
            log.warning(f"Couldn't load saved model '{saved}' right now; keeping it "
                        f"because {reason}. The first reply will load it.")
            return
        if self.current != saved:
            return
        log.warning(f"Saved model '{saved}' is no longer installed; using '{chosen}' for this "
                    f"run. The saved choice is kept, so reinstalling '{saved}' brings it back.")
        self.current = chosen
        await self.warm(chosen)

    async def paraphrase(self, system: str, text: str, timeout: float,
                         max_tokens: int = PARAPHRASE_MAX_TOKENS) -> Optional[str]:
        name = self.current

        def ask() -> str:
            reply = ollama.chat(model=name,
                                messages=[{"role": "system", "content": system},
                                          {"role": "user", "content": text}],
                                think=think_value(self.think_mode_for(name)),
                                keep_alive=self.keep_alive,
                                options={"num_predict": max_tokens})
            return (reply["message"].get("content") or "").strip()

        try:
            content = await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(None, ask), timeout=timeout)
        except asyncio.TimeoutError:
            log.info(f"Paraphrase took longer than {timeout}s; using the fallback")
            return None
        except Exception as e:      # boundary: a spoken paraphrase is optional, the caller has a fallback
            logs.log_failure("Paraphrase failed, using the fallback", e, OLLAMA_ERRORS,
                             level=logging.WARNING, logger=log)
            return None
        return content or None

    def start_startup_check(self) -> None:
        if self.warmup_task is None or self.warmup_task.done():
            self.warmup_task = asyncio.create_task(self.verify_restored())
