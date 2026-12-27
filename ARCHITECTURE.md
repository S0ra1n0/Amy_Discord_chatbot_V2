# Architecture

How Amy is put together, and the rules the code depends on. Most rules here are here because
breaking one caused a real bug, so each comes with the reason. [README.md](README.md) covers
setup and usage; [tests/README.md](tests/README.md) covers the test suites and which bugs each
one guards against.

**Changing something in this list?** Update the rule here in the same commit.

## Modules

| Module | Role | Imports |
|---|---|---|
| `Amy_chatbot_V2.py` | Discord client, slash commands, event handlers, the glue between modules | everything |
| `music.py` | Track resolution (yt-dlp), queue, `GuildPlayer`, playback and seeking | discord, yt-dlp |
| `voice.py` | Voice connections and the join/restore decision tables | discord |
| `ui.py` | Embeds, progress bar, the `Reply` wrapper | discord |
| `websearch.py` | DuckDuckGo search, page fetching, the `web_search` tool definition | httpx |
| `lyrics.py` | `/lyrics`: title to search terms, choosing a LRCLIB record, timestamp stripping, paging, the one LRCLIB request | httpx |
| `access.py` | Who may do what with the music: the `Level` enum, `access_level`, the one `ACTIONS` table, `allowed`, `skip_decision`, `votes_needed` and `tally_votes` | **nothing external** |
| `markup.py` | `escape_markdown`: makes stranger-controlled text (titles, lyrics) render literally in Discord | **nothing external** |
| `llm.py` | Reasoning modes, leak detection, probe judging, startup model choice, system prompt, the decisions of a streamed chat reply (overflow, live/final text, empty-answer reason, tool round), whether a message is chat at all (`should_chat`) and whether it is addressed to Amy (`is_addressed`), the text the model sees (`chat_text`), the per-turn note on tagged members' status (`people_note`), the per-turn "answer in Vietnamese" / "answer in English" notes (`reply_language_note`, with `last_reply` for Amy's previous reply, joined by `turn_notes`), the streaming thread's hand-off to the event loop (`post_to_loop`) | **nothing external** |
| `config.py` | Parsing settings: a bad value warns and falls back instead of crashing | **nothing external** |
| `models.py` | `ModelManager`: the active model, `/model` switching and probing, warm-up, the startup check | ollama, database, llm |
| `logs.py` | Logging setup: console plus a rotating file, and `log_failure` for boundary catch-alls | **nothing external** |
| `mixer.py` | `SpeechQueue` and `Mixer`: Amy's voice mixed over the music, with ducking and the hold-music mode | discord |
| `voicelines.py` | What Amy says out loud: confirmation phrasings, speakable titles and times, how a chat reply becomes speech, the paraphrase prompt | llm, speech (both pure) |
| `speech.py` | Amy's voice: text clean-up, English check (and `looks_english`, positive evidence for the reply-language note), sentence splitting, voice recipes, audio framing, the swappable engines (Kokoro, Piper; ElevenLabs lives in `elevenlabs_tts.py`) and the `Speaker` | Kokoro/PyTorch **only when loaded**; Piper never (it runs in `piper_worker.py`'s process) |
| `piper_worker.py` | Piper as its own process: loads the voice, answers one JSON line per sentence on stdin with a length-prefixed PCM frame on stdout, exits when stdin closes. Never imported by Amy; started by `PiperEngine` | piper, onnxruntime (its own process); **no Amy module** |
| `elevenlabs_tts.py` | The optional ElevenLabs engine: settings parsing, the request and error classification, the replay cache (`AudioCache`) and `ElevenLabsEngine` with its fallback and cool-downs. Playback only. An HTTPS POST per line, plus one GET of the voice's saved settings at load (only when a setting is chosen), with the standard library, no SDK | speech, config, logs |
| `database.py` | SQLite: history, bot-wide and per-server settings (with a cached flag lookup), voice channels, queue snapshots, schema migrations | sqlite3 |
| `commands_help.py` | `/help` text | — |
| `dashboard.py` | The local web page's server: `start`, `build_app`, who is let in (`refusal`), the response headers, `RecentProblems`. Knows nothing about Amy; the bot passes in what can be read and done. The page is `dashboard.html` | aiohttp, logs |

**New logic goes in a module as a pure helper**, then gets wired into `Amy_chatbot_V2.py`.
That's why the offline suites can cover queue logic, permissions and model decisions with no
Discord connection. `llm.py` must never import Discord or Ollama (`test_llm.py` enforces it).

`ui.py` holds no bot state, so each of its embed builders can be called and asserted offline.

**Decisions that are hard to reach go in a pure function.** `voice.decide_join_action` and
`voice.decide_restore_action` take plain values; the caller resolves the Discord objects. The
whole truth table is then tested offline. Try this before writing "needs manual testing".

## Speech

- **Kokoro and PyTorch are imported only inside `KokoroEngine.load`**, via `importlib`. Importing
  the bot - even with `TTS=on` - must never pull them in: they cost ~9 s and 1.1 GB, CI
  doesn't install them, and pyright there can't resolve them. `test_speech.py` and
  `test_config.py` both check this.
- **The model is pinned and local.** `KOKORO_REVISION` is fetched once by `python speech.py
  download` into `kokoro_model/`; `load` passes local paths and sets `HF_HUB_OFFLINE`.
  Left alone, Kokoro checks Hugging Face on every start and follows the repo's latest files.
- **The spaCy model is checked, never installed.** If `en_core_web_sm` is missing, Kokoro
  runs `pip install` by itself at runtime; `load` refuses first with a clear message.
- **One thread does all speech work.** `Speaker` runs load and every synthesis on a single
  dedicated worker: synthesis takes about a second of CPU and must never block the event
  loop, and Kokoro isn't documented as safe from two threads at once.
- **Sentences are synthesised one at a time**, so she starts speaking after the first.
  `split_sentences` joins a piece shorter than `MIN_SENTENCE_CHARS` to a neighbour so speech
  isn't choppy. Kokoro's and Piper's `load` each end by speaking a throwaway sentence, because the first
  synthesis is slow and is best paid for before a call (as ElevenLabs' fallback, the engine usually
  loads on first need, so there it can still land in one).
- **`clean_for_speech` drops numbers of 15 digits or more**: they are Discord IDs.
- **With `TTS=on`, import only constructs the `Speaker`.** `on_ready` spawns `Speaker.start`, which loads
  the engine on the speech thread, because a cold load takes seconds.
- **A voice failure never stops the bot.** `Speaker.start` catches everything, sets
  `state = "failed"` with the reason in `problem`, and Amy stays text-only.
- **Blends are weighted here**, not by Kokoro: its own `"a,b"` syntax only averages
  equally. `AMY_VOICE` weights are normalised to sum to 1. A voice is a 510 x 256 block of
  numbers (a speaking style per input length), so a blend is their weighted sum.
  `KokoroEngine.set_recipe` swaps it without reloading the model (~0.1s vs ~9s), which is
  what `tools/voicelab.py` uses to render many voices in one run. Only American and British
  voice names (`a*` and `b*`) are accepted, because the pipeline is English. `python speech.py
  download` also fetches `DEFAULT_VOICE` (the live test speaks with it) and the voices of
  `DEFAULT_RECIPE`, whatever else was asked for.
- **Piper is a second, optional engine, and Amy's process never imports `piper` or
  `onnxruntime`.** `TTS_ENGINE` (`kokoro` by default) picks it. `piper-tts` is **GPL-3.0** and
  Amy is MIT, so Piper runs in its own process: `PiperEngine` is only a client that starts
  `piper_worker.py` with `sys.executable`. `PiperEngine.load` checks the voice files and uses
  `importlib.util.find_spec` (never an import) to see the packages are installed; only the
  stand-in worker of the tests skips that check. `test_piper_worker.py` fails if `speech.py`
  imports either name by any spelling, if they appear in `sys.modules` after a load, or if
  `piper_worker.py` imports any Amy module (it must stay a separate program). `piper-tts` lives
  in `requirements-piper.txt`, never in `requirements.txt` or the tests' needs; CI does not
  install it (`test_piper_live.py` SKIPs without it).
- **The worker protocol is two lines.** Request: one JSON line `{"text": ...}` on the worker's
  stdin. Reply: a 4-byte little-endian signed length on stdout, then that many bytes - 16-bit
  mono PCM when it is 0 or more (0 = nothing to say), or, when NEGATIVE, an error frame whose
  bytes are the exception's type name only (the traceback goes to stderr). The first line the
  worker prints is `{"ready": true, "rate": Hz, "threads": n}`. Stdout carries the protocol and
  nothing else: at start-up the worker keeps a private copy of the real stdout
  (`os.dup(1)`), points file descriptor 1 at stderr (`os.dup2(2, 1)`) and `sys.stdout` too, so
  neither a Python print nor a native library writing to fd 1 can corrupt a reply. Logs go to
  stderr, which the client drains in a thread so a chatty worker can never fill the pipe.
  A reply header larger than `PIPER_MAX_FRAME` is a broken worker, rejected at once.
- **The worker gets a clean environment and its stderr stays out of WARNING.** `PiperEngine`
  starts it with `piper_worker_env(os.environ)`: a copy without secret-looking names
  (`DISCORD_TOKEN`, anything with TOKEN, SECRET, PASSW, CREDENTIAL, API_KEY, PRIVATE_KEY).
  The worker's stderr can hold an earlier sentence's traceback (speech is chat content), so a
  restart's WARNING carries only the reason and exit code and the stderr tail goes to DEBUG;
  only a start-up failure (`SpeechUnavailable`, before any text was sent) quotes the tail.
- **A bad worker is replaced once, a bad sentence is skipped.** `PiperEngine._raw` holds one
  lock per conversation. A worker that exits, breaks the pipe, sends nonsense or takes longer
  than `PIPER_REQUEST_TIMEOUT` (a `threading.Timer` watchdog kills it) is killed, restarted
  and the sentence asked again - once; the second failure raises and `Speaker` skips the
  sentence. An error frame is the worker saying "this text failed", not a crash: no restart.
  Restarts log at WARNING without the sentence (chat content is DEBUG at most). A worker that
  doesn't say ready within `PIPER_STARTUP_TIMEOUT`, or exits first, is a `SpeechUnavailable`
  carrying the tail of its stderr.
- **The worker dies with Amy - two layers.** (1) `piper_worker.py` exits when its stdin
  reaches end of file; the pipe closes when Amy's process ends for any reason, even a kill. But
  a worker stuck mid-sentence never looks at stdin, so (2) on Windows `PiperEngine._tie_to_amy`
  puts every worker in a Job Object with kill-on-close (`_KillOnCloseJob`, ctypes) whose only
  handle Amy holds: when her process dies, Windows kills the worker whatever it is doing
  (nested jobs need Windows 8+; if the job can't be made or joined, one WARNING and only layer 1
  remains). Elsewhere the worker polls its parent id (`piper_worker.watch_parent`; never
  `os.kill(pid, 0)` on Windows, which terminates). Small gap: a hard kill in the instant between
  the process starting and being added to the job relies on layer 1. `PiperEngine.close`
  (called by `Speaker.close`, and by an `atexit` hook as a safety net) closes stdin, waits
  `PIPER_CLOSE_WAIT`, then kills and closes the job. After `close` the engine refuses to speak
  rather than silently starting a new worker, and a worker that finishes starting while
  `close()` runs is disposed by `_adopt` (close sets `_closed` first). A `load()` whose warm-up
  fails calls `close()` before re-raising, so it never leaves a worker behind.
- **The Piper voice is pinned and checksummed.** `PIPER_REVISION` plus `PIPER_SHA256`:
  `python speech.py download-piper` fetches `en_GB-cori-medium` into `piper_model/` over plain
  HTTPS, verifies each file, and only then moves it into place - so a half or altered download
  can never be loaded. A download that fails or is stopped while fetching, or fails its checksum, removes its `.part` file.
- **The Piper voice settings were picked by ear.** `DEFAULT_PIPER_LENGTH` (above 1 is slower)
  and `DEFAULT_PIPER_PITCH` (semitones) are the defaults of `PIPER_LENGTH` and `PIPER_PITCH`.
  `PIPER_NOISE_SCALE` and `PIPER_NOISE_W`, how much random variation the model adds to the
  sound and to the rhythm (lower is steadier), have no setting.
- **Piper's CPU use is bounded by `TTS_THREADS`.** `PiperVoice.load` builds its own onnxruntime
  session with every core, so the worker (`piper_worker.load_synth`) builds the session itself
  with `intra_op_num_threads = threads` (passed as `--threads`) and hands it to `PiperVoice`.
- **Piper's polish is an FFmpeg step that may be missing, and speech must survive that.**
  `PiperEngine.load` asks the injected FFmpeg (`music.find_ffmpeg()` passed in by the bot;
  `speech.py` never imports `music.py`) which filters it has. No FFmpeg, no `rubberband` or no
  EQ filters each drop that step with one warning; a failed run returns the unprocessed audio,
  once-warned. A hung one (`PIPER_FFMPEG_TIMEOUT`) also switches the polish off until restart,
  with a warning of its own, so it can't stall every later sentence on the one speech thread.
  The pitch step keeps the formants, so she sounds higher rather than smaller, and uses a short
  window and crisp transients to keep consonants clear. The chain is built by the pure
  `piper_filter_chain` (pitch with rubberband's quality options, then the voice EQ and
  de-esser; `PIPER_SOFT` is the voice-EQ switch, its name kept from an earlier EQ); FFmpeg runs without `shell=True` and without a console window.
- **`piper_text` runs for Piper only**, inside `PiperEngine.synthesize`. It fixes what espeak-ng
  mispronounces in track lists ("feat.", "#3", "2 min", "1:05", and the `PIPER_NAMES`
  respellings). Names are respelt, never given as `[[ ... ]]` raw phonemes: Piper drops the full
  stop after a raw block, and `piper_text` strips every `[` and `]` (stripping pairs in one
  pass let `[]][x][[]` rebuild a block) so chat text can't inject one. `PIPER_NAMES` keys are
  lower case, with accented and plain spellings apart because titles often lose the accents;
  check how espeak reads a new respelling before adding it. The "featuring" rewrite needs a
  capital or digit after "feat."/"ft.", no number right before it, and before it the start of the
  text, a comma, an opening "(", a dash, "&" or a capitalised word.
  "feat." and "ft." are in `split_sentences`' abbreviations so a credit isn't cut in two before
  `piper_text` sees it - including "(feat." / "[ft.", which is why the last word is compared
  with any opening bracket stripped. Known, accepted edges of the "featuring" rewrite: a
  capitalised word before "Feat." ("a Great Feat. Next...") is read as a credit, and lower-case
  artists ("feat. bbno$") or "Song 2 feat. X" are left as "feat". The engine's output is at the voice's own rate (22.05 kHz);
  `to_discord_frames` resamples it like any other.
