"""
Which Ollama model Amy talks with, and keeping it loaded.

Moved out of Amy_chatbot_V2.py, where it was module-level functions sharing two globals
(`model` and `_warmup_task`). `ModelManager` owns that state now. The decisions themselves -
judging a probe reply, choosing a model at startup - are pure functions in llm.py; this is
the part that talks to Ollama and the settings table.

The rules that shaped this code are in ARCHITECTURE.md under "The model (Ollama)".
"""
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

# What a call to Ollama is EXPECTED to raise: not running or unreachable (httpx/OSError; the
# client turns a refused connect into ConnectionError), or answering 200 with something that
# isn't Ollama (ValueError covers JSONDecodeError and pydantic's ValidationError), or an
# error reply. Anything else (a TypeError, an AttributeError) is a bug and must surface.
OLLAMA_ERRORS = (httpx.HTTPError, OSError, ValueError, ollama.ResponseError)

# Bounds on the /model reasoning probe. Switching models forces Ollama to load the new one,
# so an unbounded probe can take minutes - one measured run sat at 337s. A leaking model
# gives itself away in its first few words, so a short generation is enough - but in "auto"
# mode the reasoning spends the budget first, so 48 tokens read as an empty failure.
PROBE_MAX_TOKENS: int = 256
PROBE_TIMEOUT: float = 60.0
# Long enough that the second probe attempt reuses the loaded model, short enough that a
# rejected candidate does not sit in VRAM.
PROBE_KEEP_ALIVE: str = "2m"
# A spoken paraphrase is one or two sentences; this caps a model that rambles.
PARAPHRASE_MAX_TOKENS: int = 120


# How long /model waits for the background warm-up before it stops watching and says so. The
# warm-up itself is never cancelled (shielded): this only bounds the progress message.
WARM_WAIT_TIMEOUT: float = 600.0

# A deferred interaction's token is good for 15 minutes; stop editing a little before that.
INTERACTION_TOKEN_LIFE: float = 14 * 60.0

WARMING_LINE ="⏳ Warming up..."
WARM_FAILED_LINE = "⚠️ Couldn't preload it; the first reply will be slower"
WARM_SUPERSEDED_LINE = "ℹ️ Another model was chosen meanwhile."
WARM_TIMEOUT_LINE = "⚠️ Still loading in the background; the first reply may be slower"

# Reports one stage of a /model switch (a message to show); see ModelManager.switch.
ProgressCallback = Callable[[str], Awaitable[None]]


def switch_progress_text(stage: str, name: str, previous: Optional[str] = None) -> str:
    """
    The /model progress message for `stage` ("switching" or "loading").

    "switching" names the model being released, unless there is none or it is the same one.
    """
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
    """The closing line of a /model switch once the warm-up has finished."""
    if ok:
        return f"✅ Ready (loaded in {seconds:.1f}s)"
    return WARM_FAILED_LINE


def wait_budget(token_age: float, cap: float = WARM_WAIT_TIMEOUT,
                token_life: float = INTERACTION_TOKEN_LIFE) -> float:
    """
    Seconds /model may still wait for the warm-up: `cap`, but never past the interaction
    token's life (`token_age` seconds already used), and never below 0.
    """
    return max(0.0, min(cap, token_life - token_age))


def set_model_residency(name: str, keep_alive: Union[str, int]) -> None:
    """
    Load `name` and hold it for `keep_alive`, or unload it at once with keep_alive=0.
    Blocking - run in a thread.

    An empty message list is Ollama's way of asking for exactly this and nothing else: it
    returns done=True with zero characters generated. The one place both preloading and
    releasing a model go through.
    """
    ollama.chat(model=name, messages=[], keep_alive=keep_alive)


