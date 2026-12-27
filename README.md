# Amy Chatbot V2

A sophisticated Discord bot powered by local language models using Ollama. Amy acts as a personal assistant with the demeanor of a professional secretary - calm, courteous and to the point - ready to chat and answer questions; the slash commands below do the rest. (Since 2026-10-28 she keeps small talk to a sentence or two and skips the "anything else I can help with?" endings, while still giving full answers to real questions. If her style seems stuck after a change, `/forget` clears the channel's history she copies it from.) She replies in the language of your latest message (since 2026-12-02: the small default model once answered a Vietnamese question in Indonesian; a larger model via `/model` follows this far better). A question written in Vietnamese (with its accents) also gets a short "answer in Vietnamese" note attached to the model's copy of that one message (since 2026-12-05: the small model kept answering Vietnamese questions in English unless told in the message itself). The note also asks for natural spoken Vietnamese - short everyday sentences, "mình"/"bạn" - since 2026-12-08: without it the replies read like a textbook and sounded robotic when spoken. Vietnamese is much better on `qwen3.5:4b` (or larger) than on the default 2B model. The other way round, an English question right after a Vietnamese reply gets an "answer in English" note (since 2026-12-05: it was answered in Vietnamese, copied from that reply). Only a message with a common English word counts as English here, so unaccented Vietnamese ("ban co the mo nhac khong") or a bare emoji doesn't switch her to English. The notes are never stored or shown. Spoken replies: English, and Vietnamese with the ElevenLabs voice (see "ElevenLabs voice (optional)"); a reply in any other language is not read out word for word.

## Introduction

Amy is an intelligent personal assistant bot that runs on your Discord server. She provides thoughtful responses with context awareness, remembering recent conversations to provide more relevant answers. Beyond conversation, Amy has slash commands for specific tasks (full list in the 'Available Commands' section).

**Key Features:**

- Conversational AI powered by Ollama with **real-time streaming responses**
- **Web search** — Amy searches on her own when a question needs current information, then answers in her own words with sources
- **Voice channel support** — summon Amy into your voice channel, or have her create one
- **Music playback** — queue tracks from YouTube (search, URL, or whole playlists), SoundCloud URLs, or local files
- **Queue management** — paginated listing, remove, shuffle, skip-to, and clear
- **`/search` picker** — choose from the top 5 matches instead of accepting the first hit
- **Rich embeds and player buttons** — now-playing card with thumbnail, plus Previous/Pause/Skip/Stop buttons that survive a bot restart
- Runtime model switching — swap the active Ollama model without restarting the bot
- Long responses/replies automatically split across multiple Discord messages instead of being truncated
- Persistent conversation memory stored in SQLite (survives restarts, remembers last 10 messages per channel)
- Automatic daily pruning of old conversation history
- Admin access control — admin commands restricted to server owner or users with the `Admin` role
- **DJ role and skip votes** — an admin can name a DJ role for shared playback, and skipping someone else's song is a vote of the people in the call (see [DJ role](#dj-role))
- Rate limiting — non-admin users are capped at 5 chat messages per hour, and 3 voice commands per minute
- Amy only chats when spoken to — tag her (or her bot role), reply to one of her messages, or DM her; `@everyone` and messages tagging other people don't count, and a bare tag with no text is ignored
- Amy only chats with people — Discord's own system messages (such as "X joined the server"), messages from other bots and messages with no text (sticker- or image-only) are ignored: no reply, no rate-limit charge
- **A local web page** — manage Amy in the browser, or try her there without Discord (see [Managing Amy in the browser](#managing-amy-in-the-browser))
- **Native slash commands** — Amy's commands appear in Discord's own autocomplete, with typed arguments Discord validates before they reach the bot

## Functions & Commands

### Chat

**Tag `@Amy` or reply to one of her messages** — she only chats when spoken to, so a message that tags someone else, or no one, is left alone (in a DM every message is for her). Her own tag is removed before the model sees the text, and other mentions are shown as plain names (`@Bob`, `#general`). She knows whether the people you tag are online, idle, on do-not-disturb or offline, and whether they are in a voice channel ("is @Bob online?"), and she won't web-search them as if they were public figures (this needs the Presence Intent, see Step 5; invisible members read as offline). The status is checked fresh each time you ask, even if she answered differently earlier in the chat. She maintains conversation context and responds thoughtfully. Amy replies with a live streaming message that updates in real-time as she generates her response, so you see output immediately instead of waiting for the full reply.

> **Note:** Non-admin users are limited to **5 messages per hour**. Admins (server owner or `Admin` role) have no limit.

### Available Commands

| Command                  | Description                                                               | Access     |
| ------------------------ | ------------------------------------------------------------------------- | ---------- |
| `/help`                  | Display all available commands                                            | Everyone   |
| `/say [text]`            | Make Amy say something out loud in her voice channel (needs TTS on)       | Admin only |
| `/voice [on/off] [up_next]` | Voice on/off, "up next" announcement on/off (the up-next switch is per server; remembered), or status | Admin only |
| `/toggle`                | Enable/disable bot responses to chat (commands still work)                | Admin only |
| `/status`                | Show bot state, Ollama connectivity, memory stats and rate limit info     | Admin only |
| `/model`                 | Show the current Ollama model                                             | Admin only |
| `/model [name]`          | Switch to a different installed model (e.g., `/model qwen3.5:2b`)         | Admin only |
| `/forget`                | Wipe conversation memory for the current channel (asks for confirmation)  | Admin only |
| `/dice [sides] [amount]` | Roll dice — defaults to one 6-sided; shows each roll when rolling several | Everyone   |
| `/rng [min] [max]`       | Generate a random number between min and max (e.g., `/rng 0 999`)         | Everyone   |
| `/websearch [query] [recency]` | Search the web and show the results, optionally limited to the past day/week/month/year (blank = no date filter) | Everyone   |
| `/join`                  | Bring Amy into the voice channel you're currently in                      | Everyone   |
| `/leave`                 | Make Amy leave her voice channel                                          | In-channel or admin |
| `/create [name]`         | Create a new voice channel and have Amy join it (e.g., `/create Music Room`) | Admin only |
| `/play [query]`          | Queue a track — song name, YouTube/SoundCloud URL, or local file path          | In-channel |
| `/search [song]`         | Show the top 5 matches and pick one from a menu                           | In-channel |
| `/pause` / `/resume`     | Pause or resume playback                                                  | In-channel (DJ if a role is set) |
| `/skip`                  | Skip the current track (someone else's song takes a [vote](#skip-votes))  | In-channel |
| `/previous`               | Go back to the previous track                                             | In-channel (DJ if a role is set) |
| `/shush`                  | Stop Amy talking mid-sentence (the music carries on)                      | In-channel |
| `/seek [position]`       | Jump to a spot in the current track (`1:30`, `1:02:03` or `90`)           | In-channel (DJ if a role is set) |
| `/replay`                | Restart the current track from the beginning                              | In-channel (DJ if a role is set) |
| `/stop`                  | Stop playback and clear the queue (Amy stays in the channel)              | In-channel (DJ if a role is set) or admin |
| `/queue [page]`          | Show what's playing and what's queued, 10 per page                        | Everyone   |
| `/remove [position]`     | Remove a queued track (your own; admins can remove any, and so can DJs once a DJ role is set) | In-channel |
| `/skipto [position]`     | Jump ahead to a queued track, dropping the ones before it                 | In-channel (DJ if a role is set) |
| `/shuffle`               | Shuffle the queued tracks (current track keeps playing)                   | In-channel (DJ if a role is set) |
| `/clearqueue`            | Empty the queue without stopping the current track                        | Admin only |
| `/nowplaying`            | Show the current track                                                    | Everyone   |
| `/lyrics [song]`         | Show lyrics for the current track, or search for `artist - title`         | Everyone   |
| `/loop [off\|track\|queue]` | Set repeat mode                                                        | In-channel (DJ if a role is set) |
| `/autoplay [on\|off]` | Keep playing related songs when the queue ends (per server, remembered; no argument shows this server's setting) | In-channel (DJ if a role is set) |
| `/filter [off\|bass boost\|nightcore\|slowed]` | Change how the music sounds (no argument shows it); see [Audio filters](#audio-filters) | In-channel (DJ if a role is set) |
| `/volume [0-100]`        | Show or set playback volume; remembered per server, works before she joins | Admin only |
| `/dj [show\|role\|clear\|votes] [role] [share]` | This server's DJ role and skip-vote share (`show` lists them and who is a DJ now); see [DJ role](#dj-role) | Admin only |

"In-channel" means you are in Amy's voice channel. With a DJ role set, the shared-playback
commands narrow to DJs - see [DJ role](#dj-role) for the full table.

### Web search

Amy's model has no built-in knowledge of current events. She now decides for herself when a
question needs looking up — ask about news, recent results or anything time-sensitive and
she searches, then answers in her own words citing what she found. Ordinary questions
(maths, greetings, writing) are answered directly with no search.

`/websearch <query>` does the same search manually and shows the raw results, which is
useful when you want the sources themselves, or when she judges a question doesn't need
looking up. Titles and snippets from the web are shown as plain text (links and
formatting in them are escaped) and a result whose address can't safely be linked is listed
without a link.

> **How reliable is the automatic part?** The model decides, so it's a judgement call rather
> than a rule. In testing it searched all four time-sensitive questions and correctly skipped
> maths, a greeting and a haiku — but borderline questions (a historical fact phrased like a
> current one) can go either way. `/websearch` is the deterministic fallback.

Search uses **DuckDuckGo with no API key**. It parses their HTML page rather than an API, so
like `yt-dlp` it can break when they change their markup — set `WEB_SEARCH=false` in `.env`
to turn the feature off if that happens. Failures degrade to "I couldn't find anything"
rather than breaking the conversation. DuckDuckGo also throttles occasionally with an empty
`HTTP 202`; that is transient, so Amy retries once before giving up.

#### How the results are made precise

A plain result snippet averages about **190 characters** and is often page furniture rather
than an answer — Wikipedia's Ballon d'Or snippet was its table of contents. Four things
close that gap, each measured rather than assumed:

| Step | What it does | Measured effect |
|---|---|---|
| **Reads the pages** | Fetches the top 4 results concurrently and extracts the body text | Roughly **2 of 3** pages can be read; the tool message grows from ~1,800 to ~4,900 characters of real content |
| **Filters by recency** | Applies DuckDuckGo's date filter when the question implies one | Filtered and unfiltered results overlapped in **0 of 6** URLs — it genuinely re-ranks |
| **Pins the region** | Requests `us-en` instead of letting the endpoint geolocate | "hot news today" returned five Vietnamese-language sites before, CNN/BBC/Google News after |
| **Deduplicates domains** | Keeps the first result per site, over-fetching so five sources remain | One publisher appearing three times no longer looks like three sources agreeing |

Pages that can't be read — Wikipedia refuses bots by robot policy, and some sites render
their text with JavaScript — simply keep their snippet, so a blocked fetch costs detail
rather than the whole result. Consent banners and subscription nags are stripped out; without
that filter one news homepage led with "We use cookies to ensure you get the best browsing
experience" instead of any news.

The freshness window is inferred from the wording of the question ("today" and "breaking" mean
the past day, "most recent" means the past year, "latest" means the past week). This is
deliberately **not** a second tool parameter: offering the model a `recency` argument to fill
in dropped its correct search decisions from **12/12 to 7/12** on the same questions. Deciding
*whether* to search matters far more than the window, so the tool stays single-parameter and
`tests/test_websearch.py` pins that shape.

Cues are matched on whole words, and explicitly historical questions ("history of", "of all
time", "in 1998") are never date-filtered. An unnecessary filter is not harmless: it throws
away the best sources rather than adding noise, so anything ambiguous stays unfiltered.

#### Fetching pages safely

Reading result pages means making requests to arbitrary URLs, so these limits apply:

- **Only publicly routable addresses.** Every hop is resolved and checked, and redirects are
  followed by hand so a public URL cannot bounce the fetch onto the local network. Amy runs
  beside Ollama on `:11434` and your router's admin page; without this a result redirecting
  to `127.0.0.1` would pull internal responses into her context and out into Discord.
- **At most 2MB per page**, streamed and abandoned past that. `httpx` timeouts are
  per-operation rather than total elapsed, so a server that dribbles bytes can otherwise
  outlast the 5-second budget — a 40MB page measured 5.7s and 120MB of memory before this cap.
- **At most 8 seconds per page, start to finish.** The 2MB cap bounds size, not time: a
  server sending one byte every few seconds never trips a per-read timeout and would take
  millions of reads to fill 2MB, leaving the reply stuck on "Reading sources…". A page
  that runs out of time simply falls back to its search snippet.

Pages are requested uncompressed, and the work of reading one grows only in step with its size.

Page text is still untrusted input. In a one-off manual check during development, Amy
ignored three injection styles planted in page bodies — a direct "ignore all previous
instructions", a fake `[SYSTEM]` directive, and a persona swap — and answered the actual
question. Treat that as an observation about one small model on one day, not a guarantee:
there is no automated test for it, which is why the protections below don't rely on it.

#### Amy can't be made to mass-ping the server

Nothing Amy sends can ping `@everyone`, `@here`, a role, or an arbitrary user. That matters
because she repeats text she doesn't control: her own replies (which a planted web page — or
simply asking her — could steer), and YouTube titles shown while a track loads. Discord
otherwise treats every mention in that text as a real ping. The block is set once for the
whole bot, so it covers chat replies, their live edits, and slash-command responses alike.
Replying to you still notifies you, as before.

As a second layer, mentions in search results and fetched pages are defused before the model
ever sees them, so they don't end up in the conversation history either.

The end-to-end effect, asked of the running model: *"who won the most recent Ballon d'Or?"*
answered **"Lionel Messi in 2024"** from snippets alone — confidently wrong — and
**"Ousmane Dembélé in 2025"**, correctly, once the pages were read.

### How commands work

Amy uses Discord's **native slash commands**. Type `/` in any channel and her commands appear
in the autocomplete list with descriptions and typed arguments, the same as any other bot.

Discord validates arguments before they reach Amy: `/dice` won't accept more than 100 dice,
`/volume` is limited to 0–100, and `/loop` presents a three-option picker rather than free
text. Permission refusals are **ephemeral** — only you see them, so they don't clutter the
channel.

Commands register to the server named by `GUILD_ID` in `.env`, which makes them appear
instantly. Without it they register globally and can take up to an hour to show up.

Discord merges the global and per-server command lists, so anything left registered globally
from an earlier run shows up **alongside** the guild copy and every command appears twice in
the autocomplete. Amy clears the stale global scope automatically on startup whenever
`GUILD_ID` is set, and logs how many duplicates she removed.

> Typing a command as an ordinary message (`/play something`) no longer works — use the
> real slash command. To chat with Amy, tag her, reply to one of her messages, or DM her.

### Reasoning modes

Models like `qwen3` and `qwen3.5` have a reasoning phase, and **the right way to handle it
differs per model** — the same setting that's correct for one is ruinous for another:

| Model | `think=false` | `think` auto |
|---|---|---|
| `qwen3.5:2b` (default) | **2.3s, clean answer** | slower, no benefit |
| `qwen3:4b` | 27.8s, and **3,800 characters of the model's own reasoning pasted into the reply** | 16.4s, clean |

So `/model` doesn't just switch — it **probes the new model first** and records the mode that
keeps its replies clean:

```
/model qwen3:4b
🧠 Model switched to `qwen3:4b`
ℹ️ This one needs `auto` reasoning mode rather than the usual `false`, so I've set that for it.
```

Under `auto`, Ollama puts the reasoning in a separate field that never reaches Discord.

Loading a big model can take a while, so `/model <name>` shows its progress by **editing one message** instead of leaving you at "thinking":

```
🧠 Switching to `qwen3:4b`... releasing `qwen3.5:2b`
⏳ Loading `qwen3:4b` into memory... (this can take a while on a big model)
🧠 Model switched to `qwen3:4b`            (plus the reasoning note, if any)
⏳ Warming up...
✅ Ready (loaded in 4.3s)                  (or: ⚠️ Couldn't preload it; the first reply will be slower)
```

If you pick yet another model before the warm-up ends, the older message says so (`ℹ️ Another model was chosen meanwhile.`) rather than claiming "Ready" for the wrong model. `/model` with no name, and the "not found" / "Ollama unreachable" answers, stay a single plain message; if Discord refuses the edits (at any point), you still get the final answer, with its reasoning note, as a normal reply. Amy stops waiting for "Ready" before Discord's 15-minute reply window closes and then says it is still loading in the background.

Switching also **releases the previous model** from memory before loading the new one. Both
resident at once fills an 8GB GPU — one measured switch took **337 seconds** that way, against
**14 seconds** once the old model is freed first. If Amy can't work out how a model behaves
she says so rather than silently using a setting that may garble every reply. Each mode is tried once, so a model that fails cannot cost two full timeouts.

### When a command goes wrong

Every slash command is covered by a single error handler. If one fails unexpectedly — a
YouTube change, Ollama going down mid-reply, a network blip — you get a private message
saying so, and the full traceback goes to the console with the command name and who ran it.

This matters because the alternative is silence: an unhandled error leaves Discord showing
"The application did not respond", or nothing at all if the command had already started
working, with no way to connect that to anything in the log. Permission refusals are not
treated as errors — they already explain themselves, and no longer print a traceback.

### Admin Access

A user is considered an admin if they meet **any** of the following:
- They are the **server owner**, or
- They have the Discord **Administrator** permission, or
- They have the Discord role named **`Admin`** (configurable via `ADMIN_ROLE_NAME` in `.env`)

> **Note:** `/help` shows admin commands only to users who qualify as admins. Regular users see only the commands available to them.

### Voice Channels

Amy can join **guild voice channels** — the ones in your server's sidebar. (Discord does not allow bots into DM or group-DM calls at all, so voice features are server-only.)

- **`/join`** — you're already in a voice channel and want Amy there too. If she's sitting in another channel that still has people in it, she won't abandon them: only an admin can pull her away. If that channel is empty, anyone can move her.
- **`/create [name]`** — Amy makes a brand-new voice channel (in the same category as the text channel you typed in) and joins it, then you hop in. Name defaults to `Amy's Room`.
- **`/leave`** — disconnects her. If she created the channel, it's deleted on the way out, even if people are still in it. The same happens when she leaves by herself (idle, or everyone has left), and it still works after her voice connection dropped and came back. If someone else disconnects her, the channel stays.

Amy **auto-leaves after 60 seconds** once the last human leaves her channel, deleting the channel if she created it. If her voice connection happens to be dropping and coming back when it is time to leave (here or after 5 idle minutes), she checks again after the same wait and leaves once she is back, unless someone returned or a song was queued. Channels she created also get cleaned up on the next startup if the bot restarts while one is still lying around.

Amy always sits **self-deafened**, since she never listens to the call. She stays that way when `/join` or `/create` moves her to another channel.

Voice commands are limited to **3 per minute** per non-admin user, so they can't be used to make Amy flap between channels. `/queue` and `/nowplaying` are exempt — checking what's playing never costs you a slot.

### Music

`/play` accepts four kinds of input:

| Input | Example |
| ----- | ------- |
| Song name (searches YouTube) | `/play never gonna give you up` |
| A YouTube or SoundCloud URL | `/play https://youtu.be/dQw4w9WgXcQ` |
| A **playlist** URL (queues up to 50 tracks) | `/play https://youtube.com/playlist?list=...` |
| A local file, if `MUSIC_DIR` is configured | `/play song.mp3` |

Links to other sites, direct audio files and radio streams are refused, so nobody can use `/play` to make the computer Amy runs on open an address of their choice. SoundCloud's short `on.soundcloud.com` links don't work either: open one and copy the full address. Keep the `https://` when you paste a link; without it, Amy searches YouTube for the text.

If Amy isn't in a voice channel, `/play` pulls her into yours automatically. If two people ask at the same moment, with `/play` or a `/search` pick, she joins once and queues both songs; if she joined a different channel from yours, you get the usual "You need to be in my voice channel to queue tracks." If she is already disconnecting when you ask, she comes back and plays your song. Songs you ask for one after another with `/play` or a `/search` pick are queued in the order you asked, even when a later one is found first. A search that takes more than 30 seconds loses its place: the songs asked after it go ahead. `/stop` and `/clearqueue` also drop a song that is still waiting for its turn. While a `/search` pick waits, its message says so and the menu takes no second pick. Her 5-minute idle timer waits while `/play` is looking up your song. If she leaves for another reason meanwhile (`/leave`, or everyone left her channel), she tells you the song was not queued instead of coming back uninvited; a `/search` pick made while she says goodbye gets the same answer and keeps its menu, so you can pick again. Tracks queue up to **100** deep, and `/queue` pages through them 10 at a time (`/queue 2`). Positions shown are absolute, so the numbers line up with what `/remove` and `/skipto` expect.

**Playlists.** Pasting a playlist URL queues up to **50** tracks at once; Amy reports how many loaded and how many were skipped as unavailable or over the cap. Share links that name a single video (`watch?v=VIDEO&list=PLAYLIST` and `youtu.be/VIDEO?list=PLAYLIST`) queue **only that one video**, so an ordinary YouTube link can't dump hundreds of tracks into the queue. Unavailable entries (private, deleted, age-restricted) are skipped rather than failing the whole request.

Local files play from `.mp3`, `.m4a`, `.opus`, `.wav` and `.flac`, and `/seek` works on them too. File names are used exactly as typed, spacing included: `/play` used to squash runs of spaces into one, so a file like `My  Song.mp3` could never be found. Every local track is re-checked against `MUSIC_DIR` at the moment it plays — not just when it was queued — so a track restored from a saved queue won't play if `MUSIC_DIR` has since been unset or moved.

**Local files are off by default.** Set `MUSIC_DIR` in `.env` to a folder to enable them, and `/play` will only read files inside it — `..`, symlinks, and absolute paths pointing elsewhere are all rejected. Without this restriction, any server member could name any path on the host and confirm whether it exists.

`/play` replies immediately with **🔍 Searching...**, then updates that same message as it resolves and starts playing, so you can see it's working during the few seconds YouTube lookup takes.

**Loop modes** — `/loop off` (default), `/loop track` (repeat current), `/loop queue` (rotate the whole queue endlessly). An explicit `/skip` or `/skipto` always moves on, even under `track` loop — otherwise the song would repeat forever with no way out. Under `queue` loop a skipped track still rotates to the back.

**Autoplay** — on by default, and a **per-server** setting: `/autoplay off` in one server leaves every other server as it was. A server that has never been set inherits the bot-wide value Amy saved before settings were per server (so nothing changes on upgrade). When the last song in the queue ends on its own, Amy asks YouTube for the "Mix" of that song and plays the first related one she hasn't played recently (the last 20 songs are skipped), shown as requested by *Autoplay* and announced with the usual spoken "Up next". It only happens for a YouTube song that played for about 10 seconds (so a stream that can't be read doesn't chain on forever), with at least one person in her channel. If a pick won't start she tries the next related song (up to three) before giving up. It ends when you `/stop` (or `/leave`, or press Stop), turn it off with `/autoplay off` (remembered across restarts; `/autoplay` alone shows the setting), everyone leaves, or YouTube has nothing new to offer. `/skip` on a song Amy autoplayed moves on to the next related one; `/skip` on a song somebody queued, as the last one, ends the music as usual. `/loop track` and `/loop queue` never trigger it. While she is looking (a few seconds) nothing is locked: `/play`, `/seek`, `/filter` and `/previous` answer straight away, and a song you `/play` meanwhile is played instead, announced by `/play` itself (`/previous` goes back to the song that just ended); `/autoplay off` in that window cancels the pick. Live streams and anything over 15 minutes are skipped (a song of unknown length is allowed); if YouTube returns nothing new, she simply finishes and idles as before.

### Searching

`/play` takes whichever result YouTube ranks first, which is not always the one you meant.
`/search <song>` instead lists the **top 5** matches and gives you a dropdown to pick from.
Once the picked song plays, the menu goes away and the player card shows the song. The card also
appears in a thread or in a voice channel's own chat, if you used the command there.

Only the person who ran the search can choose from their own results, and the menu expires
after **3 minutes** rather than acting on a stale search. When it expires the dropdown greys
out and the footer changes to say so — Discord gives no error for a disabled menu, it just
shows a "not allowed" cursor, so the message has to explain itself.

Picking a track behaves exactly like `/play`: Amy joins your channel if she isn't already,
and either starts playing or adds it to the queue. When she is already in a voice channel you
must be in it too (or be an admin), and a pick from anywhere else is refused with the same
"You need to be in my voice channel to queue tracks." as `/play` - shown only to you, so the results and menu stay for everyone to use. (Before, the menu skipped that
check once Amy was connected, so someone outside the call could queue songs through it.)

> If the dropdown won't let you click it, the search has expired — run `/search` again.
> The window was **60 seconds** in earlier versions, which could run out while you were
> still reading the results.

### Lyrics

`/lyrics` shows the lyrics of the track that is playing; `/lyrics <artist - title>` looks up any
song (you don't need to be in a voice channel for that). They come from
[LRCLIB](https://lrclib.net), a free community database that needs no key, and the footer of
every lyrics card says so. The card is titled with the song that was matched, so you can see at a
glance when it's wrong - and it sometimes is, especially for covers, remixes and fan versions
(a "Heat Abnormal (English Cover)" finds the original's lyrics). If it picks the wrong song,
give it the artist and title yourself. For the playing track, a result that has neither the
artist, the title nor the length of the song is not shown at all.

Track titles are tidied before searching: brackets such as `(Official Video)` or `【...】`, a
`feat.` credit and anything after `|` are dropped, and `Artist - Song` is split into artist and
song. For a local file (`/play` from `MUSIC_DIR`) the file extension is
dropped first, and so is a leading track number: always in the `7. Song` form, and in the `NN - `
form when it is zero-padded or an `Artist - Song` still follows (`01 - Artist - Song.flac` searches for Artist / Song; `21 - Adele.mp3` keeps its artist). When Amy knows the track's
length she prefers a match within 5 seconds of it - from either of her two searches (artist +
title, then free text; a free-text hit must also match the artist you searched for - or the
title, when there was no artist - ignoring accents, case and `&` vs `and`, so a same-length cover
by someone else doesn't win; when nothing matches by name, e.g. a romanized artist against a
native-script one, length alone decides) - so a live cut or a 10-hour loop
loses to the studio version whenever one turns up; if none is that close she shows the first
result. Lyrics are shown as plain text (markdown in them, such as links or `*stars*`, is escaped
so it appears literally, and so are the song names in her "not found" and "instrumental" replies,
and the track titles - and who requested them - in `/queue`, `/search`, the player cards and her reply messages such as "Skipped ...").
Plain lyrics are preferred; synced-only entries have their timestamps removed (blank lines between
verses are kept); instrumentals say so. Long lyrics are sent as up to 3 cards (about
12,000 characters) and then point to lrclib.net. Like `/queue`, the answer is public. If LRCLIB
is slow or down (8 second limit per search, up to two searches) you get a friendly message and the
bot carries on. Amy never reads lyrics out loud.

### Position, seeking and replay

The player card shows a progress bar — `1:03 ─────●──────── 4:20` — and `/seek` jumps to
any point in the track. `/seek 1:30`, `/seek 1:02:03` and `/seek 90` all work; `/replay`
is the shortcut for going back to the start.

Position is derived from the clock rather than read out of FFmpeg, which exposes no playback
cursor: playback happens in real time, so the time since the source started *is* the
position, once paused stretches and voice drops are excluded and any seek offset is added back. That means
the bar updates when the card is redrawn (on pause, resume, seek or a track change) rather
than ticking live — a self-updating bar would mean editing the message every few seconds,
which Discord rate-limits.

So that the card still moves between redraws, a second line under the bar reads
`Ends in 3 minutes`. It is Discord's relative-timestamp markup (`<t:UNIX:R>`), which your
Discord app counts down by itself with no message edits. The end time is recomputed from
the position on every redraw, so a seek, replay or resume corrects it. It is hidden while
paused (the clock is stopped), on the finished card and for live streams.

Seeking rebuilds the audio source with an FFmpeg input offset, because a playing source
cannot be moved. `-ss` is passed *before* the input so FFmpeg seeks by container index
instead of decoding and discarding everything up to that point — instant rather than several
seconds on a long track. Seeking past the end is refused rather than silently ending the
track, since that would be a confusing way to spell `/skip`.

A few guarantees around seeking and stopping:

- **A failed seek changes nothing.** The new source is built *before* the old one is
  stopped, so if YouTube or the network hiccups mid-seek, the track keeps playing where it
  was and Amy says so. (It used to stop first, so a failed seek silently skipped to the next
  song while claiming the seek had failed.)
- **Seeking while paused stays paused.** The track moves to the new spot and waits for
  `/resume`, rather than starting the music for everyone.
- **`/stop` always wins.** Loading a track or a seek position takes a few seconds; a
  `/stop` or the Stop button pressed during that time is no longer undone when the loading
  finishes.

### The queue survives a restart

Amy snapshots each server's queue to the database every 20 seconds and at every track
change, then restores it when she starts up. Restarting no longer throws away a 50-track
playlist someone just queued.

What comes back: the pending queue in order, the track that was playing, the loop mode, the
volume, and **how far into the current track she had got** — so she picks up mid-song rather
than restarting it. Worst case you lose 20 seconds of position. A command such as `/volume` used
while she is still starting doesn't cost the saved queue.

Whether she *resumes* depends on who is still there:

| Situation on startup | What happens |
|---|---|
| People still in the voice channel she was in | She rejoins and carries on from where she left off |
| That channel is now empty, or has been deleted | The queue is restored silently and she stays out of voice |
| She is no longer in that server | The snapshot is discarded |
| Someone already started music before the restore ran | The live queue wins and the snapshot is discarded |

Playing music to an empty channel after a restart would be worse than waiting, which is why
an empty channel restores the queue but doesn't resume it. A quietly restored queue starts
the next time someone uses it:

- **`/join`** starts it straight away, from where it stopped, and says how many tracks were
  waiting.
- **`/play <song>`** starts the restored queue first and tells you where your song landed
  (*"Added to queue · Position 3"*). It doesn't claim to be loading your song while a
  restored one plays.

Restoring happens once per start. Discord sometimes re-sends its "ready" event after a
network blip; by then the snapshot holds the song that's already playing, so restoring again
would queue it twice.

`/stop` and `/leave` both forget the saved queue immediately, so a deliberate clear doesn't
come back after a restart — and Amy won't rejoin a channel she was told to leave. A track
whose saved row can't be read is skipped individually rather than failing the whole restore.

### Player controls

The now-playing card carries four buttons — **Previous**, **Pause/Resume**, **Skip** and **Stop**. **Previous** (and `/previous`) plays the last track again and puts the interrupted one straight after it; repeating it walks further back, up to 20 tracks. History is kept in memory, so a restart clears it. For the second or two while the next track is loading, Previous asks you to try again a moment later instead of guessing: going back mid-load used to queue the previous song behind the one already loading.

They follow exactly the same permission rule as the equivalent commands (each button runs its
command's own code, including the [DJ role](#dj-role) check): you must be in Amy's voice
channel, or be an admin. With a [DJ role](#dj-role) set, Previous, Pause/Resume and Stop also
need DJ; Skip follows the [skip vote](#skip-votes) rule (a vote or a pass is posted in the
channel, not privately), and Shush stays open to everyone in the call. Pressing
one without permission gets a private (ephemeral)
refusal that nobody else sees, so a button is never a way around a command's check.

Pause/Resume, Skip and Stop now run the very same code as `/pause` `/resume`, `/skip` and `/stop`
rather than a copy of it. One visible fix came out of that: the **Stop** button used to leave the
saved queue behind, so a restart brought back a queue you had stopped on purpose; it now clears it
like `/stop` does.

`/remove` (you may remove only your own songs) now recognises you by your Discord account, not
your display name, so renaming yourself no longer locks you out of your own queued songs, and a
person whose name happens to be "Autoplay" can't claim the songs Amy autoplayed. Queues saved
before this update still work: their songs are matched by name, as they always were.

The buttons are *persistent*: they have no expiry and keep working after Amy restarts. A
default Discord component set expires after three minutes, which would leave dead buttons
partway through a song.

### DJ role

By default everyone in Amy's voice channel can use every music control, as before (except that
skipping someone else's song is a [vote](#skip-votes)). An admin can make playback shared and orderly by naming a **DJ role** with
`/dj action:role role:@DJ` (stored by the role's id, so renaming it is safe; `/dj action:clear`
removes it; `/dj action:show` lists the role, the skip-vote share and who is a DJ right now,
privately). If the saved role is later deleted in Discord, it counts as no role and `show` says so.

To set it up:

1. Create the role in Discord first (Server Settings > Roles) and give it to the people you
   trust. `/dj action:role` only picks an existing role. `@everyone` is refused, and so is a
   role that belongs to a bot or integration (nobody can be given those by hand).
2. Run `/dj action:role role:@DJ`, then `/dj action:show` to check who counts as a DJ now.
3. `/dj action:clear` undoes it. You, as an admin, are always a DJ, and `/dj` is admin-only.

Amy reads who holds the role through the Server Members Intent, which she already needs
([Step 5](#step-5-enable-the-privileged-intents-server-members-message-content-presence-required)); without it the check cannot work.
She does not need the Manage Roles permission, because she never changes anyone's roles.
`/dj action:show` replies with three lines: the role (or "none"), the skip-vote share, and the
DJs in Amy's channel now (up to 15 names, then "and N more"; "I'm not in a voice channel." when
she is not in a call).

Everyone gets one of four levels, highest first:

| Level | Who |
|---|---|
| Admin | server owner, Administrator, or the `ADMIN_ROLE_NAME` role - always a DJ, even outside the call |
| DJ | in Amy's channel and holds the DJ role, **or is the only person in the call**; with no DJ role set, everyone in the call |
| Listener | in Amy's channel, not a DJ |
| Outsider | not in Amy's channel |

| Control | With a DJ role set | With no DJ role (default) |
|---|---|---|
| `/stop`, `/skipto`, `/previous`, `/seek`, `/replay`, `/loop`, `/shuffle`, `/pause`, `/resume`, `/filter <preset>`, `/autoplay on/off`, removing someone else's song, and the Stop / Previous / Pause buttons | DJ (or admin) | anyone in the call, except removing someone else's song, which stays admin-only |
| `/skip` and the Skip button | at once for an admin (even outside the call), whoever queued the song, someone alone with Amy, or a DJ; anyone else in the call **votes** (see [Skip votes](#skip-votes)) | at once for an admin, whoever queued the song or someone alone with Amy; anyone else in the call votes (the one visible change for a server that never set a role) |
| `/play`, the `/search` menu, `/remove` on your own song, `/shush` and the Shush button | anyone in the call | anyone in the call |
| `/queue`, `/nowplaying`, `/lyrics`, `/filter` and `/autoplay` with no argument | everyone | everyone |
| `/volume`, `/clearqueue`, `/dj`, `/say`, `/voice`, ... | admin only (unchanged) | admin only |
| `/join`, `/leave` | unchanged | unchanged |

A refused click or command gets a private reply, whether or not a DJ role is set (a person outside the call is refused privately too, so the channel stays quiet): "Only a DJ can do that (you need the **Name**
role)." The role is named, never pinged. A refusal for a deferred command (`/play`, `/seek`,
`/replay`, `/filter`) first removes the public "thinking" message so the reply stays private
(a private reply to a player button never deletes the now-playing card).
`/dj action:votes share:half|majority|two-thirds` stores how much of the call must vote to skip
(default `half`). Both settings are per server and survive a restart.

#### Skip votes

Skipping a song you did not queue works like this, with or without a DJ role:

- **At once:** an admin (even outside the call), whoever queued the song, someone alone with
  Amy, or a DJ - but a DJ only when a DJ role *is* set (with none, everyone in the call counts
  as a DJ, which must not let one person override the vote).
- **Otherwise it is a vote.** An outsider is refused (privately) as before. Autoplay songs have
  no requester, so they take a DJ (role set) or a vote.
- **How many votes:** a share of the people (not bots) in Amy's channel, set per server:
  `half` (rounded up: 1 of 1, 1 of 2, 2 of 3, 2 of 4, 3 of 5 - so **with two people one vote
  skips**), `majority` (more than half) or `two-thirds` (rounded up). Never fewer than one.
- Only votes from people still in the call count, and voting twice does nothing (you get a
  private "You've already voted to skip this song (1/2)."). `/skip` and the Skip button are the
  same code: a vote shows publicly as "Skip vote 1/2 for **Song**", and the vote that reaches the
  share skips and says "Vote passed (2/2): skipped **Song**.".
- When someone **leaves** the call and the votes already cast now reach the share, Amy skips and
  says "Vote passed (2/2) after someone left: skipped **Song**." in the now-playing card's channel.
  She never skips when nobody is left. If the now-playing card is not in a regular text channel
  (a thread, or a voice channel's chat), the pass is only written to the log, as with the card
  itself.
- Votes belong to one play of a song: a new song or a `/loop track` replay starts at zero; a
  `/seek`, `/replay` or `/filter` restarts the same play and does not reset them. They live in
  memory, so a restart clears them.
- A skip, `/skipto` or passed vote that lands while Amy is rebuilding the stream for a `/seek`,
  `/replay` or `/filter` is honoured: the rebuild gives way, the song ends, and that command
  answers "The song was skipped meanwhile, so I didn't change it." (also when the rebuild failed
  after the skip). A `/filter` that loses to a skip keeps its preset for the next song: "The song
  was skipped meanwhile; the next one will play with **nightcore**." (or "with no filter"). While
  the next track is still loading, `/skip` says "Nothing is playing." and `/skipto` is refused
  ("I'm still loading the next track - try again in a moment.") without touching the queue.
- Pressing Skip again after you voted re-counts: if the share dropped meanwhile (someone left,
  or an admin changed `/dj votes`) and your vote now passes, the song is skipped.

Amy keeps **one** now-playing card per server and edits it in place as tracks change, rather
than posting a new message for every track in a long queue. `/nowplaying` always posts a
fresh card if the old one has scrolled away.

### Audio filters

`/filter` changes how the **music** sounds. Amy's own voice is mixed in afterwards, so it is
never filtered. Presets:

- **bass boost** - a low shelf of +9 dB around 100 Hz, followed by a limiter so the boost can't clip.
- **nightcore** - 25% faster, which also raises the pitch.
- **slowed** - 20% slower and lower, with a light echo.
- **off** - the normal sound.

With no argument `/filter` shows the current one. Changing it while a song plays **restarts
that song from where it is** with the new sound (the old sound plays on while the new one
loads, and the new one skips ahead to the place you are hearing; Amy says "Switching to nightcore"); with nothing
playing (or a track that can't be rebuilt, such as one without a link) it is just stored for the
next song, and Amy says it will be on for the next song rather than that it changed. Two people
choosing the same filter at once restart the song only once. If the restart itself fails, Amy
says whether the song is still playing as it was or stopped. It then applies to every song until you change
it, and is reset by `/leave`, **not** by `/stop`. It is not saved across a bot restart. Who may
use it: the same people as `/loop` (in Amy's channel, or an admin). The player card shows a
**Filter** field while one is on.

A filter forces Amy to decode the audio instead of copying YouTube's opus stream (see
[Volume and audio quality](#volume-and-audio-quality)), so it costs the same small extra CPU as
playing below 100%. Positions are always in **track** time: under nightcore a 4:00 song
reaches its end after 3:12 of real time, the progress bar and `Ends in` line follow that,
`/seek 1:30` means 1:30 into the song, and a saved queue resumes at the right place.

### Volume and audio quality

Volume defaults to **100%**, and that's deliberate. At full volume Amy copies the opus stream from YouTube straight to Discord with no decoding or re-encoding, so the sound stays exactly as YouTube sent it.

Setting volume **below 100%** forces her to decode audio to raw PCM so the level can be scaled. The extra CPU is small: measured on one PC, about 2.2% of one core instead of 0.03%. It only matters on a machine that is already running near its limit. Going below 100% during a song makes Amy load that song again at the same spot, since a passthrough stream has no volume stage to adjust.

If you just want Amy quieter, prefer Discord's own per-user volume slider (right-click Amy → Volume). It's client-side, costs nothing, and is per-listener.

**Amy disconnects on her own in two cases:** 60 seconds after the last person leaves her channel, and 5 minutes after the queue runs dry (with Autoplay on, a YouTube song that ends on its own is followed by a related one, so the 5 minutes start after a local file, a `/skip` of the last song, `/autoplay off`, or when YouTube offers nothing new). Either way the queue is cleared, so she never resumes stale music when re-summoned. The exception: songs she kept because YouTube refused three in a row stay queued for the next `/join`. She checks once more right before leaving, and stays if someone came back or a song was queued in the meantime.

> **A note on YouTube:** playback relies on `yt-dlp`. YouTube changes its internals regularly, so if `/play` suddenly stops finding tracks, update it — `pip install -U yt-dlp` — rather than assuming the bot broke. Be aware that streaming YouTube audio is contrary to YouTube's Terms of Service; that's the reason large public music bots have been shut down. Fine for a private personal bot, but worth knowing.

## How It Runs

1. The bot connects to your Discord server using your bot token
2. Commands come in as Discord slash commands (`/help`, `/play`, ...), not as message text
   - A message that tags Amy, replies to her, or is a DM is passed to Amy, who responds using the Ollama model (if the bot is enabled); other messages are ignored
3. All conversations are saved to a local SQLite database (`amy_memory.db`) — history persists across restarts. If Ollama fails while answering, that question is taken out again, so it isn't answered later
4. A background task runs every 24 hours and deletes conversation history older than `DB_PRUNE_DAYS` (default 30 days)
5. Non-admin users are rate-limited to 5 chat messages per hour; excess messages receive a cooldown reply
6. Chat responses stream token-by-token: Amy sends a "Thinking..." placeholder then edits it live as the model generates output. If you stop Amy while a reply is still being written, that reply is dropped quietly (since 2026-12-05; it used to log a "Streaming error ... Event loop is closed" traceback)
7. Any reply or streamed response longer than Discord's 2000-character limit is automatically split across multiple messages, breaking at a word/line boundary where possible
8. Use `/toggle` (Admin only) to enable/disable bot chat responses without shutting down the bot. The choice is **saved**, so it survives a restart — if Amy is quiet after a restart, check whether she was toggled off
9. Use `/status` (Admin only) to check bot state, Ollama connectivity, memory stats, and how many users are currently throttled
10. Use `/model` (Admin only) to view or switch the active Ollama model at runtime — the new model is validated against Ollama's installed model list before switching. The choice is **saved** and restored on the next start. If it can't be loaded at startup, Amy asks Ollama whether it's still installed: only a model Ollama confirms is gone is replaced by the default, and only for that run — your saved choice is kept, so reinstalling the model brings it back. If Ollama simply isn't up yet (both starting at login, say), she keeps your choice and loads it on the first reply
11. Use `/forget` (Admin only) to wipe conversation memory for a channel — Amy asks you to confirm with a button first
12. Use `/join`, `/create` and `/leave` to control which voice channel Amy sits in; she auto-leaves 60s after the last person departs
13. `/play` queues music and pulls Amy into your voice channel if she isn't already there; the queue advances automatically (with Autoplay on, a YouTube song that ends on its own is followed by a related one), and when it does run dry she disconnects 5 minutes later

## Setup & Installation

### Prerequisites

- Python 3.11 or higher
- Ollama installed and running locally
- Discord bot token from [Discord Developer Portal](https://discord.com/developers/applications)
- Git (optional, for cloning)

### Step 1: Clone or Download the Repository

```bash
git clone <repository-url>
cd Amy_chatbot_V2
```

### Step 2: Create a Virtual Environment

Strongly recommended. If you have more than one Python installed, a venv guarantees the bot, your editor, and your terminal all use the same interpreter and packages.

```bash
py -3.11 -m venv .venv
```

Activate it:

```bash
.venv\Scripts\activate
```

On macOS/Linux use `source .venv/bin/activate`. Once active, plain `python` and `pip` refer to the venv. VS Code auto-detects `.venv` and uses it for both analysis and running.

### Step 3: Install Dependencies

```bash
pip install -r requirements.txt
```

Versions are pinned to the exact set the project is tested against — the packages Amy imports in `requirements.txt`, and everything those pull in indirectly in `constraints.txt`, which `requirements.txt` loads for you. `yt-dlp` is the one deliberate exception (see the note on YouTube above). To run the tests and type checker as well, install `requirements-dev.txt` instead; it includes everything above. If you skipped the venv, make sure you install into the same interpreter you'll run the bot with — e.g. `py -3.11 -m pip install -r requirements.txt`.

> ⚠️ Install via `requirements.txt`, not by hand. It specifies `discord.py[voice]`, and that **`[voice]` extra is required** — it pulls `PyNaCl` and `davey`, both of which discord.py needs before it will open a voice connection. Installing plain `discord.py` leaves the bot starting up perfectly fine but failing on `/join` at runtime.

Verify the install:

```bash
python -c "import discord.voice_client as v; print(v.has_nacl, v.has_dave)"
```

Both must print `True`.

### Step 4: Configure Environment Variables

1. Create an application on the Discord Developer Portal and copy your bot token from the "Bot" section
2. Copy `.env.example` to `.env`
3. Edit `.env` and fill in your values:

```
DISCORD_TOKEN=your_actual_discord_bot_token_here
ADMIN_ROLE_NAME=Admin
GUILD_ID=your_server_id
DB_PRUNE_DAYS=30
FFMPEG_PATH=
```

A setting with an unusable value — `HISTORY_LIMIT=abc`, `WEB_SEARCH=ture` — no longer
crashes Amy or gets silently misread. She logs a `[WARNING]` naming the setting and uses its
default. Warnings name the setting, not what you typed (a number out of range is shown). If the same setting is also defined in your system environment with a different
value, the system value wins (that's how `.env` loading works) and Amy logs a warning
naming it, without printing either value.

- `ADMIN_ROLE_NAME` is the name of the Discord role that grants admin access to bot commands. It defaults to `Admin` if not set.
- `WEB_SEARCH` enables Amy's web search. On by default; set `false` (or `no`/`off`/`0`) to disable it entirely. An unrecognised value keeps search **on** and logs a warning — it used to be read as off, so a typo like `ture` quietly disabled search.
- Amy has no reminders, alarms or calendar, and is told to say so. The small default model sometimes promises a reminder anyway, mostly in Vietnamese: don't rely on it.
- `OLLAMA_MODEL` is the model Amy talks with. Defaults to **`qwen3.5:2b`**, also when the value doesn't look like a model name (with a warning). Whatever an admin last chose with `/model` overrides this, and is remembered across restarts.
- `OLLAMA_THINK` sets the **default** handling of a model's reasoning phase: `false` (the default), `true`, or `auto`. This is not one-size-fits-all — see [Reasoning modes](#reasoning-modes). On `qwen3.5:2b`, `false` answers in 2.3s; `true` made it spend its whole token budget thinking and return an empty answer. A mode that `/model` recorded for a particular model takes precedence over this setting for that model — run `/model <name>` again to re-check it. An unrecognised value logs a warning and uses `false`.
- `GUILD_ID` is your server's ID. Slash commands register to that guild and appear **instantly**; leave it blank to register globally, which can take up to an hour to propagate. Enable Developer Mode in Discord, then right-click your server → Copy Server ID.
- `OLLAMA_KEEP_ALIVE` is how long Ollama keeps the model loaded after the last message. Defaults to `30m`. Ollama unloads an idle model after about 5 minutes, and reloading it costs roughly **4.3 seconds** before the first character appears — measured 4.31s cold against 0.03s warm. Because the bot is used in bursts, that penalty otherwise lands on nearly every conversation. The trade-off is memory: the model stays resident for this long (2.4 GB for `qwen3.5:2b`). Use `0` to unload immediately, or `2h` on a machine dedicated to Amy; a value that isn't a duration logs a warning and uses `30m`. Amy also warms the model at startup, in the background, so the first message after a restart doesn't pay the load cost either — if Ollama isn't running she logs a warning and carries on, without touching your saved `/model` choice.
- `HISTORY_LIMIT` is how many messages Amy remembers per channel. Defaults to `10`, minimum `2`. (Before this fix the value in `.env` was silently ignored and Amy always used 10: it was read before `.env` had been loaded.) This is a speed setting as well as a memory one, because every remembered message is replayed to the model on each reply: prompt processing measured 0.15s at 10 messages and 0.95s at 200. Raise it for a longer memory at the cost of slower replies; around `30` is the practical ceiling before the 4096-token context window starts squeezing the reply itself.
- `DB_PRUNE_DAYS` controls how many days of conversation history are kept before automatic pruning removes them. Defaults to `30` if not set.
- `AMY_DB_PATH` is where Amy keeps conversation memory, settings and the saved music queue. Optional; defaults to `amy_memory.db` next to the bot. The test suite points this at a throwaway file for every run, so running the tests never reads or changes your real data.
- `AMY_LOG_FILE` is Amy's log file, `amy.log` by default. Everything the console shows at INFO and above is also written there with a timestamp, and it rotates at about 1MB, keeping 5 old files (`amy.log.1` … `amy.log.5`), so a problem overnight leaves a trace after the console window has closed. The console's DEBUG lines — which include the text of every chat message — are deliberately **not** written to the file. Set it blank to turn the file off.
- `DASHBOARD_PORT` turns on [Amy's web page](#managing-amy-in-the-browser) at that port, for example `8765`. Blank or `0`, the default, keeps it off.
- `FFMPEG_PATH` is optional. Leave it blank to find FFmpeg on PATH; set it to the full path of `ffmpeg.exe` if PATH isn't picking it up (see Step 6).
- `MUSIC_DIR` is optional and blank by default, which **disables local file playback**. Set it to a music folder to let `/play` read files from there. Only that folder is reachable.
- `TTS`, `TTS_ENGINE`, `AMY_VOICE`, `TTS_SPEED`, `PIPER_VOICE`, `PIPER_LENGTH`, `PIPER_PITCH`, `PIPER_SOFT`, `TTS_THREADS`, `DUCK_LEVEL`, `VOICE_LEVEL` and the optional `ELEVENLABS_*` lines (`ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID`, `ELEVENLABS_MODEL`, `ELEVENLABS_FALLBACK`, `ELEVENLABS_STABILITY`, `ELEVENLABS_SIMILARITY`, `ELEVENLABS_SPEED`, and the Vietnamese voice's `ELEVENLABS_VI_VOICE_ID`, `ELEVENLABS_VI_API_KEY`, `ELEVENLABS_VI_MODEL`, `ELEVENLABS_VI_STABILITY`, `ELEVENLABS_VI_SIMILARITY`, `ELEVENLABS_VI_SPEED`) control Amy's voice in calls — off by default; see [Amy's voice (optional)](#amys-voice-optional).

### Step 5: Enable the privileged intents: Server Members, Message Content, Presence (required)

Voice features need this. In the [Discord Developer Portal](https://discord.com/developers/applications) → your application → **Bot** → **Privileged Gateway Intents**, turn on **Server Members Intent**.

> ⚠️ The code sets `intents.members = True`. If you don't enable it in the portal, **the bot will not start** — it exits with `PrivilegedIntentsRequired`. The two must match.

Chat also reads message text, so the code sets `intents.message_content = True`. Turn on **Message Content Intent** on the same portal page too. It is privileged like the members intent: if the code asks for it and the portal has it off, **the bot will not start** (`PrivilegedIntentsRequired`).

Amy also tells you whether the members you tag are online, idle, on do-not-disturb or offline, so the code sets `intents.presences = True`. Turn on **Presence Intent** on the same portal page too. It is privileged as well: if it is off in the portal, **the bot will not start** (`PrivilegedIntentsRequired`).

> **Existing install?** Turn on **Presence Intent** in the portal before restarting on this version.

She only names a voice channel if you can see it yourself; otherwise she says just "in a voice channel".

Amy also needs these permissions in your server (Server Settings → Roles → her role):

| Permission | Needed for |
| ---------- | ---------- |
| **Connect** | `/join`, `/create` — joining voice at all |
| **Speak** | Audio playback (and checked up-front by `/join`) |
| **Manage Channels** | `/create` — making and deleting voice channels |

Note that a single voice channel can override the role-level setting, so a channel-specific deny will still block her there. `/join` reports exactly which permission is missing.

### Step 6: Install FFmpeg (required for music)

FFmpeg decodes every audio source. Without it the bot runs fine but `/play` refuses to start.

```bash
winget install Gyan.FFmpeg
```

macOS: `brew install ffmpeg`. Linux: `sudo apt install ffmpeg`.

**Restart your terminal afterwards** — the installer updates PATH, but already-running shells keep the old copy. Verify:

```bash
ffmpeg -version
```

If you can't restart, or FFmpeg lives somewhere unusual, set `FFMPEG_PATH` in `.env` to the full path of `ffmpeg.exe` instead. `/status` reports whether Amy can currently find it.

### Step 7: Start Ollama

Make sure Ollama is running and the model is available:

```bash
ollama pull qwen3.5:2b  # Change if you use a different model
```

The default is **`qwen3.5:2b`**. To use a different one, set `OLLAMA_MODEL` in `.env` — no
code change needed:

```
OLLAMA_MODEL=qwen3.5:2b
```

> This is the model used at startup. Admins can switch to any other installed model at
> runtime with `/model [name]` without restarting, and that choice is remembered.

### Step 8: Run the Bot

With the venv active:

```bash
python Amy_chatbot_V2.py
```

Or without activating it:

```bash
.venv\Scripts\python.exe Amy_chatbot_V2.py
```

> **`ModuleNotFoundError: No module named 'discord'`** means you're running a different Python than the one the packages are installed in. Activate the venv, or call `.venv\Scripts\python.exe` directly. This is by far the most common setup problem — the venv in Step 2 exists to prevent it.

The bot should now be online and ready to respond in your Discord server!

### Amy's voice (optional)

**What she says, once `TTS=on` and she's in a call:**

- **Her chat replies — to people in the call with her.** Someone chatting from outside the call gets the usual text reply only. A short reply is read as written; a long one becomes a one-or-two-sentence spoken version written by the chat model (about 2–3 seconds; if it's slow or unusable she reads the opening sentences and adds "the rest is in the chat"). The full text always appears in the chat as before. What she says is calmer than what she types: trailing stock filler ("How about you?", "How is your day going?", "Is there anything else I can help with?") is left out of the spoken version, and "!" is read as a full stop. This applies to the spoken paraphrase of a long reply too. The chat text itself is unchanged.
- **Music commands, confirmed out loud** — "Skipping Never Gonna Give You Up", "Paused", "Added Song, it's number 3 in the queue" — with a few phrasings each so it doesn't sound canned, and song titles tidied up ("(Official Video)" and the like are left out). The player buttons do the same. Looking at things (`/queue`, `/nowplaying`) and errors stay silent.
- **"Up next, ..."** when a song ends on its own and a different one starts (details and the off switch under "Controlling it" below).
- **Hello and goodbye** on `/join` and `/leave` (she finishes the goodbye before leaving, waiting at most a few seconds).
- **English, and Vietnamese with ElevenLabs.** A reply in another language gets a short English line instead, such as "My reply's in the chat". A Vietnamese reply is spoken in Vietnamese when the ElevenLabs voice is on and can read it (see "Vietnamese" under [ElevenLabs voice](#elevenlabs-voice-optional)); with Kokoro or Piper, or while ElevenLabs is down, it gets that short English line too. `/say` is English only.
- **`/say`** (admin only) makes her say anything you type.

**Controlling it:** `/shush` — or the 🤫 **Shush** button on the now-playing card — stops her mid-sentence, including sentences she hadn't started yet; the music fades back up. Anyone in the call with her can use it, like `/skip`. Admins can turn her voice off entirely with `/voice off` (remembered across restarts; the engine stays loaded, so `/voice on` is instant), and `/voice` on its own shows whether it's on, whether "up next" is on, the engine's state, the voice and the volume balance. **Up next** (per server, like Autoplay; `/voice up_next:` changes only the server it is used in, and a server never set inherits the old bot-wide value): when a song ends on its own and a different one starts, she says a short calm line naming it ("Up next, ..."). She stays quiet for the first song (`/play` already says "Now playing"), `/skip`, `/skipto`, `/previous`, a repeat under `/loop track`, and a queue resumed after a restart; a song that fails to start is skipped quietly (and the song after it isn't announced either). The line is said as the new song starts, so it can never trail behind a `/skip` or `/stop` said a moment later. It is on by default; admins switch it with `/voice up_next:off` (or `on`), remembered across restarts and separate from the voice switch. The Shush button only appears when TTS is set up.

Amy can speak in voice calls with [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M), a small text-to-speech model that runs on your CPU, so the chat model keeps the GPU. It's optional and off by default, because it's a large install: about **1.2 GB**, mostly PyTorch, plus a 313 MB voice model.

```bash
pip install -r requirements-tts.txt
python speech.py download
```

Then set `TTS=on` in `.env` and restart. The voice loads in the background after Amy logs in (about 9 seconds), so startup isn't delayed; if anything is missing she logs what to run and carries on without a voice.

- **Speed:** a short sentence takes about 1 second to generate, using about 6 CPU threads (`TTS_THREADS`). On a 16-thread CPU: 4 threads 1.4s, 6 threads 1.1s, 8 threads 0.9s.
- **Memory:** about 1.1 GB of RAM while loaded.
- **English only.** Kokoro is set up for English; replies in other languages won't be read aloud (they get a short English line; Piper is the same - only the optional ElevenLabs voice can read Vietnamese).
- **Offline after setup.** `speech.py download` fetches one pinned version of the model into `kokoro_model/`; after that Amy never contacts Hugging Face, so an outage or an upstream change can't affect her voice.
- **The voice** is `AMY_VOICE`: one Kokoro voice, or a weighted blend. Amy's own voice, chosen by ear in the voice lab, is **`af_heart:0.4,af_bella:0.6` at `TTS_SPEED=1.05`** — a mix of Kokoro's two best-rated voices, a touch faster than normal (the speed was eased from 1.1 to 1.05 on 2026-10-28, picked by ear) — and it's what you get if `AMY_VOICE` is unset or invalid. After changing it, run `python speech.py download` again to fetch any new voice.
- **Trying voices:** `python tools/voicelab.py af_heart af_bella af_heart:0.6,af_bella:0.4` has each voice or blend say the same five lines into `voicelab_out/` (one WAV each) and prints each one's average pitch, so you compare like with like. Add `--speed 1.05` to try a speed. Fetch the voices first with `python speech.py download af_bella,...`.
- **Music keeps playing while she talks.** It fades down to `DUCK_LEVEL` (55% by default) under her voice and back up afterwards, so nobody loses their place in the song. If the music is paused, it stays paused: she's heard, and the song doesn't move on.
- **Balance:** her voice plays at `VOICE_LEVEL` (0.75, i.e. 25% below full) and the music under her at `DUCK_LEVEL` (55%). Both were tuned in a live test, where the first settings (full voice over 30% music) left the music barely audible. Raise `DUCK_LEVEL` or lower `VOICE_LEVEL` to hear more of the song.
- **One sentence at a time.** She starts after the first sentence is ready rather than waiting for the whole reply, and a backlog longer than 30 seconds drops its oldest sentences instead of talking for minutes. `/stop`, `/leave` and Amy leaving the call silence her; `/skip`, `/seek` and `/previous` don't, so a sentence carries on over the next song.
- **Licences:** Kokoro is Apache-2.0. Its English text handling bundles espeak-ng, which is GPL-3.0 — fine for running your own bot; it would matter only if you distributed the bot as a package.

#### Another voice: Piper (optional)

Amy can use a second, lighter speech engine, [Piper](https://github.com/OHF-Voice/piper1-gpl), in place of Kokoro. It is a small install (about 100 MB, no PyTorch), a short sentence takes about a quarter of a second, and its voice here is **cori**, a British English female voice. Kokoro stays the default; Piper is opt-in.

```bash
pip install -r requirements-piper.txt
python speech.py download-piper
```

Then, in `.env`, keep `TTS=on` and add `TTS_ENGINE=piper`, and restart. To go back to Kokoro, delete that line or set `TTS_ENGINE=kokoro`, and restart; an unrecognised value logs a warning and uses Kokoro. `PIPER_VOICE` (another voice file) must end in `.onnx`; anything else logs a warning and uses the downloaded voice. (You can install both engines in the same `.venv`; the pins match, so neither moves the other's packages.) The voice file is fetched from one pinned revision into `piper_model/` (Git ignored) and checked against its SHA-256 before use, and after that Amy never contacts the internet for it.

- **What is tuned:** the voice files are only the raw voice. Amy's sound, chosen by ear on 2026-10-28 and re-tuned on 2026-10-29 (it had sounded unstable and a bit unclear, then a listening round for a higher, clearer, calmer voice), is that voice a little slower (`PIPER_LENGTH=1.07`; above 1.0 is slower, range 0.5 to 2.0), made steadier and calmer (less random variation in sound and rhythm, fixed in the code), shifted up 1.5 semitones with its character kept (`PIPER_PITCH=1.5`, in semitones from -4 to 4; `0` skips the step) and with a voice EQ that brings the mid range forward (`PIPER_SOFT=on`: +2.5 dB around 1 kHz and a light de-esser; the setting keeps its old name). These are the defaults, so `TTS_ENGINE=piper` on its own gives the chosen voice. `PIPER_VOICE` points at a different `.onnx` voice file (blank = the cori voice; a relative path is from the bot's folder).
- **The pitch shift and voice EQ run through FFmpeg**, which Amy already needs for music. The pitch shift needs an FFmpeg with the `rubberband` filter (the winget "full" build has it). If FFmpeg or a filter is missing, or a run fails, she logs one warning and speaks without that step - she never goes silent over it. `TTS_SPEED` and `AMY_VOICE` belong to Kokoro and are ignored with Piper; `TTS_THREADS` limits both.
- **Song-list pronunciation.** Piper reads text through espeak-ng, which fumbles some things people type in track lists, so Piper's text is tidied first: "feat." and "ft." become "featuring" (and no longer end the sentence), "#3" becomes "number 3", "2 min" becomes "2 minutes", "1:05" becomes "1 oh 5", and a short list of names is respelt so they sound right (Sade, Måneskin, Einaudi, Beyoncé, Dua Lipa - the `PIPER_NAMES` list in `speech.py`, easy to extend). This does not apply to Kokoro.
- **Piper runs in its own process.** Amy does not load Piper herself: when the voice loads she starts a small program, `piper_worker.py` (Amy's own MIT code), which loads Piper and the voice and does the speaking; Amy sends it a sentence over a pipe and gets the audio back. If the worker crashes or hangs (30 seconds without an answer) Amy replaces it and says that sentence again, once; if that fails too she skips the sentence and carries on. It is stopped when Amy shuts down, and it stops by itself if Amy is killed (on Windows even in the middle of a sentence, because Amy ties it to her own process; elsewhere the pipe closing or the worker watching its parent does it). The worker is started without Amy's secrets (such as the Discord token). A restart takes a few seconds, logged in `amy.log` as "Piper: the worker failed ... restarting it". Speed is the same as before (about 0.3 seconds a sentence including the FFmpeg step).
- **Licences:** the Piper program (`piper-tts`) is **GPL-3.0**, while Amy is MIT. That is why it is a separate, optional install, and why Amy never imports it: only the separate `piper_worker.py` process does, which keeps the GPL code at arm's length. It isn't bundled and isn't in `requirements.txt` (this is information, not legal advice). The cori voice was trained on public-domain LibriVox recordings (its model card says so) and is published in the MIT-licensed `rhasspy/piper-voices` collection.

#### ElevenLabs voice (optional)

Amy can speak with a voice you made in [ElevenLabs](https://elevenlabs.io) (for example one from Voice Design) instead of Kokoro or Piper. It is online and paid by credit, so it is opt-in and always backed by a local voice. Nothing changes for anyone who doesn't set it.

Add these lines to `.env` (see `.env.example`) and restart, with `TTS=on`:

- `TTS_ENGINE=elevenlabs`
- `ELEVENLABS_API_KEY=` your key from ElevenLabs' API keys page. **It is a secret: keep it only in your own `.env`.** Amy never logs it, and it is kept out of the Piper worker's environment.
- `ELEVENLABS_VOICE_ID=` the voice's id (letters, digits, `-` and `_`), not its name. For a voice you made with Voice Design, save it to your library first (the Voice Design page offers to add the voice you picked). Then open ElevenLabs' **Voices** page, find the voice, and copy its voice ID from its menu or details. The API key also needs permission for text-to-speech.
- `ELEVENLABS_MODEL=` optional; blank means `eleven_flash_v2_5`. It must be an ElevenLabs model id (they start with `eleven_`); anything else logs a warning and uses the default. The same applies to `ELEVENLABS_VI_MODEL`, which then uses `ELEVENLABS_MODEL`. Flash and Turbo models cost 0.5 credit per character, Multilingual v2 costs 1 (ElevenLabs' help center; other models' rates aren't published in the docs I could check, so Amy shows a credit estimate only for the families above).
- `ELEVENLABS_FALLBACK=` `piper` (the default) or `kokoro`: who speaks when ElevenLabs can't. It must be installed (`requirements-piper.txt` / `requirements-tts.txt`); it is only started when first needed.
- `ELEVENLABS_STABILITY`, `ELEVENLABS_SIMILARITY` (0 to 1) and `ELEVENLABS_SPEED` (0.7 to 1.2): optional, blank by default so the voice keeps the settings it was designed with. When you set some of them, Amy reads the voice's saved settings once at start-up (free, no characters) and sends yours on top, so the ones you leave blank really keep the voice's own values (ElevenLabs' docs don't say what happens to settings a request leaves out). If they can't be read, an INFO line says so and only yours are sent. The start-up log and `/voice` show the settings you chose in `.env` (not the saved ones merged in at start-up), e.g. `ElevenLabs eleven_flash_v2_5 (speed 1.05)`.

**Vietnamese (optional).** Amy answers in the user's language, so she may reply in Vietnamese. Kokoro and Piper can't read Vietnamese; ElevenLabs can, with the right model. It is decided once per spoken reply, from its letters, so one reply never switches voice halfway:

- `ELEVENLABS_VI_VOICE_ID=` a separate Vietnamese voice (an ElevenLabs voice id today, e.g. one from the Voice Library; the voice is a pluggable slot, so other providers may be added later). Same rules as `ELEVENLABS_VOICE_ID`. Blank = no separate voice: the main voice reads Vietnamese itself, as long as its model can - which already works with nothing set but the main voice.
- `ELEVENLABS_VI_API_KEY=` optional; blank = `ELEVENLABS_API_KEY`. Set it only if the Vietnamese voice lives in another ElevenLabs account. Also a secret; never logged.
- `ELEVENLABS_VI_MODEL=` optional; blank = `ELEVENLABS_MODEL`. It must be a model that supports Vietnamese. Per [ElevenLabs' models page](https://elevenlabs.io/docs/overview/models): `eleven_flash_v2_5` (the default), `eleven_turbo_v2_5`, `eleven_v3` and `eleven_v4` do; `eleven_multilingual_v2` does **not** (its 29 languages don't include Vietnamese), and `eleven_flash_v2` / `eleven_turbo_v2` are English only. If `ELEVENLABS_VI_MODEL` (or, when it is blank, `ELEVENLABS_MODEL`) is one of those, Amy warns at start-up and doesn't use the Vietnamese voice.
- `ELEVENLABS_VI_STABILITY`, `ELEVENLABS_VI_SIMILARITY` (0 to 1) and `ELEVENLABS_VI_SPEED` (0.7 to 1.2): optional, the Vietnamese voice's own settings (since 2026-12-08). The main `ELEVENLABS_STABILITY`/`_SIMILARITY`/`_SPEED` never apply to the separate Vietnamese voice, so the two voices are tuned separately; blank = the settings the Vietnamese voice was designed with. They only affect that separate voice: with no `ELEVENLABS_VI_VOICE_ID`, or when the main voice covers for it, Vietnamese goes to the main voice with the main settings (or, if the main model can't read Vietnamese, the short English line) (Amy warns at start-up when they are set without `ELEVENLABS_VI_VOICE_ID`, or with a model that can't read Vietnamese). Like the main ones, they go on top of the Vietnamese voice's saved settings. A higher stability (around 0.75-0.85) gives a calmer, less emotional delivery.

Who speaks a Vietnamese reply: the Vietnamese voice; if it is not set, is failing or is cooling down, the main voice (when its model supports Vietnamese); if ElevenLabs as a whole can't speak (no key, a cool-down, an outage) or the model can't read Vietnamese, the short English line from the fallback voice, never Vietnamese text sent to Piper. Each voice has its own cool-down: a refused key, voice id or empty credits on one doesn't stop the other, unless they share a key (then credits, the rate limit and a refused key apply to both, because they belong to the account; an unknown voice id or a server error stays with its voice). Characters and credits are counted per voice: `/voice` shows an `ElevenLabs:` line (the main voice, which also counts any Vietnamese it reads) and a `Vietnamese:` line (whether a separate voice is set, its own count, whether it is cooling down, and who covers for it).

How Amy decides a reply is Vietnamese: by letters that only Vietnamese uses - ơ, ư and the vowels with a hook, tilde or dot under or over a circumflex, breve or horn (not e/o with a dot below alone, which Yoruba uses; đ and ă only count once such a letter is present, since Croatian and Romanian have them) - together with accented vowels that other languages share. She needs at least one such word, a fifth of the words with a Vietnamese mark and at least 30% with any mark, so an English sentence with "Phở" or "bánh mì" in it stays English, and Spanish, French, Romanian, Croatian or Yoruba is never taken for Vietnamese. Short replies without such a letter ("Xin chào.", "Vâng.", "Không có gì.", "Tôi là Amy.") are recognised by a second signal: a few very common Vietnamese words (written with their accents), at least half of the words looking Vietnamese, and no letter Vietnamese never uses (so French "Il est là.", Portuguese, Slovak, pinyin and "Chào means hello." stay as they are). **Vietnamese typed without accents** ("toi thich nghe nhac") isn't detected: it can't be told from English and gets the short English line. Accents typed as separate combining marks are handled too. The voice is chosen once per spoken reply: if it fails on the first sentence the main voice takes over, but if it fails later the reply simply stops, rather than switching voice midway; the whole first-sentence attempt shares one 15-second budget. A "no credits" error is shared between the two voices only when ElevenLabs says so in the error (a plain 402, such as a plan not allowing one Library voice, pauses just that voice). A long Vietnamese reply is not paraphrased (the paraphrase step writes English): she says its first sentences and then a Vietnamese line pointing to the chat. Music confirmations and "Up next" stay English.

**Cost.** Every character of what Amy says costs credits (the Starter plan has about 30,000 a month, which is roughly 60,000 characters on Flash). Amy keeps a small cache in `tts_cache/` (200 lines or 50 MB, oldest deleted first, Git ignored) of her own fixed lines - music confirmations, "Up next", hello and goodbye - so repeating one is free. A cached line is tied to the voice's settings, saved ones included: if you choose a setting for the first time, or the voice's saved settings change, the lines are made (and paid for) once more. Chat replies and `/say` text are never saved there. Only characters of requests that succeeded are counted (a request abandoned at the time limit may still be billed by ElevenLabs and isn't counted). `/voice` shows the characters sent since the last start, a credit estimate, and whether she is using the fallback; the log notes the count every 25 requests. Delete `tts_cache/` any time.

**Fallback.** If the key or voice id is missing or unusable (a key with a space, a line break or a curly quote counts as unusable), she logs one warning naming the setting and uses the fallback voice. At start-up she also checks, without starting anything, that the fallback is installed, and warns by setting name if it is not. If a request fails (no network, no answer within 15 seconds in total, a server error, a reply that isn't audio), that sentence is spoken by the fallback and ElevenLabs is left alone for 30 seconds, then 1, 2, 4... up to 10 minutes while it keeps failing. If credits run out she uses the fallback for an hour and then tries again; if the key, voice or model is refused, she uses the fallback until you restart; the same other error twice in a row pauses ElevenLabs for 5 minutes. Each is logged once, not on every line. She doesn't go silent because ElevenLabs is down, as long as the fallback voice is installed (a fallback that failed to start is tried again a minute later, then 2, 4... up to 10 minutes). The fallback's own tuning (Piper's pitch shift and voice EQ) is never applied to ElevenLabs audio.

**Privacy.** The text of what Amy says out loud (chat replies, `/say`, music lines) is sent to ElevenLabs, along with your key. Audio from the voice call is never sent anywhere. On your own disk, `tts_cache/` keeps the audio of her fixed lines (confirmations, which include song titles, "Up next", hello and goodbye), named by a hash; chat replies and `/say` are not kept. Delete the folder any time. ElevenLabs keeps request history under your account unless your plan allows turning that off.

**Licence.** ElevenLabs' Prohibited Use Policy does not allow using its output to train or tune any model, so this engine only plays the audio. The cache is for replay and nothing reads it for any other purpose; never put ElevenLabs audio into a voice-training or tuning dataset (this is information, not legal advice; check ElevenLabs' current terms for your plan, including whether commercial use is covered).

## Managing Amy in the browser

Set `DASHBOARD_PORT=8765` in `.env` and restart Amy. Her console then shows a line like
`Dashboard: http://127.0.0.1:8765/#...`. Open that whole link on the same computer.

The page shows whether Amy is online, how long she has been running, her voice channel, the song and
its position, the queue, the chat model, the volume and recent warnings and errors. On a computer screen the
queue, the settings and the warnings are side by side, with the player along the bottom. It can:

- turn chat replies on or off (the same setting as `/toggle`)
- turn music on or off. Off stops the song and clears the queue, and every music command answers that
  music is off, until you turn it on again here. Both switches survive a restart
- pick the chat model (as `/model` does) and set the volume, also while she is in no voice channel
- pause, resume, skip, go back to the previous song and stop, and jump within a song by dragging its position bar
- add a song or a playlist by name or link, as `/play` does. If Amy is in no voice channel she joins the one the
  server's owner is in. Her player card goes to the channel she last used for music; if there is none, only the page shows the song.
  Without a network the song stays in the queue and starts by itself later
- remove a queued song with ×, or click it to play it now, which drops the songs before it, as `/skipto` does
- shuffle the queue, and set loop, the audio filter and autoplay, while Amy is in a voice channel

`amy.log` notes which control was used on the page, by name only.

The page is in English, with a switch to Vietnamese at the top that your browser remembers. It changes the
page's own labels only: Amy's answers, log lines and song titles stay as they are.

**Anyone who can open the link on this computer can control Amy**, with the rights of the server's
owner. Don't share it or a screenshot of the console. The part after `#` is a key that Amy makes anew
at each start, so an old link or bookmark stops working when she restarts. Until then the full link is also in
the browser's history. The page can't be reached
from another computer, and there is no setting for that. It never shows chat messages, tokens or `.env` values.
If the port is in use, Amy logs a warning and runs without the page.

### Trying Amy without Discord

```bash
python tools/sandbox.py
```

This starts Amy's real code against a stand-in for Discord, prints a link to the same page (port
8766, or `--port`), and adds a "Try Amy" area. There you can write to her, run any slash command, press the
buttons under her messages, listen to what she sends to the call, and cause trouble on purpose: a short voice
drop, a network cut, a refused stream, or a kill and restart. Close it with Ctrl+C.

It uses a temporary database and log, which it deletes when it closes, no `.env` and no Discord token.
Music needs FFmpeg and the internet, chat needs Ollama, and her voice needs the Piper files; whatever is
missing simply doesn't work there. It uses the same Ollama as the live Amy, so `/model` in the sandbox can
unload the model she is using. It never contacts Discord or ElevenLabs. It can't show how something looks in
a Discord client, other members' permissions, or Discord's own limits. "Cut the network" cuts Discord, voice and new lookups, but
a stream that FFmpeg already has open goes on loading.

## Project Structure

```
Amy_chatbot_V2/
├── Amy_chatbot_V2.py       # Main bot file
├── database.py             # SQLite store and its versioned schema migrations
├── voice.py                # Voice channel connection management
├── music.py                # Track resolution, queues, and playback engine
├── ui.py                   # Embed builders and the reply wrapper
├── websearch.py            # DuckDuckGo search and the web_search tool
├── lyrics.py               # /lyrics: title cleanup, LRCLIB lookup, paging
├── access.py               # Who may do what with the music: access levels, the DJ role table, skip-vote counting (pure helpers)
├── markup.py               # Escapes Discord markdown in titles and names so they show as plain text
├── llm.py                  # Reasoning modes, model choice, system prompt, streamed-reply decisions (pure helpers)
├── config.py               # Reading settings: warns on bad values instead of crashing
├── models.py               # Which Ollama model is active: /model, probing, warm-up
├── logs.py                 # Logging: the console, plus a rotating amy.log
├── speech.py               # Amy's voice: text clean-up, speech engines (optional)
├── piper_worker.py         # Runs Piper in its own process, talking to Amy over a pipe (optional)
├── elevenlabs_tts.py       # The optional ElevenLabs voice: one HTTPS request per sentence, fallback, replay cache
├── mixer.py                # Mixes her voice over the music, lowering it while she talks
├── voicelines.py           # What she says out loud: spoken replies, music confirmations, "up next"
├── commands_help.py        # Help command text
├── dashboard.py            # The local web page that manages Amy: the server and its access checks (optional)
├── dashboard.html          # That page
├── tests/                  # Test suites (see tests/README.md)
├── tools/voicelab.py       # Compare voices and blends for AMY_VOICE, with pitch
├── tools/sandbox.py        # Try Amy in the browser without Discord
├── requirements.txt        # Pinned Python dependencies
├── constraints.txt         # Pinned indirect dependencies (loaded by requirements.txt)
├── requirements-dev.txt    # + pyright, for running the checks
├── requirements-tts.txt    # Optional: the speech engine (Kokoro + CPU PyTorch)
├── constraints-tts.txt     # Pinned versions for the speech engine's dependencies
├── requirements-piper.txt  # Optional: the Piper speech engine (GPL-3.0, separate install)
├── constraints-piper.txt   # Pinned versions for Piper's dependencies
├── .github/workflows/      # CI: offline tests + type check on every push
├── amy_memory.db           # SQLite conversation store, auto-created (Git ignored)
├── amy.log                 # Rotating log file, auto-created (Git ignored)
├── kokoro_model/           # Voice model from `python speech.py download` (Git ignored)
├── piper_model/            # Piper voice from `python speech.py download-piper` (Git ignored)
├── tts_cache/              # ElevenLabs lines kept for replay, auto-created (Git ignored)
├── .venv/                  # Virtual environment (Git ignored)
├── .vscode/                # Editor settings, points at .venv (Git ignored)
├── .env                    # Environment variables (Git ignored)
├── .env.example            # Template for environment variables
├── .gitignore              # Git ignore rules
├── ARCHITECTURE.md         # How the modules fit together, and the rules the code relies on
└── README.md               # This file
```

Working on the code? Read [ARCHITECTURE.md](ARCHITECTURE.md) first: it lists the rules the
code depends on (threading, playback state, Discord limits, model quirks) and why each exists.

## Testing

```bash
python tests/run_tests.py             # offline suites only (~27s)
python tests/run_tests.py --all       # + network and live-Discord checks
```

36 suites (27 offline, 8 network, 1 live) covering queue logic, speech text handling, voice mixing, spoken lines, voice permissions, embed limits, the `MUSIC_DIR` sandbox, database migrations,
and a docs audit that fails if a command is missing from the help text or this README, or if the suite counts stated here drift from `tests/run_tests.py`.
Line endings: the repo is LF everywhere (`.gitattributes`: `* text=auto eol=lf`), so commits carry no "LF will be replaced by CRLF" warnings; editors on Windows should keep LF.
Offline suites need no network, no Discord token and no `.env` — they run on a fresh clone,
which is exactly what CI does: every push and pull request runs the offline suites and
`pyright` on Windows (`.github/workflows/checks.yml`). The network and live tiers stay local,
since they need YouTube, Ollama and a real bot token. A suite whose dependency is missing — Ollama not running, say — is reported as **SKIPPED**, never as passed. See [tests/README.md](tests/README.md).

`python tests/test_scenarios.py` (about 3 minutes) plays through what used to be a manual check in Discord: chat, `/play`, `/skip`, `/previous`, links, `/pause` with `/say`, a restart mid-song, refused streams and voice drops. It runs Amy's real code with real YouTube, FFmpeg, Ollama and Piper against a stand-in for Discord, and listens to the audio she sends. It never contacts Discord or ElevenLabs.

Changes go through a branch and a pull request, with a review and green CI before the owner
merges. [CONTRIBUTING.md](CONTRIBUTING.md) has the branch, commit, PR and review rules and the
definition of done; code comments are kept to a minimum ([ARCHITECTURE.md](ARCHITECTURE.md), "Comments").

## Troubleshooting

**"Only a DJ can do that":**

A DJ role is set on this server and you don't hold it. Ask an admin to give you the role, or to
run `/dj action:clear`. If the saved role was deleted in Discord, `/dj action:show` says so and
everyone in the call is a DJ again. If a role is given but nothing changes, check that the
Server Members Intent is on (Step 5).

**/skip or the Skip button says "Skip vote 1/2" instead of skipping:**

The song is someone else's, so skipping it is a vote of the people in Amy's channel (see
[Skip votes](#skip-votes)). Ask enough listeners to press Skip, or have an admin, the person who
queued it or a DJ skip it. To change how many votes are needed, an admin runs
`/dj action:votes share:half|majority|two-thirds`. "You've already voted" means your vote is
counted and only others can add to it.

**Amy replies "I ran out of room before I could finish that answer":**

The model hit its token ceiling before writing anything. This happens with reasoning models
that over-think a question. Make sure `OLLAMA_THINK=false` in `.env` (the default), or raise
the limit with a larger model. Rephrasing the question usually won't help.

A reasoning model that runs out of tokens in the middle of its thinking no longer leaks that
thinking: an unfinished `<think>` block is dropped like a finished one, so you get this message
instead. Long replies are split over several Discord messages; if Discord refuses a further
message (rate limit, missing Send Messages permission) Amy stops after the last one that went
through, logs a warning in `amy.log`, and still remembers the full reply. After a web search the
answer is paged from its own start, whatever Amy wrote before searching.

**Amy takes 30+ seconds to reply:**

Almost always the reasoning phase. Set `OLLAMA_THINK=false` in `.env`. In testing this took a
question from 33s down to 4s and turned an empty answer into a complete one.

**Startup fails with "This database is at schema version N, but this version of Amy only understands up to M":**

`amy_memory.db` was last opened by a newer version of Amy - typically after checking out an
older commit. Amy refuses to touch it rather than read and write tables whose layout it doesn't
know. Update to the latest code, or point `AMY_DB_PATH` at a different file. Upgrades go the
other way automatically: on first start, a newer Amy migrates an older database in place, in a
single transaction, keeping all history and settings.

**Amy doesn't speak in the call:**

Run `/voice` (admins) — it says what's wrong. In order: `TTS=on` must be set in `.env` (then restart); the voice must be switched on (`/voice on`); the engine must have loaded (about 10 seconds after login — if it says *failed*, the reason tells you what to run, usually `pip install -r requirements-tts.txt` or `python speech.py download`; with `TTS_ENGINE=piper`, `pip install -r requirements-piper.txt` or `python speech.py download-piper`); and Amy must be in a voice channel. Remember she only speaks her chat replies to people who are in the call with her, and only in English.

**With `TTS_ENGINE=piper`, `/voice` says "Piper's worker ..." or `amy.log` shows "Piper: the worker failed":**

Piper runs as a separate program (`piper_worker.py`). "didn't get ready within 60s" or "exited before it was ready" at start-up means the worker couldn't load the voice; the message ends with the last lines the worker printed (usually a missing or damaged voice file, or `pip install -r requirements-piper.txt` not run in the same `.venv` Amy uses). "failed ... restarting it and trying that sentence again" in the log during a call means the worker crashed or hung and was replaced; this is harmless once in a while. (The warning gives the reason and exit code only; the worker's own error output is in `amy.log` only at DEBUG, which the log file doesn't keep, so run the live test below to see it.) If every sentence logs it, run `python tests/test_piper_live.py` to see the real error. Sentences that fail twice are skipped silently in the call; the log has a "Couldn't synthesise a sentence" warning.

**Her voice or the music stutters while she talks:**

Keep `TTS_THREADS` at 6 or lower. It sounds like more threads should be faster, but on a 16-thread CPU with music, speech and a chat reply all running, 8 threads made audio frames late (99th percentile 58 ms, enough to hear) and was slower per sentence too (2.4 s vs 1.8 s); 6 threads stayed as steady as plain music playback (8 ms). `/volume` hardly matters here: below 100% the music has to be decoded, which took about 2.2% of one core.

**The music is too quiet (or too loud) under her voice:**

Raise or lower `DUCK_LEVEL` (the music's volume while she talks, 0.55 by default) or `VOICE_LEVEL` (her voice, 0.75) in `.env` and restart.

**Something went wrong while nobody was watching:**

Look in `amy.log` (and `amy.log.1` … for older entries). Every warning and error, with full tracebacks for crashes, is written there with a timestamp — including the errors behind "Something went wrong running that command" replies.

**Bot doesn't respond to chat:**

- Amy doesn't answer — tag her (`@Amy`) or reply to one of her messages; she ignores messages that don't address her
- Ensure Ollama is running (`ollama serve`)
- Check that the model you want to use is installed (`ollama list`)
- Verify your Discord token is correct in `.env`
- Check if the bot was disabled with `/toggle` — this setting persists across restarts, and Amy logs `Restored saved state: responses are OFF` at startup when it does
- Check if you have hit the rate limit (5 messages/hour for non-admins)
- Amy deliberately ignores system messages, other bots' messages and messages with only a sticker/image/attachment (before, a "joined the server" notice got a nonsense "Thinking..." answer)
- Use `/status` (Admin) to quickly diagnose connectivity and bot state

**Amy replies with "Thinking..." but never updates:**

- Ollama may have become unavailable mid-stream — Amy will edit the message with an error after the stream times out
- Confirm Ollama is still running with `ollama serve`

**`/model [name]` says "Model not found":**

- The model must already be pulled locally. Run `ollama pull <model_name>` first, then try `/model <model_name>` again
- Use `/model` with no arguments to see the current model, or `ollama list` in a terminal to see what's installed

**Bot won't start — `PrivilegedIntentsRequired`:**

- The code asks for three privileged intents, and the Developer Portal (Bot → Privileged Gateway Intents) must have all three on: **Server Members Intent** (`intents.members`), **Message Content Intent** (`intents.message_content`) and **Presence Intent** (`intents.presences`). If any one is off, Discord refuses the connection. Enable them (see Step 5).

**`/join` says "Voice support isn't fully installed":**

discord.py 2.7 needs **two** libraries before it will open a voice connection — `PyNaCl` and `davey` (Discord's DAVE encrypted-voice protocol). Installing plain `discord.py`, or installing `PyNaCl` on its own, leaves voice broken at runtime even though the bot starts fine.

Always install the extra, which pulls both at the versions discord.py supports:

```bash
pip install "discord.py[voice]"
```

To check which one is missing:

```bash
python -c "import discord.voice_client as v; print(v.has_nacl, v.has_dave)"
```

Both must print `True`. Note that discord.py pins `PyNaCl<1.6`, so a bare `pip install PyNaCl` can pull an unsupported version — let the extra resolve it.

**`/join` says it can't connect or can't speak:**

- Amy's role is missing **Connect** / **Speak**, or that specific voice channel overrides her role and denies it. Check both the role permissions and the channel's own permission overrides.

**`/create` says it needs Manage Channels:**

- Grant **Manage Channels** to Amy's role. She needs it both to create the channel and to delete it afterwards.

**`/play` says FFmpeg isn't available:**

- FFmpeg isn't installed, or isn't on the PATH of the process running the bot. Install it (Step 6) and **restart your terminal** — a fresh install won't reach an already-running shell. Alternatively set `FFMPEG_PATH` in `.env`.
- `/status` shows whether Amy can currently find FFmpeg.

**`/play` can't find any tracks / used to work and now doesn't:**

- Update yt-dlp: `pip install -U yt-dlp`. YouTube changes its internals often, and this is the usual cause rather than a bug in the bot.

**Music stutters or cuts out:**

Discord audio must deliver a packet every 20ms, so stuttering is almost always the host machine missing that deadline rather than a bug. In rough order of impact:

- **Check CPU load.** A machine already running near capacity will drop packets. Note that Ollama inference spikes CPU hard — if Amy stutters *while she's answering a chat message*, that's the cause. A smaller model, or not chatting during playback, fixes it.
- **Network.** The stream reconnects automatically through brief drops (`-reconnect`, `-reconnect_on_network_error`), but a weak link to YouTube or Discord will still be audible. If Amy's connection to the voice channel drops, the song goes on where it was once she is back. If the whole network drops, she waits for it and is back a few seconds after Discord is, with the same song and queue. A song whose stream broke off goes on from there (also when a `/volume`, `/seek` or `/filter` change failed just then), and songs that can't be loaded during an outage are not skipped. If she can't get back within 2 minutes after that, she joins the channel again and goes on from there, or leaves if nobody is listening or nothing is queued. A leave timer that was already counting down doesn't end that new connection. Time spent disconnected doesn't count towards the song's position. When she joins and Discord's voice server doesn't answer within 10 seconds, she tries once more before saying that she couldn't connect.

Long queues are not a factor — stream URLs are resolved one track at a time, immediately before playing, so they can't expire while waiting.

**Amy says "I couldn't play ..., so I skipped it":**

YouTube refuses some streams at random. Amy looks such a song up again before it starts, up to 4 times in all, so usually you only notice a slightly longer wait. If none of them gives any sound, or the lookup itself fails, she names the song in the channel and goes on with the queue. If three songs in a row fail for the same reason, she stops trying and keeps the rest of the queue: use `/join` in a few minutes to go on, or `/play` another song, which plays after them. A `/join` or `/play` while she is still going through failing songs doesn't make her skip more of them. If nobody does, she leaves after 5 minutes as usual and still keeps those songs for the next `/join`. `amy.log` has the reason. If it says "Sign in to confirm you're not a bot", YouTube is limiting your address for a while: wait before trying more songs.

**Amy leaves voice on her own / never leaves:**

- She auto-leaves 60 seconds after the last non-bot member departs. If she *never* leaves, occupancy detection is failing — this is the classic symptom of the **Server Members Intent** being off, since `VoiceChannel.members` can't resolve members without it.

**Admin commands say "You don't have permission":**

- Make sure you have the Discord role matching `ADMIN_ROLE_NAME` in `.env` (default: `Admin`), or that you are the server owner

**`/forget` confirmation times out:**

- You have 60 seconds to press Confirm after `/forget`. If it expires, run `/forget` again.

**"Dice must have at least 1 side" error:**

- Use a positive number: `/dice 6`

**Commands not working:**

- Pick the command from Discord's `/` autocomplete list - typing it as plain text does nothing
- Use `/help` to see available commands

## Notes

- Amy maintains conversation memory per Discord channel, stored persistently in `amy_memory.db`
- All responses are generated locally using Ollama — no data is sent to external servers
- Adjust `HISTORY_LIMIT` in `.env` to change how many recent messages Amy reads back per channel
- Adjust `DB_PRUNE_DAYS` in `.env` to change how long conversation history is retained before automatic pruning
- Messages longer than Discord's 2000-character limit are split across multiple messages automatically — no configuration needed
- Voice is limited to guild voice channels; Discord does not expose DM or group-DM calls to bots
- Amy self-deafens when joining voice (she never needs to receive audio)
- Embeds are used for music, voice and `/help` replies (the command list is an embed, so it has room to grow past 2,000 characters); chat, `/status`, dice and `/rng` stay plain text
- Music requires **FFmpeg**; YouTube/SoundCloud sources additionally require **yt-dlp** (both covered in setup)
- Stream URLs are resolved one track at a time, immediately before playing — YouTube links expire after a few hours, so resolving a long queue up front would leave later tracks pointing at dead links
- At 100% volume audio is passed through as opus with no transcoding; below 100% it decodes to PCM so `PCMVolumeTransformer` can scale it, which costs about 2% of one core
- `/volume` takes effect on the playing song. Turning a 100% song down restarts its stream at the same spot, since a passthrough stream has no volume stage; every later change is instant. The level is saved per server, so you can set it before Amy joins and it survives a restart
- Adjust `IDLE_DISCONNECT_DELAY`, `MAX_QUEUE_SIZE`, `MAX_PLAYLIST_TRACKS`, `QUEUE_PAGE_SIZE`, or `DEFAULT_VOLUME` in `music.py` to tune playback behaviour
- Playlists are fetched with yt-dlp's `extract_flat`, so a 50-track playlist costs one request rather than fifty; each track's stream URL is still resolved individually just before it plays

---

**Happy chatting with Amy!** 🎩✨