- **ElevenLabs is a third, optional, online engine, and its audio is PLAYBACK ONLY - never training
  data.** `TTS_ENGINE=elevenlabs` (Kokoro stays the default). ElevenLabs' Prohibited Use Policy
  (section 12) forbids using its output to train or tune any model, so `ElevenLabsEngine` only
  fetches audio and plays it: nothing from it may be written into a dataset or fed to Piper/Kokoro
  tuning, no tool in `tools/` may read `tts_cache/` or import `elevenlabs_tts` (`test_elevenlabs.py`
  checks), and the only thing it writes is the replay cache below. The engine is an HTTPS POST per
  line (`urllib_post`; no SDK, no new dependency), plus one GET of the voice's saved settings at
  load (`fetch_voice_settings`, only when a setting is chosen; it costs no characters), both to the fixed host
  `api.elevenlabs.io` (a constant: no setting of Amy's changes where the key goes), asking for raw
  `pcm_24000` so nothing is decoded, the rate matches Kokoro's and no higher plan tier is needed. The default model,
  `DEFAULT_MODEL`, is Flash v2.5: 0.5 credit per character (half of Multilingual v2) and about 75-100 ms. It sends only Amy's sentence and
  the model id (plus `voice_settings` when some were chosen). The key travels only in the
  `xi-api-key` header; it is never logged, never put in Amy's own exception messages and never shown by the
  engine's `repr` (a refused response logs only the status and ElevenLabs' short error code, a timeout "no answer
  in time", any other text-to-speech request that raises only the exception's type), and `piper_worker_env` strips it
  (`ELEVENLABS_API_KEY` matches the secret-name rule). Redirects are never followed (urllib would
  resend the header). The 15 s limit covers the whole call, including the DNS lookup, which has no timeout of its own: `urllib_post` runs the
  request on a helper thread it stops waiting for (`run_with_deadline`, shared with
  `fetch_voice_settings`); each socket operation there may use the whole
  limit, because the endpoint sends its headers only once the entire sentence is generated. While the audio
  arrives the thread also checks the deadline itself (`read1` takes what has arrived instead of waiting for a
  full block). An abandoned thread can outlast the limit in the other phases (DNS, slowly arriving headers or
  error body, the settings GET); it is a daemon thread and nobody waits for it. Reading also stops past
  `MAX_RESPONSE_BYTES` (about 5.8 minutes of audio), and such a reply is refused as broken. A request abandoned at the limit may still be billed and isn't
  counted. On Content-Type alone, a 200 is refused only when it is clearly not audio (`is_audio_reply`:
  `text/*`, JSON; octet-stream or no type is played, as the real type for raw PCM isn't confirmed;
  the first type seen is logged once at DEBUG; throwing away a reply that was billed for would be worse than
  playing the odd bad one) - a transient failure, neither played nor cached.
  `close()` and the hand-over in `_fallback_engine` share a small lock (never held across the
  fallback's `load()`), so a `close()` can't land between the closed-check and the assignment and
  orphan a worker. `load()` clears any remembered fallback failure. A key that isn't visible ASCII (`_KEY`) is unusable at `load()`, because http.client's
  ValueError for a bad header quotes the header value; `_fetch` also catches ValueError and
  `HTTPException` and logs only the exception's type. Settings are parsed
  in the bot with `elevenlabs_tts.parse_*`; the module reads no environment itself.
- **ElevenLabs is meant never to leave Amy silent, and never loops on a failure.** Per sentence
  the order is: replay cache, ElevenLabs (unless cooling down), then the fallback engine
  (`ELEVENLABS_FALLBACK`, Piper by default). `classify_response` sorts a failure into a kind and
  `COOLDOWNS` says how long ElevenLabs is left alone: `quota` (402, or `quota_exceeded` /
  `insufficient_credits` in the body, whatever the status - ElevenLabs has sent it under 401) one
  hour; `config` (401/403/404, or a body code in `_CONFIG_CODES`: the key, voice or model is
  refused; these don't fix themselves, so retrying only repeats the error) until restart. The `_CONFIG_CODES`
  names come from ElevenLabs' older error format and not all are confirmed in its current docs; `rate` (429) one minute; `transient` (5xx, timeout, network, an empty or
  non-audio reply) 30 seconds, doubling on each repeat up to `TRANSIENT_MAX` and reset by a
  success, so a dead network neither makes every line wait out the 15 s timeout nor is probed
  every 30 s all night; `request` (any other 4xx) none - until the same status and code repeats
  twice in a row, then `REQUEST_REPEAT_COOLDOWN` (a typo'd model would otherwise cost a round trip
  per line). A failure of a new kind (or the first since a success), and the repeat that starts the
  `request` pause, log at WARNING; the same kind again (or one already taken over from the other voice, `_adopt`) is INFO after a cool-down of an hour or more and DEBUG
  otherwise (it could be every 30 s); recovery logs once. `load()` runs a cheap installed-check on the
  fallback (`speech.piper_install_problem` / `kokoro_install_problem`: files and `find_spec`,
  nothing started) and warns by setting name. The fallback engine is created and loaded on first
  need (Piper starts a process), once, and closed by `close()`; a `close()` that lands during its
  load disposes it (`_fallback_engine` re-checks `_closed`), and a failed start is remembered only
  for `FALLBACK_RETRY` seconds (doubling up to `TRANSIENT_MAX`), then tried again. With the key or voice id missing it is
  loaded at `load()` instead, so a fallback that can't run fails the load like any engine. The
  fallback's audio is resampled to 24 kHz inside the engine (`speech.resample_mono`), so `rate`
  never changes under the `Speaker`. Piper's `piper_text`, pitch shift and voice EQ run only inside
  `PiperEngine`, so they can't touch ElevenLabs audio.
- **The replay cache saves credits, is bounded, and keeps only Amy's own fixed lines.**
  `SpeechEngine.synthesize_repeating` saves; plain `synthesize` only reads. `Speaker.frames_for`
  takes `repeating`, set by `announce` (confirmations, "Up next", hello) and the goodbye line
  through `speak` / `_speak_sentences`; chat replies and `/say` leave it off, so one-off chat text
  is never written to disk. `AudioCache` keeps those lines in the gitignored `tts_cache/`, keyed
  by `cache_key` (voice id, model, voice settings, output format and the exact text), at most
  `CACHE_MAX_ENTRIES` lines and `CACHE_MAX_BYTES`, oldest first (a hit counts as use). A file is
  written whole (temp file, then rename) and carries a magic header and a length; one that fails
  the check is deleted and treated as a miss, so a crash or a damaged disk can't play garbage. A
  save failure (a locked OneDrive folder) logs one WARNING, then DEBUG. The settings in the key are
  the merged ones (saved + chosen), so choosing a setting for the first time, or a voice's saved
  settings changing, re-makes the cached lines once - different settings are different audio. A cached line still plays
  during a cool-down. Fallback audio is never cached. `/voice` shows
  `ElevenLabsEngine.status_line` (characters of SUCCESSFUL requests since start, the ones known to be billed - failed ones count
  in `attempts` only - the credit estimate for models whose rate is known, and whether the
  fallback is speaking).
- **The English checks lean on what Vietnamese looks like.** `is_english` (can the English voice
  read it) fails a text only when more than `MAX_FOREIGN_WORD_SHARE` of its words hold a
  non-ASCII letter: Vietnamese marks most of its words, and non-Latin scripts count too. English
  with one borrowed accented word passes from four words up; shorter ("Visit the café") it fails. That lets unaccented Vietnamese, Indonesian
  or a bare emoji through, so `looks_english` also needs one of `_EN_FUNCTION_WORDS`. The list
  leaves out English words that are also unaccented Vietnamese (the, to, do, a, an, in, on, it,
  can, my, me, he, be, not, at).
- **Vietnamese: one language and one voice per utterance, and Piper/Kokoro never see it.** The
  language is decided ONCE per spoken reply, in `voicelines.plan_reply(reply, vi_ok=)`, by
  `speech.is_vietnamese` (letter marks, NFC first - `plan_reply` and `is_english` both normalise, so
  NFD text can't pass as English: needs one DECISIVE word (o-horn, u-horn or a toned letter of
  U+1EA0-1EF9 except dot-below e/o, which Yoruba uses; d-bar and a-breve alone, as in Croatian and
  Romanian, never decide), `MIN_VI_STRONG_SHARE` of words with a decisive or supporting mark and
  `MIN_VI_MARKED_SHARE` with any; OR the second, independent signal for short replies
  (`_is_short_vietnamese`): a whole word from `_VI_FUNCTION_WORDS` (with its diacritics; "là" is
  deliberately absent - French/Italian - and so is "bài", a pinyin syllable), no letter outside
  the Vietnamese alphabet anywhere (ç ț ż ṣ ü, non-Latin scripts; ã/õ are Vietnamese and allowed),
  and at least `MIN_VI_SHORT_SHARE` of the words Vietnamese-looking, so "Chào means hello." stays
  English. `ngon` is the one listed word with no mark, and a reply still needs a Vietnamese
  letter somewhere. The weak marks are mostly ones other languages (French, Spanish, Portuguese, Italian) use too,
  and the two shares are set so ordinary Vietnamese passes. English with a food name can count as
  Vietnamese too, once marked words reach `MIN_VI_MARKED_SHARE` of it ("Eat phở.", "Try Phở Bò today please"). Despite its name this branch has no length cap: the share gate is its only limit. One "Phở" among four or more English words stays English; unaccented Vietnamese is not detected).
  `vi_ok` is `speaker.engine.speaks("vi")`: only
  `ElevenLabsEngine` ever says yes (a Vietnamese slot or the main voice with a model that isn't in
  `NO_VIETNAMESE_MODELS`, and not cooling down); the base `SpeechEngine.synthesize_lang` raises
  `SpeechUnavailable` for anything but "en", so local engines can't be handed Vietnamese. Kind
  `"vi"` carries final text: as written up to `SHORT_REPLY_CHARS`, else the opening sentences plus
  `REST_IN_CHAT_VI` - never the English paraphrase, which would rewrite the answer in English.
  `speak(..., lang=)` -> `_queue_utterance` -> `_speak_sentences` -> `Speaker.frames_for` carry
  `lang` through unchanged, with one `speech.Utterance` per reply: the engine tries the voices
  for the FIRST sentence only (slot, then main voice, within ONE `REQUEST_TIMEOUT` budget in total -
  a second voice gets only the time left, and isn't tried with less than `MIN_ATTEMPT_SECONDS` of it) and pins the voice that
  answered in `utterance.voice`; every later sentence goes to that voice alone and, if it fails, the
  utterance ends (`_speak_sentences` returns, as for English) - never handed to another voice. If the
  FIRST sentence yields no audio from any voice `_speak_sentences` says the short English line
  instead. A sentence failure is a WARNING once per utterance, then DEBUG. Anything not Vietnamese or English, or Vietnamese nobody can read, is still D6's
  short English line. `calm_reply`'s filler patterns never match accented text. Music lines and
  "Up next" are English templates and stay English.
- **The Vietnamese voice is a `speech.VoiceSlot`** (`available`, `try_speak` -> PCM or None, `status`,
  `close`), so another provider can fill it without touching the routing. Its contract:
  `try_speak` returns 16-bit mono PCM at the slot's `rate`, or None when it can't right now; it
  takes at most `timeout` seconds when one is given, never raises for an ordinary failure and
  never falls back to another voice. `available` is a cheap, non-blocking "worth asking now?",
  `status` is one line for `/voice`, and `close` (like an engine's) is safe to call twice. Today it is a second,
  voice-only `ElevenLabsEngine` built from `ELEVENLABS_VI_VOICE_ID` / `ELEVENLABS_VI_API_KEY` / `ELEVENLABS_VI_MODEL`
  (blank key/model = the main ones; a set-but-unusable key or an English-only model switches it off with
  a warning naming the setting; with an unusable key the main key is not tried instead, since a voice on
  another account would only refuse it). Its voice settings are its OWN, `ELEVENLABS_VI_STABILITY`,
  `ELEVENLABS_VI_SIMILARITY` and `ELEVENLABS_VI_SPEED` (`parse_voice_settings`, prefix "ELEVENLABS_VI_", passed as
  `vi_voice_settings`); the main voice's settings must never reach it - blank means the Vietnamese
  voice's designed settings, not "inherit" (each voice is tuned by ear on its own). When the main
  voice covers Vietnamese, it uses its own (main) settings. **Chosen settings are sent on top of the
  voice's SAVED settings** (`fetch_voice_settings` once per voice at load, on the loading thread,
  bounded like `urllib_post` - a helper thread with one overall deadline, DNS lookup included;
  `merge_settings`): ElevenLabs' docs don't say what a request's omitted fields fall back to, so a
  partial `voice_settings` could reset them to API defaults. Nothing chosen = nothing fetched and
  nothing sent; saved settings unreadable = only the chosen ones, with one INFO line. The engine
  takes the fetcher as `settings_fetch` (None in tests: no network). `describe_voice` shows the
  settings CHOSEN in .env for each voice (`format_settings`, numbers only; not the saved ones merged at load),
  so a missing or mistyped line is visible. `state` and `_cooling` read `_until` once, because `/voice` and
  `speaks` run off the speech thread, which may clear it between two reads. Order: slot, then the main voice, then
  nothing (a refusal, never the fallback engine). Each ElevenLabs voice has its OWN cool-down state and counters; with the SAME key a
  quota whose body code says credits are used up (`_QUOTA_CODES`), a 429 or a 401 is shared
  (`_share_failure`/`_adopt`: credits, rate and key belong to the account); a bare 402 (a plan
  refusing one Library voice), a 404 or a 5xx stays with its voice. Cache keys include voice id, model, settings and the
  exact text, so the voices and languages cannot collide. `/voice` prints an `ElevenLabs:` line (main
  voice, including Vietnamese it reads) and a `Vietnamese:` line (`vi_status`); counts are per voice.
  Models documented WITHOUT Vietnamese: Multilingual v2, Flash v2, Turbo v2 and the older v1 and English-only
  ones (`NO_VIETNAMESE_MODELS`; elevenlabs.io/docs/overview/models). A model not in that list is assumed able,
  so a newer one isn't refused for being unknown.
- **Speech audio is normalised to `PEAK_TARGET`** before it leaves `speech.py`, leaving
  headroom for mixing over music (audio adds saturate rather than wrap). A fixed peak also keeps
  sentences at one loudness; none is boosted more than 4x, so near-silence doesn't become loud
  noise. `DEFAULT_VOICE_LEVEL` is 0.75 because at the first live test her voice drowned out the
  music.
- **Speech text is logged at DEBUG only**, like chat, so it never reaches `amy.log`.
- **With TTS on, every track plays through a `mixer.Mixer`** (wrapped in `music._start`).
  Quiet, it passes the music through untouched - still opus, no CPU cost. With speech
  queued it decodes, fades the music to `DUCK_LEVEL` (55%) over 200 ms, adds the voice (already
  scaled to `PEAK_TARGET * VOICE_LEVEL` by `Speaker`), and fades
  back. With TTS off nothing is wrapped and playback is exactly as before. The first duck level
  tried, 30%, left the music barely audible under her voice in a live test.
- **`Mixer.read()` never raises** - discord.py treats an exception as the end of the song
  and the queue advances. After one failure it plays the rest of that song unmixed: a
  repeating fault would otherwise lose the packet read in each failed attempt and play
  every other one. **It returns `b""` only when music and speech are both finished**, except
  after a failure: the unmixed song ends when its music does, and a music source that also fails
  the fallback read ends the track there. Speech queued meanwhile is not played over that song; it
  stays on the player until the song is paused and speech arrives (a hold, below) or another Mixer
  is built (a restart of this song by `/seek`, `/replay` or `/filter`, the next song's, or a
  speech-only one started by a later utterance after this one ends). **A hold outranks a failure**:
  `hold_music` still means the music isn't read, or a `/pause` that is confirmed aloud would let
  the song play on. A failure during a hold sends silence.
- **The first two packets of every passed-through song are Ogg headers** (`OpusHead`,
  `OpusTags`); decoding them raises `OpusError`, and the Mixer skips them. A song starting
  while Amy is mid-sentence used to be the trigger: unhandled, one `/skip` while she talked
  would have ended every song in the queue in turn. Decoded audio is re-sliced into exact
  20 ms frames, so music in 40 or 60 ms packets mixes too.
- **The speech queue lives on the player** (`GuildPlayer.speech`), not on the Mixer, so a
  sentence carries on across `/skip`, `/seek` and `/previous`. `stop_all` clears it. It is
  filled and cleared on the event loop and drained by discord.py's audio player thread
  (`Mixer.read`), so every access to the queued sentences holds its lock. A backlog over
  `MAX_QUEUED_SECONDS` (30 s) drops whole queued sentences, oldest first, rather than loose
  frames across them; that includes the rest of one already being spoken. A single longer
  sentence is kept whole.
- **"Is something playing" now has two meanings.** With nothing loaded, Amy speaks through a
  speech-only Mixer and `player.speech_only` is set. Code asking whether a TRACK is loaded
  uses `music.music_active(vc, player)`, never `vc.is_playing()`; code asking whether the
  music is paused uses `music.music_paused(vc)`. Pausing and resuming go through
  `music.pause_music` / `resume_music`. When a track starts during speech-only playback,
  `music._start` stops that source and the remaining speech plays over the music.
- **Speaking over paused music holds the track.** `vc.pause()` silences everything,
  speech included, so `ensure_speaking` sets `Mixer.hold_music` and resumes: the music
  isn't read (it doesn't move on, and its clock stays paused), only speech plays, then
  the Mixer calls `on_hold_done` from the audio thread and the bot pauses again. Until
  then the Mixer sends silence, never an empty read. Resuming during a hold
  (`music.resume_music`) drops the hold, and she carries on over the music. A hold starts with
  `Mixer.hold()`, which also forgets that the last hold's end was reported; setting the flag alone
  left her sending silence when `/shush` emptied the speech before its first frame.
- **Synthesis never runs inside an interaction's 3-second window.** `start_saying`
  validates and returns; `_speak_sentences` runs in the background via `music.spawn`.
- **`/volume` reaches the volume stage through the Mixer** (`mixer.music_source`). A passthrough
  song has no volume stage, so `music_volume` rebuilds it in place with `_restart_playing`, like
  `/filter`; it decides under the player lock, because a song may still be loading at the old level,
  and after `voice.reconnect_settled`, because a song goes on by itself after a voice drop.
- **What Amy says lives in `voicelines.py`, pure.** Confirmations are plain text with
  several phrasings, never a model call (instant). Every phrasing of every event is checked
  by `test_voicelines.py` to format cleanly into speakable English. There are several so that a
  run of commands doesn't sound canned; one is picked at random, so each must make sense on its
  own.
- **A title is tidied before it is read** (`speakable_title`): bracketed text (unless nothing would
  be left without it), whatever follows a spaced `|` or `//`, an audio file extension and
  underscores are clutter when heard. A title with nothing left but words like "Official Video" is
  read as "this one", and one over `MAX_TITLE_CHARS` is cut between words where it can be.
- **A chat reply is calmed before it is spoken, not before it is written.** `voicelines.calm_reply`
  drops trailing stock filler (closing offers of help, "How about you?") and turns "!" into "."
  in `speak_reply` (Piper reads "!" with extra energy; the "!" of "!=" stays). It runs on the
  CLEANED text (inside `plan_reply`, and on the output of `judge_paraphrase`), never on raw
  markdown: it joins sentences with spaces, which would defeat the line-anchored
  bullet/heading/quote stripping. The 2b chat model ignores soft prompt lines, so the prompt names
  the bans and this is the net underneath. It never touches `/say` or music lines, and never empties
  a reply.
- **Chat replies are spoken only to someone in the call with her** (`in_call_with_amy`),
  checked in `on_message`, and always in the background (`music.spawn(speak_reply(...))`):
  the text reply is already out, and the paraphrase plus synthesis take seconds.
- **An English reply of up to `SHORT_REPLY_CHARS` after clean-up is read as written**; a longer
  one is paraphrased.
- **The paraphrase prompt is load-bearing and measured.** A first version made qwen3.5:2b
  answer the reply as if the user had written it, and flip a fact ("rain Thursday" for "Thursday
  stays dry"). Telling it the text is its OWN answer and to keep every fact: 4/4 faithful.
  `test_voicelines.py` pins the cues; changing them means re-measuring. A paraphrase that
  times out (`PARAPHRASE_TIMEOUT`), runs long, isn't English or reads like reasoning is
  replaced by the opening sentences plus "the rest is in the chat" - never spoken as is.
  The timeout is set from qwen3.5:2b with the chat model warm: 2.2-3.3 s for four long replies.
- **`announce` speaks only after an action succeeded**: errors and read-only commands stay
  silent, and `can_speak` (voice loaded and in a call) gates every line.
- **One utterance at a time per server** (`GuildPlayer.speech_turn`, held by
  `_speak_sentences`). Two replies at once used to take turns on the single speech thread
  and interleave their sentences ("Alpha one, Bravo one, Alpha two..."). Start speech with
  `_queue_utterance`, which captures the generation when it's ASKED for, so a /stop also
  cancels an utterance still waiting its turn.
- **`TTS_THREADS` is a stutter setting, not just a speed one.** Measured under load (music,
  non-stop speech and a chat reply): 6 threads kept audio frames as punctual as plain music
  (p99 8 ms late); 8 threads made them late enough to hear (p99 58 ms) and was slower.
  The only slow mixer read in a song is frame 0 (~190 ms): FFmpeg opening the stream.
- **Every stop of speech goes through `SpeechQueue.clear()`, which bumps its `generation`.**
  Speech is synthesised a sentence at a time in the background; `_speak_sentences` captures
  the generation when it starts and drops its remaining sentences once it moves. Before
  this, `/stop` mid-way through a long line cleared the queue while the rest kept arriving
  - she carried on talking. `/stop`, `/leave`, `/shush` and `/voice off` all go through it.
  So `music_stop` announces only after `stop_playback`, which would otherwise clear its line.
- **`voice_enabled` (`/voice`, saved) mutes without unloading**: `voice_problem` reports it,
  so `can_speak`, replies, confirmations and `/say` all go quiet together. The Shush button
  is removed from `PlayerControls` when there's no speaker at all (`TTS=off`) - decided once
  per process, so the registered persistent view and every card agree.
- **"Up next" is spoken only when a song ends by itself**
  (`voicelines.should_announce_next`): a different track follows one that finished - not a
  `/skip`/`/skipto` (`force_next`), `/previous`, a restored mid-track start, or a repeat (same
  track object). `/skip`, `/skipto` and `/previous` speak their own line.
  `advance_playback` announces right after `play_track` succeeds and BEFORE the
  `refresh_now_playing` await: `/skip` and `/stop` don't take the player lock, so one landing during
  that Discord edit would otherwise be followed by a stale "Up next". The announce has its own try,
  so a speech failure is never taken for a bad track. `up_next` (`/voice up_next:`, saved, default
  on) is independent of `voice_enabled`.
- **Autoplay happens only when a YouTube song really played and ended on its own, with listeners present**
  (`music.should_autoplay`). `advance_playback` calls it when `advance_with_history` finds
  nothing next, using `previous`: `/stop`, `/leave`, the Stop button and idle leaves clear
  `current` (`stop_all`), so there is nothing to follow; a `/previous`, a `/skip` of a song
  somebody queued, a local file, an empty channel and the `autoplay` setting (saved, default
  on) also say no. A `/skip` of an Autoplay song (`Track.is_autoplay`, never the display name) moves
  on. The song must have played `AUTOPLAY_MIN_PLAYED` seconds (measured from the position
  clock BEFORE `finish_playback` resets it; `played_enough`): an unreadable stream ends at
  once and would otherwise chain through the Mix forever. A song under 11 s needs only its
  length less one second. The pick is the first entry of YouTube's Mix (`related_tracks`,
  bounded with
  `playlistend`: the Mix is endless) not among `player.history`, the ended song and
  `last_played`, not live and at most `AUTOPLAY_MAX_SECONDS` (an unknown length passes),
  compared by video id (`youtube_video_id`).
  **The lookup runs with the player lock RELEASED** (2-20 s): `advance_playback` decides under
  the lock, sets `player.autoplay_lookup` (a token; `current` stays the ended song, so
  `/join`'s `start_waiting_queue` and `stop_all`'s history rule are unchanged), releases the
  lock for `autoplay_candidates`, then re-takes it and re-checks in this order: marker still
  ours (else another advance took over: do nothing, no finish card), vc connected (else
  close the card, `reset` and clear the saved queue), `generation` unmoved (a `/stop`:
  finish), no track started, then a song queued meanwhile plays instead (not announced "Up
  next": the `/play` speaks for itself), else the picks - unless `/autoplay off` came
  meanwhile, which drops them (a queued song still plays). Any other `advance_playback` that gets the lock first (a `/play`, a `/previous`)
  calls `supersede_autoplay_lookup`, which clears the marker, sets `current = None` (the
  ended song is already on `history` and `last_played`, and a set `current` would make a
  `/loop` mode replay or rotate it instead of the queued song) and suppresses "Up next".
  Cancellation anywhere in the unlocked or re-locking stretch clears a marker that is still
  ours. `reset` clears the marker too; `stop_all` does not (the lookup must see the moved `generation`). Any
  failure finishes as before. The lookup yields up to
  `AUTOPLAY_ATTEMPTS` spares; a pick that fails to start moves to the next, and when they run
  out playback finishes (a user-queued track that fails still just skips). The pick goes
  through the normal play path, so the usual "Up next" applies.
- **`/leave` says goodbye after its permission check and before disconnecting**, waiting
  at most `GOODBYE_WAIT`; a refused `/leave` says nothing. Idle and empty-channel leaves
  don't say goodbye - nobody is listening.

## Logging

- **Log with `logging.getLogger("amy.<area>")`, never `print`.** `logs.setup_logging` sends
  every record to the console and to the rotating `AMY_LOG_FILE`. Anything printed
  bypasses the file, which is the whole point of having one.
- **The bot calls `setup_logging` right after `load_dotenv`**, before it parses its other
  settings, so their warnings reach the log file when there is one.
- **DEBUG never reaches the file.** Those lines carry the full text of chat messages; a
  live console is fine, a file that accumulates for weeks is not.
- **The console format `[LEVEL] message` is load-bearing**: `smoke_start.py` waits for
  "is online!" and `test_config.py` reads `[WARNING]`/`[ERROR]` lines.
- `bot.run(..., log_handler=None)` stops discord.py installing its own handler; its
  records reach ours. Chatty libraries are capped in `logs.QUIET` (discord.py at DEBUG logs
  raw gateway payloads, httpx at INFO logs every request).
- Exceptions go through `log.exception` or `exc_info=`, so the traceback lands in the file.

## Error handling

- **A boundary may catch `Exception`; inner code catches what it expects.** Boundaries are
  places where any failure must not crash the bot or leave a user unanswered: command and
  button handlers, background loops, startup steps, thread/after-callbacks, cleanup that
  must run (rolling back `filter_name`, deleting an orphaned channel). Everything else names
  its exceptions (`RuntimeError` from a closing loop, `DISCORD_ERRORS` from a reply,
  `httpx.HTTPError`/`OSError`/`ValueError`/`ollama.ResponseError` from Ollama), so a TypeError
  or `AttributeError` surfaces instead of reading as "Unavailable".
- **A broad catch never logs just `{e}`.** `logs.log_failure(msg, exc, expected, level)` logs
  a failure in `expected` as one line (type name included: asyncio's TimeoutError has an empty
  message) and anything else with its traceback. The tuples live next to what raises them:
  `music.lookup_errors()` for yt-dlp/FFmpeg (resolved on first use: importing yt-dlp costs
  ~0.4 s at startup), `DISCORD_ERRORS`/`VOICE_ERRORS` in `voice.py`. Persistence catches
  (`Could not save/restore/clear the queue`) use `exc_info=True`. `test_failure_logging.py`
  guards it.
- **Code on the audio thread checks for shutdown first.** After `Client.close()` the bot's
  loop is discord.py's MISSING sentinel, so `_on_hold_done` returns before scheduling:
  anything that raises inside `Mixer.read` fails the mixer.
- **No silent `pass` without a reason.** The quiet case is a best-effort
  `except discord.HTTPException: pass` on a cosmetic edit or delete. In `speech.py` the quiet
  ones are all around the Piper worker: killing it, closing its pipes and draining its stderr can
  fail because it is already gone or being cleared away, and a ready line that doesn't parse is reported right after by
  the rate check.
- **Every module has been audited.** Calls to Ollama catch `models.OLLAMA_ERRORS`
  (`httpx.HTTPError`/`OSError`/`ValueError`/`ollama.ResponseError`; `/status` uses the same
  tuple), except the streamed chat: `stream_worker`, a thread boundary, logs `httpx.ConnectError`
  as one warning line and anything else with its traceback; the after-callback
  catches `RuntimeError` (a closed loop); page fetches catch
  `websearch.FETCH_ERRORS` and log anything else with a traceback. The remaining broad catches
  are boundaries and say so with a `# boundary: <reason>` comment: `Mixer.read` (audio thread), `ModelManager.warm` and
  `paraphrase`, `Speaker.start`/`frames_for`, the web search/enrichment wrappers, the Opus
  probe fallback, and best-effort source cleanup - each logs through `log_failure` (or
  `exc_info`). `database.py`'s and `speech.download_piper`'s broad catches clean up and
  re-raise, and `_SafeConsoleHandler.emit` follows the logging contract (`handleError`).

## Comments

- **As few as possible (since 2026-12-21).** A clear name, a smaller function, a type or a test
  says what code does, and the reason for a rule lives in this file, where reviews and the docs
  audit see it. Comments in code drift from the code without anything failing. New code
  (modules, tests and `tools/` alike) has no comments and no docstrings except:
  1. `# boundary: <reason>` on a deliberate broad `except` (see "Error handling").
  2. One line about a constraint outside our code that we cannot change (discord.py, Ollama,
     ElevenLabs, FFmpeg, Windows, a Discord limit), with a link when there is one.
  3. A type-checker or linter pragma that names its rule, such as `# type: ignore[arg-type]`,
     when the checker is wrong.
- **Never** narration, section banners, commented-out code, or a TODO without an issue link.
- **Existing comments stay until their module gets a cleanup PR of its own.** That PR changes
  only comments and docstrings, and its author proves that with a script comparing the
  module's AST before and after (docstrings dropped from both), quoted in the PR. Any reason
  still needed moves into this file. Unrelated changes leave old comments alone. The policy is
  enforced in review for now, not by a linter.

## Settings

- **Nothing reads a setting at import in a module the bot imports before `load_dotenv()`.**
  `database.py` once read `HISTORY_LIMIT` at import, about 60 lines before `.env` loaded, so
  the `.env` value was silently ignored for its whole life. Settings are parsed in the bot,
  after `load_dotenv`, with `config.parse_*`, and passed in. `database.py` reads no
  environment variables at all. `test_config.py` re-imports the bot freshly per
  scenario to catch a regression.
- **Settings are named in messages, never echoed.** A warning, log line, reply or `__repr__`
  gives the setting's name, what it accepts and the default used, not what was on the line: any
  line in `.env` may hold a secret. A number that parsed but is out of range may be shown. A
  value that is displayed later needs a shape check first: ElevenLabs model ids start with
  `eleven_`, `PIPER_VOICE` ends in `.onnx` (`parse_piper_voice`), `OLLAMA_KEEP_ALIVE` is a
  duration (`parse_keep_alive`; a bare number is sent to Ollama as an integer, because it refuses the
  string), and `OLLAMA_MODEL` must not start with `sk-`/`sk_` or hold 24 letters and digits in a row
  (`parse_model_name`). Any other chat model name is shown, as that is its purpose.
- **A bad value warns and falls back**, never crashes and never silently flips. A setting in
  `.env` that the system environment overrides is reported by name only, never by value,
  because values can be secrets (`DISCORD_TOKEN`). `load_dotenv` leaves an existing variable
  alone, so the bot copies `os.environ` before calling it, to find those.
- **History depth has one knob.** `HISTORY_LIMIT` (default 10, minimum 2) goes to
  `ConversationDB(max_messages=)`, which trims storage, and to `get_messages(limit=)`.
  `test_regression.py` asserts the two agree. The minimum is 2 because fewer can't hold one
  question and its answer. Every replayed message costs tokens and latency: a real one averages
  about 98 tokens against a 4096-token context window, so 10 costs about 1k tokens and 0.15 s of
  prompt processing. About 30 is the practical ceiling before the window squeezes the reply; past
  about 35 the oldest turns fall out silently. `get_messages` returns oldest first (with a limit,
  the newest rows, reversed), because the model reads the conversation in order.
- When a reply ends without an answer, for any reason (Ollama, an exception, a cancelled task),
  `chat_streaming` deletes the question it stored, by the row id
  `store_message` returned, so the unanswered question isn't replayed later. It stores the answer
  only while that row still exists, so `/forget` during a reply leaves nothing behind. Never "the channel's
  newest row": replies in one channel can overlap, and that row may be someone else's.
- `/toggle` and `/model` persist in the `settings` table. They used to reset on restart.
  `get_bool_setting` parses a stored flag with `config.parse_bool`, as for `.env`, so an
  unrecognised value gives the caller's default. Reading it as False once turned Amy off.
- **Per-server vs bot-wide.** Per server (table `guild_settings(guild_id, key, value)`, keys in
  `config.AUTOPLAY_KEY` / `UP_NEXT_KEY`): `/autoplay` and `/voice up_next`. Bot-wide (table
  `settings`): `bot_enabled` (`/toggle`), `voice_enabled` (`/voice on|off`), `model` and
  `think_mode:<model>` (`/model`), `music_enabled` (the dashboard). The rule is `config.resolve_bool(server value, bot-wide value,
  code default)`: a server's own value, else the old bot-wide row (never copied or deleted; it is
  the default a server inherits), else the code default; a stored value that isn't a recognised
  word counts as unset. The bot reads it with `autoplay_on(guild_id)` / `up_next_on(guild_id)`
  (`ConversationDB.guild_bool`, cached per `(guild, key, default)` and dropped when either level
  is written, so a track advance doesn't query SQLite). **Never** keep a per-server setting in a
  module global. The DJ role and vote share live in `guild_settings` too (`config.DJ_ROLE_KEY`,
  `config.VOTE_SHARE_KEY`; no bot-wide row, unset = no role / `half`). They are strings, which the
  flag cache doesn't hold, so `vote_share` and `saved_dj_role` read SQLite directly: once per
  control click, never per track advance. The role is stored by id; `dj_role_id` treats an id
  the guild no longer has (or junk) as unset, so a deleted role can never lock anyone out.
  `config.VOLUME_KEY` holds `/volume` in percent: `MusicManager` gives it to every new player, and
  it beats the level in a queue snapshot, which can be 20 seconds older.

## Database

- **Every database call runs on the event loop.** `ConversationDB` has one connection, and a
  transaction belongs to the connection, not the thread: a call from a worker thread can land
  inside another call's transaction and fail. An unhandled error like that also stops a
  `tasks.loop` until the next `on_ready`. So `consume_stream` reads the model and its reasoning
  mode before it starts `stream_worker` (once per pass, so the name and its mode agree).
- **Schema changes are migrations.** The version lives in SQLite's `PRAGMA user_version`;
  `database.MIGRATIONS[i]` upgrades version *i* to *i+1*. To change the schema, **append** a
  migration and add its hash to `SHIPPED` in `tests/test_schema.py`. Never edit one that
  has shipped: operators' databases have already run it, so an edit forks their schema from
  a fresh install's. The test fails if a shipped migration's text changes.
- Each migration runs in one transaction with its version bump, so a failure leaves the
  database exactly as it was. A database at a **newer** version than the code is refused
  (`SchemaTooNewError`) rather than read and written by code that doesn't know its shape; the
  bot prints one `[ERROR]` line and exits. `ConversationDB` closes its connection when opening
  fails, or Windows keeps the file locked.
- `executescript` commits anything pending and then runs the script as given, with no
  transaction of its own, so `apply_migrations` writes `BEGIN;` and `COMMIT;` into the script.
- Migration 1 is the schema as it stood before versioning, written with `IF NOT EXISTS`, so
  an existing unversioned `amy_memory.db` passes through it untouched and is just stamped. No
  column had been added to a table before then, so it has no older shape to handle.
- **Queue snapshots are whole, never appended.** The live queue is only in memory, so it is
  saved per guild to survive a restart. `save_player_state` deletes and rewrites a guild's
  `saved_queue` rows and writes its `saved_player` row in one transaction, so a save that fails
  part way keeps the previous snapshot. The snapshot task fires every 20s (`SNAPSHOT_INTERVAL`);
  appending would grow the queue on every tick. Slot 0 is the track
  that was playing, if any.
- **Schema version is 3.** Migration 3 adds `guild_settings` (above; empty at first, the bot-wide `settings` rows are untouched). Migration 2 adds `saved_queue.requester_id INTEGER` (NULL for rows
  saved before it) and `is_autoplay INTEGER NOT NULL DEFAULT 0`. `music.track_to_dict` /
  `track_from_dict` carry both; a stored row with no id whose `requested_by` is
  `AUTOPLAY_REQUESTER` loads as `is_autoplay=True` (what an old Autoplay row was), and a junk id
  loads as None.
- **Who queued a track is an id, not a name.** `Track.requester_id` (the Discord user id, set
  wherever a human queues: `/play`, playlists, the `/search` picker) and `Track.is_autoplay`
  are the identity; `requested_by` is only the display string (`str(user)`, or "Autoplay"). A
  display name changes on rename and anyone can be called "Autoplay", so nothing decides on it
  when an id exists. The one ownership rule is `music.is_requester(track, user_id, user_name)`:
  by id when the track has one, by name only for an old row with no id, and an autoplay track is
  owned by nobody. `/remove` uses it.

## Playback

- **`vc.play(after=...)` runs its callback on another thread.** Advancing the queue must hop
  back to the event loop (`loop.call_soon_threadsafe`, in `music.make_after_callback`), or it
  silently stalls. The coroutine is created on the loop, inside that callback, and started
  with `spawn()`, so a closed loop leaves no coroutine un-awaited.
- **The chat streaming thread hands chunks to the loop with `llm.post_to_loop`**, never a raw
  `call_soon_threadsafe`: when Amy shuts down mid-reply the loop is closed, and the thread must
  stop pulling the stream and return quietly (no ERROR traceback, no second raise from the
  sentinel in its `finally`). Any other `RuntimeError` is still raised.
- **Position comes from the clock, not FFmpeg**, which exposes no playback cursor.
  `GuildPlayer.mark_started/paused/resumed/stopped` maintain it. **Every `vc.pause()` and
  `vc.resume()` call site must update it**, or the progress bar and `/seek` drift.
- **The clock also stops while voice is down.** `AmyVoiceConnection` sees every change of
  discord.py's connection state on the event loop, `AmyVoiceClient.connection_changed` stamps
  `lost_at` and dispatches `voice_link`, and `on_voice_link` calls `mark_voice_lost` or
  `mark_voice_back`. That is the one place that knows when frames stop and start: never time a drop
  from the watch task's ticks (up to 5 s late) or from the player thread. A pause and a drop can
  overlap: `frozen_at` is the earlier of the two, and the clock runs again only when both are over.
- **Position is TRACK seconds, whatever the audio filter.** A speed filter (`/filter nightcore`
  1.25, `slowed` 0.8; `music.FILTER_PRESETS` is the one table of chains and rates) moves through
  the track at `rate` track seconds per wall second, so `elapsed_seconds` scales only the
  wall-clock part by `GuildPlayer.rate` (the seek offset is already track time, and pauses
  still freeze the clock). Everything reads that one number: the progress bar, `/seek` and
  `-ss` (applied to the input, before the filter), the queue snapshot's `resume_position`, and
  autoplay's `played_enough` (track seconds). The only wall-time use is `end_timestamp`, which
  divides the time left by the rate. `play_track` and `restart_at` capture `player.filter_name`
  BEFORE the resolve and pass that same name to `build_source` and `_start`, and `_start` records
  it as `player.active_filter`; `player.rate` is a read-only property derived from it (never set
  separately, so it can't disagree). `active_filter` describes the source that is really
  playing, `filter_name` only what the NEXT source will use. Every live card is built by
  `ui.player_card(player, paused)`, which reads `active_filter` and `rate` (never `filter_name`),
  so it shows and times what is audible. `/seek`, `/replay` and `/filter` share one restart path,
  `_restart_playing`: it takes `player.lock` and calls the command's `decide()` UNDER it. For
  `/filter` that is where "same preset already set", "playing or idle" and "can't rebuild this
  track" are decided: an advance loading a track holds the lock with nothing audible yet, and that
  track has already captured the old filter, so the command waits and then restarts it; two
  identical `/filter` at once restart once. Idle (or a non-http track) only stores the preset and
  speaks the `filter_later` line, never the "changed" one. A restart that fails or is overtaken by
  `/stop` puts `filter_name` back; because `restart_at` can fail after `vc.stop()`, the failure
  reply checks `music_active` and then says playback stopped, or that the song goes on
  (`was_cut_off`), instead of "still playing". A filter forces
  the PCM path in `build_source` (opus passthrough can't change samples). Filters touch the music
  source only, so Amy's voice, mixed in by the `Mixer`, is never filtered. The filter is per
  player, kept by `/stop`, cleared by `reset` (leaving), and not persisted.
- **Build the new source before touching the old one.** `music.prepare_source` does the slow
  resolve and build; `restart_at` only calls `vc.stop()` once it has a source in hand. It
  used to stop first, so a failed resolve dropped the track. It also re-pauses a paused track, reading that just before the swap so a
  pause or resume pressed during the load stands.
  `vc.stop()` fires the old source's after-callback, so the caller holds `player.lock` across
  `restart_at`: after a successful restart the advance it queued finds the new source loaded
  and does nothing.
- **A reload nobody asked to move catches up first** (`/filter`, `/volume`: `keep_place`, then
  `catch_up`). The old source plays on for the seconds the new one takes to load, so the new one
  drops frames until it reaches `player.position()`: track time, so a pause or voice drop drops
  nothing, and each new frame counts at the NEW filter's rate. `/seek` and `/replay` go to the
  chosen place. A source that ends cleanly within `CUT_OFF_MARGIN` of the song's length (or of a song
  with no known length) is played anyway, so the queue moves on. FFmpeg also exits 0 on a broken
  stream, so an earlier end counts as broken; one that breaks or takes `FIRST_FRAME_TIMEOUT` leaves the old source playing.
- **The clock stops when the sound does.** `_start` wraps the after-callback and keeps the place
  where that source ended (`GuildPlayer.source_end`), which `position` then returns. The advance may
  wait seconds for the lock, held by a rebuild that fails, and would otherwise go on too late. That
  rebuild's reply says the song goes on when `was_cut_off` says so.
- **`player.generation` lets `/stop` beat a start that is still resolving.** `play_track` and
  `restart_at` capture it before the seconds-long resolve and give up (cleaning up the FFmpeg
  source) if it changed. **Every deliberate stop goes through `GuildPlayer.stop_all()`**,
  which bumps it. Never clear the queue by hand. When an abandoned start leaves nothing
  playing, `advance_playback` calls `finish_playback` itself, since no after-callback will.
- **Where a song goes on from belongs to the song** (`Track.resume_at`), not to the player: after
  `/clearqueue`, `/remove` or `/shuffle` another song may be next, and it must start at its beginning.
  `play_attempts` takes it off the song when it starts. A snapshot taken while the queue still waits
  saves the first song's.
- **History for `/previous` is recorded in one place**, `music.advance_with_history`: a track
  goes on `player.history` only when playback moves past it (not when TRACK loop replays it),
  and `stop_all` adds what was playing (unless it's already the newest entry: while the
  next track loads, `current` is the one just recorded). `step_back` puts the previous track first and the
  interrupted one right after it, then sets `back_requested` (one-shot) so that advance takes
  the front and records nothing - recording the interrupted track would make a second
  `/previous` bounce back to it instead of walking further back. Bounded by `MAX_HISTORY`,
  in memory only, cleared by `reset` when Amy leaves voice. `step_back` also
  removes the copy of the previous track that QUEUE loop's rotation left in the queue, even if the
  loop has since been turned off (matched by identity, so a separate request for the same song
  stays). If the queue is empty when the going-back advance runs, the interrupted track goes to
  history instead of being lost.
- **A skip overrides TRACK loop for that one advance** (`skip_requested`, `force_next`). QUEUE
  loop still sends the skipped track to the back.
- **`go_back` refuses while `player.lock` is held**: an advance loading the next track, or a
  `/seek` rebuilding the stream. Nothing is audible then and `current` names the track just
  left, so going back would queue behind the track already loading. It is synchronous on
  purpose, so nothing can change between its checks and the queue edit, and the button and
  `/previous` both call it, so they share checks and wording. During autoplay's Mix lookup the
  lock is free, so it is NOT refused: it goes back to the song that just ended.
- **Fire-and-forget tasks go through `music.spawn()`**, which holds a reference until they
  finish. asyncio keeps only a weak one, and the Python docs warn an unreferenced task can be
  collected before it completes. In practice a task waiting on a lock or I/O is kept alive by
  that wait, so this is about not depending on it - no lost track has actually been seen.
- **The periodic snapshot skips a player whose lock is held, or whose `autoplay_lookup` is
  set.** Mid-advance, the next track exists only in a local variable; mid-lookup, `current` is
  still the ended song.
- **Stream URLs expire** (about 6 hours). Metadata is resolved when a track is queued; the
  stream URL only when it plays. `resolve_metadata` keeps yt-dlp's `webpage_url` when there is one, so
  that later lookup gets the video a search term picked. Never resolve a whole queue up front. Playlists, `/search` and
  autoplay's Mix use yt-dlp's flat extraction, which does not resolve each video.
- **A song starts only once FFmpeg has given its first frame of sound** (`music.prepare_source`).
  YouTube refuses 12-25% of the stream URLs yt-dlp returns (HTTP 403, at random; the same URL stays
  refused, a new lookup usually works). FFmpeg then exits without a frame, which looks exactly like a
  song that ended. So the first frame is read before the old source is touched, and without one the
  song is looked up again, up to `STREAM_LOOKUPS` times. Every start goes through here: new song,
  seek, filter, restore, rejoin. Opus headers don't count as sound; the frame that was read is
  played first. A small ranged request can't tell instead: a refused URL answers it with 206
  (measured), and only a request for 1 MiB or more, or an open-ended one like FFmpeg's, gets the 403.
  Only a refused stream is looked up again, never a failed lookup: YouTube answers many lookups in a
  short time with "confirm you're not a bot". FFmpeg exiting with 0 and no frame means the start is
  past the end of the song, which another lookup can't change.
- **A stream that hangs is given up after `FIRST_FRAME_TIMEOUT` (10 s), not looked up again.** At full
  volume the codec probe comes first and has the same limit; only a stream that answers the probe and
  then hangs takes both. The player lock is held meanwhile. The probe is ours (`probe_codec`):
  discord.py's logs a timeout with the stream URL, which contains the owner's IP address, and leaves
  its FFmpeg running.
- **`/stop` ends the lookups** after the one in progress, and nothing is said (`wanted`).
- **A song that can't play is skipped, and the channel is told which one** (`tell_unplayable`). It
  never became `current`, so it is not in the history, autoplay doesn't follow it and a loop drops it.
  Autoplay's own picks are skipped without a message: nobody asked for them. A command says "now
  playing" only if its song is `current` after the advance.
- **Failures in a row share one message, and three for the same reason stop the attempts**
  (`FailedSongs`, `FAILURES_IN_A_ROW`; the video id in yt-dlp's reason is ignored). YouTube is then
  most likely refusing Amy, and going on would use up the queue. The queue is kept from the third song
  on, and `/join` (also when she is already there) or `/play` goes on with it. The first two stay
  skipped: three private videos put back would stop her at the same place for ever. A song that
  starts, a stop or a queue that runs out begins a new count. The message names the songs (the last
  `FAILED_TITLES_SHOWN`), and a run that goes on in another text channel gets a new message there.
- **A run that gave up stays given up.** A `/join` or `/play` made during a run waits for the player lock and
  then goes on in the same run (`player.failed` counts for all of them). One that was still waiting when the run gave up does
  nothing (`runs_given_up`, read before it waits for voice or the lock): the songs that just failed are first in the queue, and
  a new count skipped twice as many of them.
- **Telling the channel never holds up the queue**: it runs on its own, and Discord may be unreachable
  for the same reason the song is.
- **A lookup that finds nothing raises yt-dlp's reason.** `ignoreerrors` (which lets a list skip its
  broken entries) swallows it, so `_YtdlErrors` keeps the last one: one line, addresses removed.
- **A `watch`, `youtu.be`, `shorts` or `live` link queues one video, even with a playlist id in it.**
  For `shorts` and `live`, `lookup_text` also drops the list: yt-dlp would play its first song instead.
  `music.is_playlist_url` is False for `watch?v=...&list=...` and `youtu.be/ID?list=...`, so
  pasting one doesn't queue the whole list.
- **At 100% volume Opus passes straight through**; below that it must be decoded to PCM,
  which costs about 2.2% of one core instead of 0.03% (one PC, 2026-12). The default volume is
  1.0 so the sound is passed on unchanged. An
  active audio filter decodes too, whatever the volume. `YTDL_OPTIONS` asks for an Opus stream
  first so there is one to pass through.

### FFmpeg

- **`-reconnect*` flags are HTTP options**, not general input options. Passed for a local
  file, FFmpeg exits with "Option reconnect not found"; the source still constructs and plays
  silence, so local playback failed with no error anywhere. `seek_before_options` adds them
  only for http(s), where they keep a stream going through a short network drop.
- **discord.py's from_probe hands the probed bitrate to libopus**, which rejects anything over 512 kbps.
  A WAV probes at 1536, so lossless files also played silence. `build_source` probes and
  constructs separately so `clamp_bitrate` can sit in between.
- **`-ss` goes before `-i`**, or FFmpeg decodes and discards everything up to the seek point
  instead of jumping by the container index.
- **A copied Opus stream that starts mid-song needs `-copypriorss 0`.** When FFmpeg copies packets,
  `-ss` lands on the container's previous cue (up to 10 s earlier on YouTube) and it sends
  everything from there. `build_source` adds the flag to every full-volume start mid-song (it does
  nothing when FFmpeg re-encodes): a decoded source is already exact, and a start at 0 has nothing
  to drop.
- **discord.py creates `VoiceClient.encoder` in `play`, only when the first frame is not Opus.** A
  `Mixer` over an Opus song switches to PCM when Amy speaks, so `AmyVoiceClient.send_audio_packet`
  creates the encoder when it is first needed.
- **The speed presets resample to 48 kHz before `asetrate`**, so it starts from a known rate
  whatever the file is, and back to 48 kHz after, which is what Discord wants.
- **`find_ffmpeg` takes an existing `FFMPEG_PATH` before `PATH`**: on Windows a fresh install
  does not reach the `PATH` of processes already running.
- **`discord.py[voice]` is required**, not plain `discord.py`. Without the extra the bot starts
  fine and voice fails at runtime: it pulls `PyNaCl` (held below 1.6 by discord.py) and `davey`.

## Queue restore after a restart

- **`queues_to_restore` holds the servers whose saved queue is still waiting**, read once at import. A
  server leaves it just before its restore, so each is restored once per process, also when `on_ready`
  fires again after a failed RESUME or while a restore is waiting (it would queue the playing track twice).
- **The snapshot task skips a server in `queues_to_restore`.** A command or a page action can make an empty
  player before the restore, and saving it would delete the queue.
- **`restore_player` never touches a player in use.** A `/play` can land while `on_ready` is
  still syncing, and a stale snapshot used to clear it away. If the player is active (playing,
  queued or connected), `decide_restore_action` returns `NOTHING` and the snapshot is dropped.
- **`on_ready` sweeps orphaned channels before it restores queues**, so a channel Amy made and is
  about to delete isn't rejoined.
- **A saved row with no title or no query is skipped, and the rest still load**
  (`music.track_from_dict`); an unreadable duration, requester name, requester id or thumbnail
  is replaced by its default.
- It only resumes when people are in the channel. Otherwise the queue, and its position, waits
  for `/join` (`start_waiting_queue`) or `/play`, which reports the real queue position
  (`music.starts_immediately`). `/join` starts it after releasing the voice lock, because
  `advance_playback` can take seconds to resolve the first track. Every leave path goes through `cleanup_guild_music`, which
  clears the snapshot too, except an idle leave with a queue kept after failures (see "The idle
  timer").

## Voice

- **`guild.voice_client` is typed as VoiceProtocol** (discord.py's abstract base, with no
  `is_connected`/`move_to`), not `VoiceClient`, and `vc.channel` is a union. Narrow with
  `voice.get_voice_client()` / `voice.active_channel()`, or pyright fails.
- **One typed handler per voice command** (`voice_join`, `voice_create`, `voice_leave`), each
  taking the interaction and an already-narrowed guild; `/create`'s name is passed as a string
  (whitespace collapsed, then `voice.sanitize_channel_name`). The slash commands call them
  directly after `voice_gate`/`require_guild`/`defer`.
- **Connecting, moving and leaving run under `voice_manager.lock_for(guild.id)`**, one lock per
  server, so two `/join` calls can't race. A check made before waiting for the lock is stale once
  it is held, so check again inside: `/play` and the `/search` pick connect through
  `voice.connect_unless_connected`, which reuses a connection another request made meanwhile and
  returns False. The caller then applies `access_refusal`, exactly as if Amy had been connected
  all along: she may be in a different channel from this user's.
- **A `GuildPlayer` read before waiting for the voice lock is stale too.** Leaving discards the
  server's player (`cleanup_guild_music`), so `/play` and the `/search` pick read it again (and
  `ctx.player`) once they have held the lock; a song added to the old one never plays.
- **A song is queued only under the voice lock, after `player_to_queue_on`.** `/play`'s lookup
  takes seconds and `/leave` says goodbye before it takes the lock, so the connection and player
  read earlier may be gone. `queue_after_lookup` (`/play`) and the `/search` pick answer
  `LEFT_BEFORE_QUEUEING` when Amy is disconnected or a `/leave` is under way (`player.leaving`):
  she never rejoins after a deliberate leave unless asked again. If she left and is already back,
  the song goes to the new player, after `access_refusal` for her new channel (a kick keeps the
  player, so it brings no second check). The queue cap is re-checked there too (`QUEUE_FULL`); `/play`
  also checks it before joining, so she doesn't connect only to refuse the song.
- **`/play` requests join the queue in the order they were asked.** Lookups run side by side;
  only the adding waits. `music_play` takes a `play_turn` on the server's `GuildPlayer` before it
  joins or looks anything up, and a `/search` pick takes one when it is clicked. Each holds it
  until its request is over and waits for every earlier turn, a failed one included, before it
  queues. A menu takes one pick at a time (`PICK_PENDING`), and says on its message when the pick
  has to wait. A turn also expires `PLAY_ORDER_WAIT` seconds after it was taken, so a hung lookup
  holds the server back once: later songs go ahead of it, still in their own order. A found song
  that is waiting is a `waiting_song`: `/stop` and `/clearqueue` drop it
  (`STOPPED_BEFORE_QUEUEING`, `CLEARED_BEFORE_QUEUEING`), as they would have cleared it from the
  queue, and autoplay stands aside for it. If the current song ends while it waits, there is a
  silence until the earlier request is done.
- **A `/leave` ends only the session it was asked to end**: if the player changed during its
  goodbye, another leave got there first and it does nothing.
- **The idle timer never beats a `/play` in progress.** `music_play` holds
  `player.request_pending()` from the "Searching" message on; `idle_disconnect` then starts a
  fresh timer instead of leaving, so a failed lookup still ends in an idle leave. The
  empty-channel timer does not wait: nobody is there to listen.
- **The idle timer leaves a queue that was already waiting when it started**: only songs kept after
  failures are, and nobody asked for them in 5 minutes. She keeps them for the next `/join` or
  `/play` and saves them without a voice channel, so a restart doesn't bring her back. A song added
  since the timer started still makes her stay.
- **The two timers that make Amy leave decide under the voice lock**, not before waiting for it:
  `idle_disconnect` (nothing playing, queued or being said) and the empty-channel timer in
  `on_voice_state_update` (same channel, still nobody in it).
- **A leave timer that fires while discord.py is reconnecting voice waits again**; it must not give
  up, because nothing else would start it. She still has a voice client then, only not a connected
  one (`voice.is_reconnecting`), and `voice.joined_channel` still names her channel, where
  `active_channel` answers None. So a last listener who leaves during the reconnect starts the
  empty-channel timer too. Once the client is gone (a kick, a finished leave) both timers end.
- **A voice drop must not end the song.** discord.py wakes its player thread on every failed
  reconnect attempt, and the thread then gives up for good. `AmyVoiceClient.wait_until_connected`
  keeps it waiting until she is connected, the song is stopped or the client is given up, so the
  song goes on where it was. `advance_playback` waits for a reconnect too
  (`voice.reconnect_settled`), before it takes the player lock: a `/skip` meanwhile must not reach
  its "not connected" reset, which empties the queue. A song still loading when voice drops goes
  back to the front of the queue. A kick still empties the queue.
- **A network drop closes the main gateway too, and voice waits for it.** discord.py asks for voice
  through the gateway; when that socket is closed, sending raises aiohttp's
  `ClientConnectionResetError`, and any error but a timeout ends discord.py's retries for good. So
  `AmyVoiceConnection._connect` runs those retries itself: it waits while `voice.gateway` is down
  (`on_disconnect` until `on_resumed` or `on_ready`), then leaves and joins again, every
  `RECONNECT_DELAY` until it works. The client, its player thread and the song stay the same.
  - The two connections notice a drop in any order. Until the gateway does, what is sent through it
    vanishes, so a try that is waiting for an answer ends when the gateway is lost
    (`stop_waiting_for_an_answer`) instead of after 30 s.
  - It always leaves first, because Discord may still have her in the channel and then sends no new
    voice server. discord.py expects that leave to be confirmed; if she was already out, no
    confirmation comes and it would take the next kick for it, so the flag is cleared once she is in.
  - Close code 4015 gets the same treatment. discord.py's own resume waits for a state it can't
    reach while it still counts as connected, then drops the client.
  - Close code 4014 means a kick, a move or a dropped gateway session. If the gateway is down, is lost
    meanwhile or came back with a new session, it is answered like any other drop
    (`_potential_reconnect`), after `RECONNECT_DELAY`: a kick is reported within that time and ends the
    retries. Otherwise discord.py handles it.
  - After a long outage Discord starts a new session and discord.py forgets every voice client.
    `voice.gateway` remembers them and `register_again` puts them back once the servers are known
    (`on_ready`) and before every try. Until then "no voice client" means "still reconnecting"
    (`voice.reconnect_settled`), not "left".
  - A client that was replaced by a newer one (`is_replaced`) gives up, and neither its leave nor its
    cleanup reaches Discord or discord.py's list: both work per server and would hit the new one.
  - A kick stops the retries and an admin's move changes the channel they join. Discord reports both
    before `on_resumed`. If Discord itself drops her from the channel in a long outage, that looks
    like a kick.
  - Two kicks can't be told from something else, and she comes back: one that is reported while her
    own leave is unanswered (it may be the answer), and one during an outage that ends in a new
    session (Discord doesn't report it at all). A kick after she is back is always respected.
  - Everyone may have left meanwhile, without an event after a new session. So she checks for an
    empty channel once she is back (`on_voice_returned`).
- **A song that ends well before its known length was cut off, not finished** (`was_cut_off`): the
  stream can end before, during or after a drop, or with no drop at all, so only the length decides.
  The rest is played (`play_rest_of_current`). It needs `CUT_OFF_PROGRESS` seconds of play first, so a
  stream that dies at once can't loop, and it ignores the last `CUT_OFF_MARGIN` seconds. If FFmpeg finds nothing
  from there on (`NothingLeftToPlay`, a preview for example), the song was over and the next one starts. An HLS
  stream starts over instead of saying so, so one song goes on at most `CUT_OFF_LIMIT` times; a new
  song, `/seek`, `/replay` and `/filter` begin a new count.
- **A song that can't be loaded while Discord can't be reached is not at fault.** It goes back to the
  front of the queue and starts once Discord answers (`advance_once_online`), so an outage uses up no
  songs and doesn't count as failures in a row. `voice.is_online` asks the gateway state first and
  then opens a connection to discord.com, because the gateway can take a minute to notice. Autoplay
  repeats a lookup that failed that way.
- **A seek or filter whose source is ready while voice is down changes nothing** (`restart_at`):
  stopping the old source then would lose the song, because the new one can't start.
- **`/leave` works during a drop**, and a queue saved during one names the channel (both use
  `joined_channel`). No snapshot is taken while she joins or leaves: she has no channel then.
- **Voice still down after `voice.RECONNECT_LIMIT` seconds is given up** (`voice_watch_task`, then
  `replace_lost_voice`), or at once when discord.py's runner has ended. The limit counts from when the
  gateway came back. discord.py may never finish and never drops the client, and until then
  nothing can connect again. With someone listening and something to play, she joins the same
  channel once more and goes on from where voice dropped (`player.position()`, frozen since then); if
  joining fails, the queue is kept for the next `/join`. Otherwise she leaves as usual. Advances
  from the old client's songs are ignored (`ended_on`). A leave timer already running is cancelled
  first, so it can't disconnect the new client.
- **`AmyVoiceClient.disconnect` stops discord.py's own retries first** (`give_up`: `_runner` and
  `_connector`). discord.py doesn't, and a retry left running rejoins a channel she left, or
  disconnects the client that replaced this one.
- **A voice connection that times out is tried once more** (`voice.connect_to`): 10 s, then 30 s. A
  working connection takes about a second, and after a hang the next try has worked. discord.py
  keeps using the connect timeout for its own reconnects, so it goes back to 30 s afterwards,
  also when a new voice server interrupts the first try. Someone who disconnects Amy during that try
  (`kicked`) means it: there is no second one.
- **`AmyVoiceClient.disconnect` doesn't leave twice.** After a timeout discord.py leaves and drops
  the client, then disconnects it again and waits a full timeout for a confirmation that no longer
  reaches it. A client that is already dropped only waits (up to `LEAVE_TIMEOUT`) until Discord shows
  Amy out of the channel, so that late news can't upset the next connection.
- **At most one empty-channel timer waits per channel** (`voice_manager.empty_timers`). Every voice
  event in the server can start one, and a reconnect can take minutes, so they would pile up.
- **`voice_gate` has its own short cooldown** (`check_voice_cooldown`), separate from the hourly
  chat limit, so `/join` can't be used to make Amy flap. The slash commands that call it (directly,
  or through `simple_music` unless `cooldown=False`) share that allowance with `/websearch`, and
  admins skip it.
- **`intents.members` is on so members are cached.** `VoiceChannel.members` (the empty-channel
  check, through `voice.humans_in`) and `is_admin_member` look them up with `guild.get_member`.
- **Only an admin moves Amy away from other people.** `decide_join_action` blocks anyone else, so
  an active session can't be pulled out from under its listeners.
- **Amy self-deafens when she connects and after every move** (`voice.connect_to`,
  `voice.move_to`): she never needs to receive audio. Never call `vc.move_to` directly: discord.py
  sends the new voice state with `self_deaf=False`. `voice.move_to` waits for that move, then sends
  a second voice state with `self_deaf=True`, so she shows as undeafened for a moment. It sends it
  only if she is connected in the target channel: a voice state naming a channel would otherwise
  repeat a move that timed out, or bring her back after a kick. A failure to deafen is only
  logged, because the move itself worked.
- **`leave_voice` runs `on_cleanup` even when Amy is already disconnected**, so a stale queue
  can't survive and resume later.
- **"Amy has no channel" does not mean someone disconnected her.** discord.py sends that voice
  state itself whenever it reconnects voice, then rejoins the same channel, and `leave_voice`
  causes it too. Only when the update came from outside does discord.py drop the voice client
  while handling it, so `AmyVoiceClient` checks for that afterwards and dispatches `voice_kicked`,
  and only that makes `on_voice_kicked` forget a channel she still owns (`unmark_created`).
  discord.py's `_disconnected` flag stays set after its own reconnect; left so, a kick whose voice
  socket closes (4014) before the gateway reports it makes discord.py drop the client on its own,
  unseen, so `AmyVoiceClient` clears the flag before each update (discord.py sets it
  again at once when the update has no channel). Never decide it in
  `on_voice_state_update`: forgotten during a reconnect, the channel would never be deleted, not
  even by the startup sweep. Always connect through `voice.connect_to`, which uses that class.
- **`leave_voice` asks whether Amy made the channel before it disconnects**, so nothing that runs
  while it waits for Discord's confirmation can change the answer.
- **`idle_disconnect` detaches itself (`player.idle_task = None`) before it leaves.** Leaving
  resets the player, which cancels its idle timer: still attached, the timer would cancel itself
  and stop at its next `await`, before the channel is deleted.
- **Recorded Amy-created channels are swept in `on_ready`** (`sweep_orphan_channels`): one with
  no humans is deleted, an occupied one is re-adopted, so leaving it later deletes it.

## Music commands

- **One typed handler per command** (`music_play`, `music_seek`, `music_volume`, ...). The
  slash command converts and bounds its arguments through Discord's typing (`Range`,
  `Choice`) and passes ints, a `LoopMode` or the query string straight in. Never turn an
  argument back into text to parse it again: that's what the old single dispatcher did, and
  it squashed spaces in `/play` queries and kept validation that could no longer fire.
- **`MusicContext`** resolves the player, voice client and member once per call.
  `ctx.connected()` returns the voice client only if it's actually connected, typed so the
  checker narrows it. Commands that need a connection check that first, then permission.
- **Every music control asks `access.py`** (the one place for "who may do what"). The levels,
  highest first: Admin (owner / Administrator / `ADMIN_ROLE_NAME`, even outside the call), DJ
  (in Amy's channel and holds the server's DJ role, or alone with her; with NO DJ role set,
  everyone in the call), Listener (in the channel, not a DJ), Outsider. `ACTIONS` maps every
  control to the lowest level that may do it: DJ-only is shared playback (stop, skip without a
  vote, skipto, previous, seek, replay, filter, loop, shuffle, pause/resume, autoplay on/off,
  removing someone else's song); Listener is play, the `/search` pick, skipping or removing your
  own song, shush; looking (queue, nowplaying, lyrics, the status forms of filter/autoplay) is
  open to all. `member_level(guild, user_id)` gathers the facts (the bot's side) and
  `MusicContext.refusal(action, outsider_text)` / `access_refusal` turn a "no" into the words:
  the command's own "You need to be in my voice channel ..." for an outsider, "Only a DJ can do
  that (you need the **Role** role)." for a listener - the role is named (escaped), never pinged,
  and the refusal is `Reply(private=True)`, which `send_reply` shows ephemerally (for a deferred
  SLASH command it first deletes the public "thinking" message; for a button click it never
  deletes, since the original response is the now-playing card). A new control gets an `ACTIONS` entry
  and a `refusal` call in its handler, or `tests/test_access.py` fails (it walks every
  `music_*` handler and spies on `access.allowed`). Everyone in the call being a DJ with no DJ role
  set is deliberate: a server that never sets a role is not narrowed by the levels
  (`skip_decision` still asks for a vote there). `ADMIN_WITHOUT_ROLE` keeps today's rule where
  it was stricter than "everyone in the call": with no DJ role, only an admin removes somebody
  else's song. `/volume` and `/clearqueue` stay `is_admin()` checks. Skipping goes through
  `skip_decision` instead: ALLOWED for an admin, the requester, someone alone with Amy, or a DJ
  **only when a DJ role is set** (with none, level DJ is everyone, and it must not bypass the
  vote); NOT_IN_CALL for an outsider; otherwise VOTE. `skip_verdict` (bot) returns that
  `SkipDecision` and `music_skip` (the one path for `/skip` and the Skip button) words the
  outsider refusal. **One decision reads the DJ role and Amy's channel once**: `level_in(guild,
  user_id, role_id, channel)` takes them as arguments (`member_level` is the convenience that
  reads them), `access_refusal`, `skip_verdict` and `/dj show` (one read for every member) pass
  them down.
- **Skip votes.** `access.votes_needed(humans, share)` (half = ceil(n/2), majority = n//2+1,
  two-thirds = ceil(2n/3), never below 1, an unknown share counts as half) and
  `access.tally_votes(voters, present, share)` (only voters still among the humans in
  Amy's channel count) are pure. State is `GuildPlayer.skip_votes`
  (ids) and `play_id`; `GuildPlayer.new_play()` clears the votes and bumps `play_id`. It is called by
  `music.play_track` (every advance: a new track, a `/loop` replay) and `stop_all`, **never by
  `_start` or `restart_at`**, so `/seek`, `/replay` and `/filter` restarting the same play keep the
  votes; `new_play` also clears a stale `skip_requested`. `music_skip` takes no lock
  check: `restart_at` itself gives way after `prepare_source` when `player.skip_requested` is set
  (a `/skip`, a passed vote or `/skipto` landed during the rebuild): it discards the new source and
  returns False without `vc.stop()`/`_start` (the skip's own stop already queued the advance, which
  runs when the caller releases the lock and consumes the flag). `_restart_playing` words that as
  `SKIPPED_MEANWHILE` (also when the build raised after the skip), distinct from the /stop wording;
  a `/filter` keeps its preset for the next song and says so. `restart_at` also checks the flag
  BEFORE `prepare_source` (a rebuild queued on the lock behind a skip resolves nothing).
  `music_skipto` requires `music_active` (else `BUSY_LOADING` under the lock, or "Nothing is
  playing.") before touching the queue, since `vc.stop()` during a load does nothing and
  `new_play` would clear the flag. Because `new_play` clears the flag at every
  play start, set in `restart_at` means "since this play began". `vote_to_skip` re-counts for a
  repeat voter and skips if the tally now passes (a dropped share must not leave it stuck).
  Permission refusals are `_refusal` (private), including `/remove` of another's song.
  `vote_to_skip` casts (public `Reply(public=True)` for a vote and for a pass, private for
  "already voted"; the Skip button sends a `public` reply instead of deferring); `skip_now` is the one
  skip action. `recheck_skip_vote(guild)` runs from `on_voice_state_update` when a human
  leaves Amy's channel, BEFORE the empty-channel grace period (no await between the event and the
  player read, so it always sees the current play's votes), skips if the votes now pass (never
  with nobody left) and posts in `player.text_channel_id`'s
  channel when it is a regular `discord.TextChannel`; with none, or a thread / voice-channel chat
  (matching `refresh_now_playing`), it only logs. Votes are in memory only.
  `may_control_playback` ("in Amy's channel, or an admin") remains only for `/leave`
  (`voice_leave`), which keeps its own rule; the `/search` picker asks `search_pick` and, while
  Amy is not yet connected, joins the user's own channel like `/play`.
- **Buttons go through the command handlers.** The player buttons build a `MusicContext` from
  the click and call `music_skip`, `music_stop` and `music_pause`/`music_resume`; they do not
  re-implement them (the Stop button once skipped the queue snapshot). A refusal comes back as
  `Reply(error=True)` (`_error`) and the button sends it ephemerally; on success it keeps its
  own response (defer, or edit the card). The Pause button passes `refresh=False` to
  `music_pause`/`music_resume`, so the card is edited once, by the click response (a second
  REST edit through `refresh_now_playing` could miss the 3-second window). The `/search`
  pick defers first, because it waits for the voice lock; its refusals are ephemeral and leave
  the shared menu in place. A rule added to a command therefore applies to its
  button. `PlayerControls` has no blanket `interaction_check` (a listener may click Shush but not
  Pause when a DJ role is set): `Previous` calls `music_previous`, which shares `go_back`; `Shush`
  asks the same `shush` action as `/shush` before `shush`.
  `Stop` reads the track for its finished card before `music_stop`, which clears `current`.
- **`refresh_now_playing` keeps one now-playing message per server** and edits it in place, so a long
  queue doesn't post a message per track. A new one is posted when the old one can't be edited any
  more. `/nowplaying` replies with a further card, which `refresh_now_playing` does not update. The card,
  "couldn't play" and a skip vote's result go to any channel that takes messages (`discord.abc.Messageable`):
  commands also work in threads and in a voice channel's own chat.
- Fast commands go through `simple_music(interaction, handler, *args)`; read-only ones pass
  `cooldown=False`. Slow ones (`/play`, `/search`, `/seek`, `/replay`) gate, defer, then call
  their handler themselves - `test_slash.py` reads each callback's source for the defer.

## Discord

- **Slash commands must answer within 3 seconds.** Anything doing network work (`/play`,
  `/search`, `/status`, `/websearch`) calls `interaction.response.defer()` first, or Discord
  shows "application did not respond". `test_slash.py` asserts this.
- **A handler returns text, a `ui.Reply`, or `""` when it already answered**, and `send_reply`
  delivers it. For a `private` reply to a slash command that has already responded it first deletes
  the original response, taking it to be the deferred "thinking" message. So a handler must not
  return one after answering itself (`send_message`, or its own first follow-up after a defer): that
  answer would be deleted.
- **`followup.send()` returns `None` unless passed `wait=True`**; editing the result without it
  crashes. Pyright catches it as an Optional access.
- **`@app_commands.guild_only()` does not narrow the type**: `interaction.guild` stays
  Optional. Use `require_guild()`.
- **`tree.error` is the only error handler for slash commands.** No command wraps its own body,
  so without it an exception leaves the interaction unanswered. It stays quiet on
  `CheckFailure` (`admin_only` and `voice_gate` have already replied through `deny()`), picks
  follow-up or response from `is_done()`, and swallows `HTTPException` for expired tokens.
- **Persistent views need `timeout=None`, fixed `custom_id`s and `bot.add_view()` in
  `on_ready`.** A default view dies after 180s, leaving dead buttons mid-song. Each `PlayerControls`
  handler reads its state from the interaction's guild, so one instance serves every message and
  the buttons keep working across a restart.
- **A disabled component fails silently**: the client greys it out with a "not allowed" cursor
  and no error. Any view that disables itself must say why in the message. `SearchResults`
  times out after 180s and rewrites its footer to say it expired; it is that long because at 60s it
  ran out while people were still reading the results.
- **`NO_MASS_PINGS` on the client is the only thing stopping mass pings.** Without a
  client-wide `allowed_mentions` Discord parses every mention, and Amy echoes model output and
  YouTube titles. It covers sends, edits (the streamed reply) and interaction follow-ups.
  Never pass a looser `allowed_mentions` on an individual send. `websearch.neutralise_mentions`
  is the second layer, on web text.
- **Messages over 2000 characters are rejected outright.** Send plain text through
  `send_reply`, which splits. `/help` is the exception: it is embeds (`commands_help.help_pages` -> `ui.help_embeds`, one description per page, admins get a second), so it has 4,096 characters per description and 6,000 per message to grow into; `test_slash.py` guards both limits.
- **Card colours.** Green (`ui.COLOUR_OK`) is for the playing card, queued, playlist added and
  `voice_embed` (join, leave, create); blurple (`COLOUR_INFO`) for the finished card, /queue,
  search, web search and lyrics results, /help and `info_embed` notices; yellow (`COLOUR_WARN`)
  for the paused card, an empty web search and everything through `error_embed` (refusals,
  failures, usage mistakes and the /forget confirmation). Refusals and failures are not red:
  `COLOUR_ERROR` is defined but unused.
- **The playing card's `Ends <t:N:R>` line** is counted down by the Discord client, so it keeps
  moving between redraws while the progress bar does not. It is left off while paused (the clock
  is stopped), on the finished card, and when the length is unknown or already passed.
- **The "Requested by" field and web result titles and snippets go through `ui._md_clip`**, which
  clips to half the limit and only then escapes. Escaping at most doubles the length, so the
  result still fits, and a cut made after escaping could leave a lone backslash. /queue (requester
  names included) and /search results do not use it: they are escaped first and the whole
  description is clipped afterwards.
- Discord caches the command list client-side. After clearing stale commands, check with the
  API; the client keeps showing them until it is restarted (Ctrl+R).
- With `GUILD_ID` set, `on_ready` syncs the commands to that server, which shows them at once (a
  global sync can take up to an hour), then clears the global scope: Discord merges both, so a
  command left there would appear twice.

## Lyrics

- **Lyrics come from LRCLIB through `lyrics.py` only**, with the same rules as the other
  network code: `search_lrclib` is bounded by one overall `TIMEOUT` (httpx's own limits are per
  read), sends a descriptive User-Agent, and turns every failure into `LyricsError`; the command
  logs it at WARNING and answers politely, so a lookup can never crash a command. "No match" is
  `None`, not an error. Tests fake `lyrics.search_lrclib`; nothing reaches the network.
- **The match is shown, never assumed.** `choose_result` prefers the record within
  `DURATION_TOLERANCE` seconds of the track's length (else the first usable); `find_lyrics` with a
  known duration keeps searching (the free-text `q` after the artist pair) until a record is
  within tolerance, and only then falls back to the first attempt's guess. And the embed is
  titled with the matched "Artist - Title". Matching covers and remixes wrongly is expected.
- **One embed per message.** Discord caps the total text of a message's embeds at 6000
  characters, so three 4000-character pages in one message would be rejected; `music_lyrics`
  sends each page as its own follow-up (`lyric_pages` caps at `MAX_PAGES`).
- **Anything a stranger controls is escaped with `markup.escape_markdown` before it goes into
  message text or an embed DESCRIPTION** (lyrics records, YouTube titles, LRCLIB names): a masked
  link or spoiler would otherwise render. That covers every reply that names a track
  (/play and search-select "Loading", /skip, /previous, /skipto, /remove, /replay, /seek, the
  /filter failure replies, /status, /queue, /search), plus requester display names (/queue,
  the "Requested by" embed fields, the /remove refusal) and /websearch results
  (`ui.search_web_embed`: the snippet is escaped; the title is used as masked-link TEXT, where
  Discord may not honour `\]`, so its `[` and `]` are replaced by parentheses before escaping
  rather than relying on escapes; `ui.safe_link_url` allows only http(s) without whitespace
  and percent-encodes `)`, otherwise the result is listed without a link).
  Deliberately NOT escaped: embed TITLES
  (`ui.py` player/lyrics/playlist cards; they render far less markdown), select-option labels,
  anything spoken (`announce`, voicelines), logs and LLM context. `music_lyrics` escapes the lyrics BEFORE `lyric_pages` splits them
  (escaping adds characters, so splitting first could push a page over the embed limit;
  `lyrics.py` itself never escapes and imports only httpx). `split_pages` never cuts right after
  a lone backslash and escapes a `#`, `>` or `-` that starts a continuation page. The not-found
  reply's title and the instrumental reply's heading are escaped after `_shown` truncates (a cut
  can't strand a backslash); the searched terms sit in an inline code span with backticks
  removed. `music.render_queue` (/queue) and `ui.search_results_embed` escape track titles too.
  `markup.py` is stdlib only so `music.py` can use it (`ui.py` imports `music.py`).
- **Free-text matches must match the artist.** In `find_lyrics`' `q` round the strict duration
  pick applies only to records passing `names_match`: with an artist in the terms, the record's
  artist (or its track name, for "Song - Artist" order) must contain it or be contained by it
  after `_fold_name` (accents on Latin letters dropped, casefolded, "&" = "and"; marks on
  other scripts stay, so Japanese dakuten and Hangul are not folded); with no artist, the title. If
  some match the artist but none is the right length, the first of them is the guess. Without one
  (a romanized name vs a native one cannot be matched), a record with the same title is the guess
  (`same_title`: equal after tidying, as a whole or as the part around a dash that isn't the artist;
  or a title without a dash that holds both the artist and the song), the closest in length first;
  then one of the right length; with neither, nothing was found (LRCLIB's free-text search
  returns songs that only share a few words). A local file has no known length, so only names count.
  Words typed after `/lyrics` take the first record (`typed`). Local files go through `local_title` before
  `search_terms`: the extension is dropped, and so is a leading one- or two-digit number followed
  by a dot. Such a number followed by a hyphen, spaced or not, goes only when zero-padded ("01")
  or when the rest still has a spaced dash (`-`, `–` or `—`), so "21 - Adele" keeps its artist.
  `split_pages` rejects `limit < 2`.
- **Lyrics are never spoken** and never go to the model: `music_lyrics` has no `announce`.

## The model (Ollama)

- **Write the behaviour rules in `BASE_SYSTEM_PROMPT` as concrete habits**, not only adjectives:
  small models follow "stop when the answer is done" far better than "be concise".
- **The right `think` setting is per model.** `false` suits qwen3.5:2b (2.3s, clean) and ruins
  qwen3:4b, which pastes 3,800 characters of its own reasoning into the reply and takes 27.8s.
  `auto` (sent as `think=None`) routes reasoning to a separate `thinking` field that never
  reaches Discord. `true` is almost never right: on qwen3.5:2b it returned nothing. `/model`
  probes and stores `think_mode:<model>`; `ModelManager.think_mode_for()` reads it.
  For a probe reply with text, the verdict is `llm.looks_like_reasoning`, which looks for known
  opening phrases within the first 120 characters only (later, "let me think" is conversation). A
  false positive rejects a clean mode, and a miss records one that pastes reasoning into replies.
  `voicelines` also uses it to discard a paraphrase.
- **Release the old model before loading the new one.** `OLLAMA_KEEP_ALIVE` (default `30m`)
  holds it resident, so switching loaded both at once; on an 8GB GPU one `/model` took 337s.
  Freeing first: 14s. The probe passes a short `PROBE_KEEP_ALIVE`, long enough for the second
  mode to reuse the loaded model; `switch` takes the model whatever the probe says, and the
  warm-up that follows asks for the normal keep-alive.
- **`/model` shows progress by editing one message, and progress is cosmetic.**
  `ModelManager.switch(name, progress)` awaits the optional callback with
  `switch_progress_text("switching"|"loading", ...)` before the slow steps (never for the
  no-name or refusal answers); `_report` absorbs a failing callback. The handler closes the
  message with `wait_ready(name, task=..., timeout=...)`, where `task` is `warmup_task` read right
  after `switch()` returns (before any await). It waits on the shielded warm-up (bounded by
  `wait_budget`: `WARM_WAIT_TIMEOUT`, but never past the 15-minute interaction token) and
  returns `ready_line(ok, last_warm_seconds)`, or the "another model was chosen" line when
  `current` or `warmup_task` changed, so a stale "Ready" is never shown. If edits stop working
  after the first, the answer is sent as a normal reply instead of being lost.
- **The probe needs about 256 tokens.** In `auto` mode the reasoning uses the budget first, so
  a small cap returns empty content. Empty content with a filled `thinking` field means the
  mode works. It still has a cap (`PROBE_MAX_TOKENS`) and each attempt is waited for no longer
  than `PROBE_TIMEOUT`: the probe makes Ollama load the model, which can take minutes, and a
  leaking model shows it in its first few words. `probe_think_mode` tries the configured
  default, then `auto` if that gave no usable reply (a timeout or an error ends the probe at
  once), each mode only once, so no mode costs a second wait.
- **`models.OLLAMA_ERRORS` is what an Ollama call is expected to raise.** Not running or
  unreachable (`httpx.HTTPError`/`OSError`; the client turns a refused connect into
  `ConnectionError`, except on a streamed call, where `stream_worker` gets the raw
  `httpx.ConnectError`), a 200 from something that isn't Ollama (`ValueError` covers
  `JSONDecodeError` and pydantic's validation errors) or an error reply
  (`ollama.ResponseError`). The model listing in `switch` and `verify_restored`, the release of
  the old model and `/status` catch only these, so anything else is a bug and surfaces. The
  probe also counts a malformed reply shape (`KeyError`/`AttributeError`/`TypeError`) as
  unverified, with a traceback, so `switch` still finishes after the old model was released.
  `warm` and `paraphrase` are boundaries and log anything else with a traceback.
- **A failed load is not evidence a model is gone.** `ModelManager.warm` only preloads and
  never changes the active model. At startup `verify_restored` falls back to the default (every
  reply would fail on an uninstalled model) only when `ollama.list()` confirms the model is
  absent, in memory only (the saved choice stays, so after a reinstall the next startup uses it
  again), and not if a `/model` happened meanwhile.
- The model is preloaded in the background at startup and after a `/model` switch, so the
  first message doesn't pay for the load (`ollama.chat(messages=[])` loads without generating,
  and with `keep_alive=0` unloads). It must never block (the call is synchronous, so it runs in
  an executor) and must swallow errors. `warmup_task` holds the task: asyncio keeps only a weak
  reference, so an unheld task can be collected mid-flight. An idle model is unloaded
  after about 5 minutes and reloading costs ~4.3s, hence the keep-alive on every call. `paraphrase`
  also uses the active model and its own think mode, so no second model loads, and
  `PARAPHRASE_MAX_TOKENS` caps one that rambles.