class ModelManager:
    """The active model, its per-model reasoning mode, and its warm-up."""

    def __init__(self, db: ConversationDB, default: str, think_default: str,
                 keep_alive: str) -> None:
        self.db = db
        self.default = default              # OLLAMA_MODEL, or the built-in default
        self.think_default = think_default  # OLLAMA_THINK
        self.keep_alive = keep_alive        # OLLAMA_KEEP_ALIVE
        # Restored from settings so a /model survives a restart. Verified against Ollama at
        # startup (verify_restored), because checking it needs a network call.
        self.current: str = db.get_setting("model") or default
        # Held so the warm-up task isn't garbage collected mid-flight
        self.warmup_task: Optional[asyncio.Task] = None
        # How long the last finished warm-up took (what /model shows as "loaded in N.Ns")
        self.last_warm_seconds: float = 0.0

    def think_mode_for(self, model_name: str) -> str:
        """
        The reasoning mode to use with `model_name`.

        Per-model, because the correct setting is not the same for every model: think=False
        suits qwen3.5:2b but makes qwen3:4b write its reasoning into the reply. /model records
        what it found for each one; anything unrecorded falls back to the configured default.
        """
        return normalise_think_mode(
            self.db.get_setting(f"think_mode:{model_name}"), fallback=self.think_default)

    async def probe_think_mode(self, model_name: str) -> Optional[str]:
        """
        Work out which reasoning mode keeps `model_name`'s replies clean.

        Tries the configured default first, then "auto". Returns the winning mode, or None if
        neither worked or Ollama could not be reached - the caller then leaves the per-model
        setting alone rather than recording a guess.
        """
        probe = [{"role": "user", "content": "What is 2 + 2? Answer in one short sentence."}]

        def ask(mode: str) -> Tuple[str, str]:
            # num_predict keeps this cheap: only the opening words are needed to tell an
            # answer from a model narrating its own reasoning, and a leaking model would
            # otherwise run to thousands of tokens. A short keep_alive, not the usual one:
            # long enough that the second attempt doesn't reload the model, short enough that
            # a rejected candidate isn't squatting in VRAM for half an hour.
            reply = ollama.chat(model=model_name, messages=probe,
                                think=think_value(mode), keep_alive=PROBE_KEEP_ALIVE,
                                options={"num_predict": PROBE_MAX_TOKENS})
            message = reply["message"]
            return ((message.get("content") or "").strip(),
                    (message.get("thinking") or "").strip())

        loop = asyncio.get_running_loop()
        # Each mode once: with the default already "auto" this used to probe "auto" twice,
        # spending up to a second full timeout on a model that had just failed it.
        for mode in dict.fromkeys((self.think_default, "auto")):
            try:
                content, thinking = await asyncio.wait_for(
                    loop.run_in_executor(None, ask, mode), timeout=PROBE_TIMEOUT)
            except asyncio.TimeoutError:
                log.warning(f"Probing {model_name} in '{mode}' mode timed out "
                            f"after {PROBE_TIMEOUT}s")
                return None
            except OLLAMA_ERRORS + (KeyError, AttributeError, TypeError) as e:
                # A malformed reply shape (KeyError/AttributeError/TypeError from ask) also
                # means "unverified": switch() must still finish after releasing the old
                # model. Those get a traceback; Ollama's own failures one line.
                logs.log_failure(f"Could not probe {model_name} in '{mode}' mode", e,
                                 OLLAMA_ERRORS, level=logging.WARNING, logger=log)
                return None

            if judge_probe_reply(content, thinking):
                return mode
            log.info(f"{model_name} gave no usable reply in '{mode}' mode")
        return None

    async def _report(self, progress: Optional[ProgressCallback], text: str) -> None:
        """Show one progress stage. Never raises: a lost progress edit must not stop a switch."""
        if progress is None:
            return
        try:
            await progress(text)
        except Exception as e:      # boundary: progress is cosmetic, the switch must finish
            logs.log_failure("Could not show /model progress", e, (),
                             level=logging.WARNING, logger=log)

    async def switch(self, name: str, progress: Optional[ProgressCallback] = None) -> str:
        """
        Show the active Ollama model, or switch to another installed one (/model).

        `progress`, if given, is awaited with a message at each slow stage of an actual switch
        (installed -> releasing the old model, then loading the new one). The no-name and
        refusal answers never call it. The returned text is the final answer; the warm-up
        then runs on in the background (see wait_ready).
        """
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

        # Release the outgoing model FIRST. The keep-alive would otherwise hold it for half
        # an hour after nothing can use it, and the replacement then has to load alongside
        # it - on an 8GB GPU that leaves ~300MB free, and one measured switch took 337s.
        # Freeing first: 14s.
        previous = self.current
        await self._report(progress, switch_progress_text("switching", name, previous))
        if previous and previous != name:
            try:
                await loop.run_in_executor(None, set_model_residency, previous, 0)
                log.info(f"Released {previous} from memory")
            except OLLAMA_ERRORS as e:
                log.warning(f"Could not release {previous}: {e}")

        # Establish how this model handles reasoning before committing to it. Without this,
        # switching to a model that ignores think=False silently fills Discord with the
        # model's internal monologue, several times slower, and nothing says why.
        # This is the slow part (the probe makes Ollama load the model), so say so first.
        await self._report(progress, switch_progress_text("loading", name))
        working = await self.probe_think_mode(name)

        self.current = name
        self.db.set_setting("model", name)                    # survives a restart
        if working:
            self.db.set_setting(f"think_mode:{name}", working)
        log.info(f"Model switched to {name} (reasoning: {working or 'unverified'})")

        # Load the new one properly now, so the first real message doesn't pay for it.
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
        """
        After switch(): wait for the warm-up it started and return the line to close the
        /model message with ("Ready (loaded in N.Ns)" or why not). Never raises.

        `task` is the warm-up switch() created: the caller reads `warmup_task` right after
        switch() returns (before any await) and passes it, so a /model that runs while the
        caller is busy editing cannot swap it. If another switch (or the startup check)
        replaced the task or the active model meanwhile, this one's result would describe the
        wrong model, so it says that instead. The wait is bounded and shielded: giving up
        never cancels the load itself.
        """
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
        """Load `name` and keep it resident for the keep-alive window. Blocking."""
        set_model_residency(name, self.keep_alive)

    async def warm(self, name: Optional[str] = None) -> bool:
        """
        Take the model load off the first real message. Returns whether it loaded.

        The keep-alive holds the model between conversations, but a restart always starts
        cold, and that first reply pays ~4.3s before a single character appears. Doing it
        here moves the wait to startup, where nobody is watching a "Thinking..." message.

        A plain preload: it never changes which model is active. It used to double as the
        startup check, so /model - which re-runs it - could have a fresh choice reverted by
        a load that merely failed. Failures are logged and swallowed: Ollama being slow or
        absent must not stop the bot, and the first chat loads the model itself if need be.
        """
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
        """
        Startup only: warm the model restored from settings, and fall back if it's gone.

        A model saved by /model can be uninstalled between runs, and every reply would then
        fail. But the fallback is deliberately narrow (see llm.startup_model_choice) and lives
        in memory only - the saved setting is left alone, so reinstalling the model, or simply
        starting once Ollama is up, brings the admin's choice back.
        """
        saved = self.current
        loaded = await self.warm(saved)
        if loaded or saved == self.default:
            return

        try:
            listing = await asyncio.get_running_loop().run_in_executor(None, ollama.list)
            installed: Optional[List[str]] = extract_model_names(listing)
        except OLLAMA_ERRORS:
            installed = None                      # can't tell - so don't conclude anything

        chosen = startup_model_choice(saved, self.default, loaded, installed)
        if chosen == saved:
            reason = "Ollama isn't reachable yet" if installed is None else "it's installed"
            log.warning(f"Couldn't load saved model '{saved}' right now; keeping it "
                        f"because {reason}. The first reply will load it.")
            return
        if self.current != saved:
            return                                  # an admin ran /model meanwhile - theirs wins
        log.warning(f"Saved model '{saved}' is no longer installed; using '{chosen}' for this "
                    f"run. The saved choice is kept, so reinstalling '{saved}' brings it back.")
        self.current = chosen
        await self.warm(chosen)

    async def paraphrase(self, system: str, text: str, timeout: float,
                         max_tokens: int = PARAPHRASE_MAX_TOKENS) -> Optional[str]:
        """
        Ask the active model to rewrite `text` (e.g. for speaking aloud). Returns its content,
        or None if it took longer than `timeout`, failed, or said nothing. Never raises.

        Uses the model's own reasoning mode and the normal keep-alive, so it's the same warm
        model the chat uses - no second model loads.
        """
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
        """Background verify_restored, once - on_ready can fire again after a failed RESUME."""
        if self.warmup_task is None or self.warmup_task.done():
            self.warmup_task = asyncio.create_task(self.verify_restored())