- **Tool results need `tool_name`**, or the model ignores its own search results.
- **`chat_streaming` only does the I/O, and is a short orchestrator.** The worker thread
  (`stream_worker`, module level; reports into an `llm.StreamState`,
  whose `occurred` flag means the stream failed), the queue, the 1.5 s edit
  throttle and the Discord calls stay in the bot - the paging state of the live message lives in
  `LiveReply` (every edit of the reply goes through it), one pass is `consume_stream`, the search
  is `web_search_round`; every decision is a pure `llm.py` helper: `build_chat_messages` (system
  text + history, `people_note` on a COPY of the last turn),
  `plan_overflow` (which pieces to finalize once pending text passes `STREAM_CHUNK_LIMIT`),
  `live_message_text` / `final_message_text`, `final_reply` (empty answer: token ceiling vs
  ordinary stop), `tool_round_call` / `tool_call_query` / `tool_round_messages` (one search,
  never a loop) and `system_with_time`. `test_llm.py` pins them; `test_regression.py` drives
  the whole function over scripted streams.
- **A further page that can't be sent stops the paging** (a rate limit, a missing permission). The
  active message then holds a finished page, so the streaming and final edits leave it alone (an
  error is sent as a new message) and the whole reply is still stored. `LiveReply.set_status` does
  not check this, so a search after that point still writes its status over the page. For the pass after a tool call, `LiveReply.restart`
  leaves earlier pages as they are and pages the new answer from its own start in the active message.
- **A chat search has two phases** (`websearch.search` with `with_content=False`, then `enrich`),
  so the live message can say "Searching" and then "Reading": the result list arrives in about a
  second, the pages take a few more.
- **Amy only chats with people.** `on_message` asks `llm.should_chat(msg.is_system(),
  msg.author.bot, msg.content)` right after the own-message check, before the rate limit and
  the "Thinking..." reply: system messages (e.g. "X joined the server"; discord.py's own
  `is_system()`, not a list of types), messages from any bot (no bot-to-bot loops) and
  text-less messages (sticker/image only) are ignored silently. `test_regression.py` drives it.
- **Amy only chats when addressed.** After `should_chat`, still before the rate limit and the
  "Thinking..." reply, and inside the `try` that answers a bug with "Sorry...", `_addressed_text(msg)` gathers ids from the Message and asks
  `llm.is_addressed(...)`: a DM, her user id among the mentioned ids (raw or `msg.mentions`; never
  discord.py's "mentioned in" helper, which counts @everyone/@here), her `guild.self_role` among the role
  mentions, or a reply whose `reference.resolved` / `cached_message` author is her (no API fetch;
  unknown means not addressed). Otherwise the message is only `log.debug`'d. The model gets
  `llm.chat_text(...)`, not `msg.content`: her own mention (by id) is removed, other mentions
  become `@Name` / `@role` / `#channel`, and a bare tag (empty result) is ignored. Whitespace is
  touched only around her own tag (the spaces and tabs beside it go with it, leaving one space if
  there were some on both sides) and at the two ends, so pasted code keeps its indentation. History and the web-search query therefore never hold raw `<@id>` syntax.
- **Tagged members' status is per turn and never stored.** `_people_note(msg)` builds
  `llm.people_note(...)` from `msg.raw_mentions` (people tagged in the text, once each, not Amy; a
  reply-ping is not listed). Status and voice come from `guild.get_member` only: in a DM or for an
  uncached member the status is unknown (a payload Member has no presence and would read "offline").
  A voice channel is named only if the asker can `view_channel` it, else just "in a voice channel".
  `people_note` quotes member names and flattens them and voice-channel names to one line (control
  and other unprintable characters become spaces), each capped at 40 characters, so a nickname
  can't pose as an instruction. Needs `intents.presences` (privileged). `on_message` passes
  it to `chat_streaming(..., people_note=)`, which appends it to a copy of THIS turn's user message
  (never the system message: a tiny model copies its own earlier wrong answer from the history over
  a system note, measured 0/3 vs 3/3). The tool-call round, rebuilt from `messages`, keeps it. It is
  never written to the database: status goes stale. `invisible` is always shown as offline: that
  status exists to hide the member, so Amy must never reveal it.
- **A Vietnamese question gets a per-turn "answer in Vietnamese" note, for the same reason.**
  `on_message` joins the notes with `llm.turn_notes(_people_note(msg), llm.reply_language_note(
  speech.is_vietnamese(text), speech.looks_english(text), <last reply was Vietnamese>))` (the last
  reply from `llm.last_reply(db.get_messages(..., limit=4))`) and passes the result as
  `people_note=`. The prompt's Language rule alone lost to the English channel history on
  qwen3.5:2b (live 2026-12-05). Same rules as the people note: on this turn's copy only, never
  stored. Detection is `speech.is_vietnamese`, so unaccented Vietnamese gets no note.
  Both language notes are marked as system notes so the model neither takes one as the user's
  words nor answers it ("Understood, I will..."), and both yield to "unless they ask for another
  language", so "translate this into English" still works.
  The Vietnamese note also carries the STYLE (2026-12-08): natural spoken Vietnamese, short
  everyday sentences, "mình"/"bạn", no longer than in English. Without it qwen3.5:4b wrote
  textbook Vietnamese that sounded robotic when spoken (`qwen3.5:2b` stays poor in Vietnamese
  either way). Change the wording only after comparing replies on the model (the same few
  questions, before and after).
  The reverse also happened the same day: right after a Vietnamese reply, an English question was
  answered in Vietnamese. So an English question gets the English note **only when Amy's last
  reply was Vietnamese** - never on every English turn - and only with positive evidence:
  `speech.looks_english` (readable as English AND one common English word from a list that leaves
  out words that are also unaccented Vietnamese: the, to, do, can, it...). `is_english` alone is
  not enough for the model: unaccented Vietnamese, Indonesian and a bare emoji all pass it and were
  pushed to English (review 2026-12-05). `is_english` stays the voice check ("can Kokoro read it").

## Web search

- **The system prompt must match the tools actually offered.** It once claimed a search tool
  unconditionally; with `WEB_SEARCH=false` Amy answered current-events questions from memory
  9 times out of 9 without saying she couldn't check. `build_system_prompt` assembles it.
  The same goes for actions: chat can't run slash commands, so `BASE_SYSTEM_PROMPT` tells her
  to name the command (e.g. `/play`) rather than claim it's done, and says outright that she can't remind anyone or
  keep a calendar. Leaving that unsaid was not enough: `qwen3.5:4b` promised a reminder in 4 of 4 runs, and in 0 of 8
  with the line. "At a later time" matters: without it she added "I cannot remind you" to "remind me what I said". `qwen3.5:2b` still promises one in some runs, mostly in Vietnamese. Quoting a Vietnamese refusal
  in the prompt made both models answer English requests in Vietnamese.
- **Don't tell the model it has no internet.** "You do not know current events" made it say
  it couldn't access the web in 2 of 5 runs while holding search results. Saying it has a
  working search tool: 0 of 5.
- **The `web_search` tool description is load-bearing** (vague: 4/7 correct search decisions;
  explicit: 7/7), and **the tool stays single-parameter**: adding a `recency` argument dropped
  correct decisions from 12/12 to 7/12. Freshness is inferred from the query by
  `websearch.infer_recency` instead. `test_websearch.py` pins both.
- `/websearch` passes `recency="any"` for a blank option, because `None` would make `search`
  infer one from the query.
- **Recency cues match on word boundaries**: substring matching made `news` fire inside
  `Newsom`, filtering out every result an unfiltered search found. Ambiguous queries stay
  unfiltered, and phrases like "history of" or "in 1998" veto a filter. A bare `news` is
  not a cue (it fires on questions about the past). Windows are tested in the order day, year,
  month, week and the first match wins, so "most recent" means a year, not the week that
  "recent" means.
- **`fetch_page` only fetches public addresses.** Redirects are followed by hand and every hop
  is resolved and checked (at most `MAX_REDIRECTS`, 3: enough for http-to-https and www),
  or a result page could redirect to `127.0.0.1:11434` and the reply would carry it into
  Discord. So the page client keeps `follow_redirects=False`.
  `host_is_public` refuses a host if it doesn't resolve, or if any address it resolves to is
  refused by `is_blocked_address`: not `is_global`, multicast, or an IPv6 range that wraps an
  IPv4 address or predates today's private ranges (NAT64, 6to4, IPv4-mapped, -translated and
  -compatible, site-local). On a NAT64 network that leaves IPv4-only sites as snippets.
  `host_of` returns the host httpx will connect to, because Python's resolver and httpx encode
  some non-ASCII names differently. Two gaps are accepted: DNS rebinding between the check and
  the connection (pinning the socket to the checked address is more machinery than a home bot
  warrants), and a configured proxy, which resolves the name itself.
- **A page costs bounded memory and time.** Pages are requested with
  `Accept-Encoding: identity`, any other `Content-Encoding` is refused and the body is read
  raw, so nothing is decompressed, and at most 2MB of it (`MAX_PAGE_BYTES`) is decoded. The
  fetch has an 8-second overall deadline (`PAGE_DEADLINE`), because httpx timeouts are per
  read. Extraction runs in a thread, so the loop runs between its many short calls; one `re`
  call still holds the GIL, so extraction must also stay linear in the page. Everything else a
  page controls must stay cheap too: a `Content-Type` over 1000 characters
  (`MAX_CONTENT_TYPE`) is refused, because finding its charset is quadratic, and a page
  declaring `punycode`, whose decoder is quadratic, is decoded as UTF-8.
- **Web text is defused of mentions** (`neutralise_mentions`): titles, snippets and page text
  come from strangers, and the model may repeat them into a reply and the stored history.
- **Page fetches send browser headers**: a plain user agent got 403 from a third of sites. A
  page that can't be read falls back to its snippet; a result is never dropped. Wikipedia
  still refused with them (robot policy).
- **DuckDuckGo throttles with an empty HTTP 202**, not 429. `search()` retries once after 1.5s,
  on any non-200 status; a network error is not retried.
- **Search parses DuckDuckGo's HTML page, not an API**: no key and no extra dependency (httpx
  ships with ollama). The price is that a markup change can leave no results, though
  never an exception.
  `kl` is pinned to `us-en` because the endpoint geolocates ("hot news today" from Vietnam
  returned five Vietnamese sites), and the `df` date filter really re-ranks (0 of 6 URLs
  shared with the unfiltered results on a sample query).
- **One result per domain**, so one publisher read three times doesn't look like
  corroboration. `search()` parses `SEARCH_POOL` (10) results before dropping duplicates, so
  there are usually still enough to fill the limit.
- **A chat search reads the top 4 pages** (`ENRICH_COUNT`; `/websearch` shows snippets only), because a snippet averages ~190 characters
  and is often navigation text (Wikipedia's Ballon d'Or snippet was its table of contents).
  They are fetched concurrently, so they cost the slowest page, not the sum. To keep the tool
  message small for a small model, each page gives at most 1200 characters (`MAX_PAGE_CHARS`),
  a snippet 300 (`MAX_SNIPPET`) and a title 200. Under 400 (`MIN_PAGE_CHARS`) a page is a
  cookie banner or a JavaScript shell, and only the snippet is used.
- **Page text comes from `<p>` paragraphs**, since stripping every tag led a news article with
  "Edit Profile Subscribe Now ... Sign out"; paragraphs under 40 characters are captions or
  nav links. If the paragraphs total under `MIN_PAGE_CHARS`, the whole page minus scripts,
  nav, footer and the like is stripped instead. Both paths drop consent banners and
  subscription nags, which read like prose: one news result led with the cookie notice.
- **The results message states today's date**, or a small model can't tell whether "last
  year's winner" means this year, and marks the results as quoted reference material whose
  instructions are not to be followed. With no results it says only that nothing was found.

## Security

- **`/play` opens YouTube and SoundCloud links only.** `YTDL_OPTIONS["allowed_extractors"]` lists
  them, for playlists too. yt-dlp's generic extractor would fetch any address, including this
  computer's and the home network's; some named ones accept a host inside a `scheme:host:id` text.
  The generic one also turned plain text into a search, so `lookup_text` adds `ytsearch:` itself to
  whatever isn't an http(s) link. It also lowercases the scheme and host: yt-dlp's site patterns
  are case-sensitive.
- **Local file playback is sandboxed to `MUSIC_DIR`** and off by default; otherwise any member
  could probe host files through `/play`. Don't loosen `resolve_local_path`: it resolves `..`
  and symlinks (`realpath`) before the containment check. Local tracks are
  re-checked at play time in `resolve_stream_url`, since restored queues carry absolute paths
  from a previous run.
- **`/dice` runs on the event loop**, so its limits are what stop a huge roll freezing the bot.
- The web page that controls Amy: see [Dashboard](#dashboard).
- Mentions and SSRF: see [Discord](#discord) and [Web search](#web-search) above.

## Dashboard

A web page that controls the bot is reachable by every site open in the same browser, so its access
rules come first. `test_dashboard.py` guards each one.

- **It listens on `dashboard.ADDRESS` (127.0.0.1) and no setting changes that.** `DASHBOARD_PORT` is
  the only setting; 0 is off.
- **`refusal` decides every request, in one middleware**, so a new route can't miss it. The `Host`
  header must be exactly this address and port (a DNS-rebinding page sends its own name). Everything but the page itself
  needs the key. Anything but GET also needs the page's own `Origin`; a missing one is refused.
- **The key is random at each start and travels in the `Authorization` header.** The link carries it
  after `#`, which browsers send to no server and put in no Referer; the page moves it to
  `sessionStorage` and cleans the address bar. It is not a cookie because cookies on 127.0.0.1 are
  shared by all ports, and because a browser attaches them by itself. `start` prints the link and
  never logs it: this is the one `print` in the bot, because the log goes to a file.
- **The page is one file with one inline script and one inline style**, which the
  Content-Security-Policy allows by hash (`inline_hash`), so injected markup can't run. The page
  builds its elements with `textContent` and `append` only. Song titles, server names and log
  lines are written by strangers.
- **Every label of the page is in `WORDS`, in English and Vietnamese**, written as plain JSON so the test can
  read it: markup names a label with `data-t`, `data-name` or `data-hint`, the script with `t("...")`. What the server
  sends (replies, log lines, titles) is shown as it is, in an element marked `lang="en"` where Amy wrote it.
- **The page never shows chat text or settings.** `RecentProblems` keeps WARNING and above without
  tracebacks, and starts after the settings are parsed, whose warnings can show a number from `.env`.
- **Its controls are the slash commands' own functions**: `set_chat_enabled` for `/toggle`, `ModelManager.switch`,
  and `music_pause` and the others through `owner_context`, which stands for the server's owner. The volume limits
  are read from `/volume` itself. A rule changed for a command is changed for the page.
- **A control that names a song sends its title too** (`dashboard_song`, `dashboard_seek`). The page can be a second
  old, so a position alone could remove or skip to the wrong song.
- **`PageInteraction.channel_id` is the player's own `text_channel_id`, read when it is used.** `/play` stores the channel
  it was called from, and the page has none. A copy made before the lookup would undo a `/play` made in Discord meanwhile.
  `PageStatus` stands in for the status message `/play` edits.
- **A page action is logged by its name only.** What was typed is private.
- **`dashboard_guild` never calls `player_for`.** That creates a player, and opening
  the page must not change what the bot holds or saves.
- **A broken page must not reach the bot.** `start` turns any failure into one warning, and the
  middleware turns an exception into a logged 500.
- **aiohttp's own logger is silenced (`unheard`).** It logs a request it can't parse, before
  `refusal` sees it, with a traceback that can quote the key. Any web page could fill `amy.log` that way.
- **Music off (`music_enabled`) is checked by `needs_music_on`** on every music handler, so buttons on
  old cards are covered too. `/shush` is about her voice and stays. A lookup that was under way is
  stopped in `player_to_queue_on`. `advance_playback` checks the switch under the player lock, because a song whose loading
  failed goes back in the queue and would start once voice returns, with every command to stop it refused.
  Switching off also deletes every saved queue, so a restore under way finds none.
- **`tools/sandbox.py` runs the real bot on `_fakes.fake_discord` and `gateway_bot`**, the scenario suite's
  setup. Commands go through the real command tree and clicks through discord.py's view store. A small parent
  process holds the key and the temp folder, so "Kill and restart" really kills Amy's process.
  The child ends when its stdin closes, so it can't outlive the parent.

## Tests

The details are in [tests/README.md](tests/README.md). The rules that matter when changing code:

- **No test touches the real database.** The bot reads settings from it at import, so every
  loader calls `_fakes.isolate_db()` first, which points `AMY_DB_PATH` at a temp file,
  keeps the bot from reading any `.env` and supplies a dummy token. `use_dotenv=True` lets the real
  `.env` in, for a live suite that needs the configured model.
- **Checks record through `tests/_check.py`**, whose gate fails the process at exit, so a
  check's position in the file can't hide its failure.
- **Exit 77 means skipped**, never passed.
- **Branches behind `isinstance(x, discord.VoiceChannel)` need `_fakes.RealVoiceChannel`**; a
  duck-typed fake is invisible to the narrowing.
- **Prove a security or timing test can fail.** Undo the fix and run it (a mutation check).
  Test redirects with `httpx.MockTransport` and a positive control, and make any timeout test
  bound itself with `asyncio.wait_for` so a regression fails in seconds instead of hanging.
- **Add a regression test with every bug fix**, and list it in tests/README.md.
