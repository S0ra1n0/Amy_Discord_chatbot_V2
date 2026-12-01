"""
What Amy says out loud: spoken confirmations of music commands, and how a chat reply becomes
speech. Pure - no Discord, no Ollama - so every line is testable offline.

Confirmations come in several phrasings picked at random, so a run of commands doesn't sound
canned. They're plain text, generated instantly, never by the model. Track titles are cleaned
first: "Song Name (Official Video) [4K]" is read as "Song Name".
"""
import random
import re
import unicodedata
from typing import Mapping, Optional, Sequence, Tuple

import llm
import speech

# ---- Speakable pieces ---------------------------------------------------------------------------
_BRACKETS = re.compile(r"\s*[\(\[\{][^\)\]\}]*[\)\]\}]")
_TITLE_NOISE = re.compile(r"\b(official|music|lyric|lyrics|audio|video|hd|4k|mv|visualizer)\b",
                          re.I)
MAX_TITLE_CHARS = 60


def speakable_title(title: str) -> str:
    """
    A track title as it should be read aloud. Pure.

    Drops bracketed extras ("(Official Video)", "[4K Remaster]"), anything after " | " or
    a " // " separator, and file extensions; caps the length at a word boundary.
    """
    t = re.split(r"\s+(?:\||//)\s+", title, maxsplit=1)[0]
    t = re.sub(r"\.(mp3|m4a|opus|wav|flac|ogg)$", "", t, flags=re.I)
    t = t.replace("_", " ")                       # file names: "my_song" reads as "my song"
    stripped = _BRACKETS.sub("", t).strip(" -")
    if stripped:
        t = stripped
    t = re.sub(r"\s+", " ", speech.clean_for_speech(t, max_chars=200)).strip().rstrip(".")
    if not re.sub(r"[\W_]+", "", _TITLE_NOISE.sub("", t)):
        return "this one"                         # nothing left but "(Official Video)" etc.
    if len(t) > MAX_TITLE_CHARS:
        cut = t[:MAX_TITLE_CHARS].rsplit(" ", 1)[0]
        t = cut or t[:MAX_TITLE_CHARS]
    return t


def speakable_time(seconds: float) -> str:
    """A position as words: "45 seconds", "1 minute 30", "1 hour 2 minutes". Pure."""
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} hour{'s' if h != 1 else ''}" + (f" {m} minute{'s' if m != 1 else ''}" if m else "")
    if m:
        return f"{m} minute{'s' if m != 1 else ''}" + (f" {s}" if s else "")
    return f"{s} second{'s' if s != 1 else ''}"


def count_of(n: int, thing: str) -> str:
    return f"{n} {thing}{'' if n == 1 else 's'}"


# ---- Confirmations --------------------------------------------------------------------------------
# {t} = speakable title, {n} = a count, {pos} = queue position, {at} = a spoken time,
# {level} = volume percent, {name} = playlist name (or the audio filter's name). Every phrasing must make sense on its own.
LINES = {
    "play_now": ["Now playing {t}.", "Here's {t}.", "Starting {t}."],
    "queued": ["Added {t}. It's number {pos} in the queue.", "{t} is queued, number {pos}.",
               "Got it, {t} is number {pos} in line."],
    "playlist": ["Queued {n} from {name}.", "Added {n} from {name}.", "{name} is queued, {n}."],
    "skip": ["Skipping {t}.", "Skipped.", "Moving on."],
    "previous": ["Going back to {t}.", "Back to {t}.", "Playing {t} again."],
    "pause": ["Paused.", "Pausing the music.", "Music's paused."],
    "resume": ["Resuming.", "And we're back.", "Picking up where we left off."],
    "stop": ["Stopped, and the queue's cleared.", "All stopped.", "Music's off, queue cleared."],
    "shuffle": ["Shuffled {n}.", "Queue shuffled.", "Mixed up {n}."],
    "loop_off": ["Loop off.", "No more repeating.", "Looping's off."],
    "loop_track": ["I'll repeat this song.", "Looping this track.", "This one's on repeat."],
    "loop_queue": ["Looping the whole queue.", "I'll repeat the queue.", "The queue's on repeat."],
    "seek": ["Jumping to {at}.", "Skipping to {at}.", "Moving to {at}."],
    "replay": ["Starting {t} over.", "From the top.", "Playing {t} from the start."],
    "remove": ["Removed {t} from the queue.", "Took {t} out.", "{t} is off the queue."],
    "skipto": ["Skipping ahead to {t}.", "Jumping to {t}.", "On to {t}."],
    "clearqueue": ["Cleared {n} from the queue.", "Queue cleared.", "Emptied the queue."],
    "volume": ["Volume {level} percent.", "Setting the volume to {level} percent.",
               "Volume's at {level} percent."],
    "filter": ["Switching to {name}.", "The {name} filter is on.", "Putting {name} on the music."],
    "filter_off": ["Filter off.", "Back to the normal sound.", "The music's back to normal."],
    # Stored with nothing playing to change: say it applies later, not that the sound changed.
    "filter_later": ["{name} will be on for the next song.", "I'll use {name} from the next song.",
                     "The next song will have {name}."],
    "filter_off_later": ["The filter will be off for the next song.", "No filter from the next song.",
                         "The next song will play as normal."],
    "join": ["Hi everyone!", "Hello! I'm here.", "Hey, good to be here."],
    "leave": ["Bye for now!", "See you later!", "Goodbye, everyone."],
    "up_next": ["Up next, {t}.", "Next up is {t}.", "Here's {t} next."],
    "foreign": ["I've answered that one in the chat.", "My reply's in the chat.",
                "Check the chat for that one."],
}


def confirmation(event: str, values: Optional[Mapping[str, object]] = None,
                 rng: Optional[random.Random] = None) -> str:
    """
    One spoken line for `event`, phrasing picked at random. Pure apart from the RNG, which
    tests pass in seeded. Unknown events raise KeyError - every caller names a fixed event.
    """
    choices = LINES[event]
    line = (rng or random).choice(choices)
    return line.format(**(values or {}))


def should_announce_next(previous: object, next_track: object, *, force_next: bool,
                         going_back: bool, resumed: bool) -> bool:
    """
    Whether a track change deserves a spoken "up next": a song finished on its own and a
    DIFFERENT one starts. Never for the first track (nothing finished; /play already says
    "Now playing"), a /skip or /skipto (`force_next`; they announce themselves), /previous
    (`going_back`), a restored queue picking up mid-track (`resumed`), or a repeat (TRACK
    loop, or a one-song QUEUE loop, hands back the same track object).
    """
    return (previous is not None and next_track is not None and next_track is not previous
            and not force_next and not going_back and not resumed)


# ---- Chat replies --------------------------------------------------------------------------------
# A reply up to this long (after clean-up) is read as written; longer ones are paraphrased.
SHORT_REPLY_CHARS = 200
# A paraphrase longer than this, or one that isn't usable speech, is replaced by the fallback.
MAX_PARAPHRASE_CHARS = 300
REST_IN_CHAT = ["The rest is in the chat.", "There's more in the chat.",
                "I've put the details in the chat."]

# How long to wait for a paraphrase before using the fallback. Measured on qwen3.5:2b with
# the chat model warm: 2.2-3.3s for four long replies.
PARAPHRASE_TIMEOUT = 6.0

# The framing matters. A first version ("turn a chat answer into what you'd say") made the
# model answer the text as if the user had written it ("You're right about lists being
# mutable, though I prefer tuples"), and flipped a fact in another ("rain coming Thursday"
# when the answer said Thursday was the dry day). Telling it the text is its OWN answer and
# to keep every fact fixed both: four of four faithful on the same replies.
PARAPHRASE_SYSTEM = (
    "You are Amy. Below is an answer YOU already wrote in a chat. Say the same answer out "
    "loud, shorter: one or two spoken sentences, at most 40 words. Keep every fact exactly "
    "as written - same numbers, same days, same yes or no. Do not reply to it, do not add "
    "opinions or questions, do not change its meaning. No lists, markdown, links or emoji. "
    "No exclamation marks.")


def paraphrase_request(cleaned: str) -> str:
    """The user message for the paraphrase call: the answer, fenced off as Amy's own. Pure."""
    fence = '"""'
    return f"My written answer:\n{fence}\n{cleaned}\n{fence}\nSay it out loud, shorter."


# Stock closing filler a small model keeps adding however the prompt is worded: offers of help
# and questions thrown back at the listener. Matched against a whole sentence, normalised
# (lower case, no punctuation or emoji), so "Is there anything else I can help with?" matches but
# "Is there anything in the oven?" does not.
_FILLER = re.compile(
    r"(?:and you|how about you|what about you"
    r"|how (?:are|were) you(?: doing| feeling)?(?: (?:today|tonight|now|this \w+))?"
    r"|how (?:is|was|has|s) your (?:day|week|evening|weekend|morning|afternoon|night)"
    r"(?: (?:going|been))?(?: (?:so far|today))?"
    r"|how (?:is|s) (?:it going|everything|life)(?: with you)?(?: today)?"
    r"|(?:(?:is|was) there )?anything(?: else)?(?: (?:that )?(?:i|we) can)?(?: (?:help|assist))?"
    r"(?: (?:you|with))*(?: (?:today|now))?"
    r"|(?:can|may) i (?:help|assist) you(?: with anything(?: else)?)?(?: today)?"
    r"|how can i (?:help|assist)(?: you)?(?: today)?"
    r"|what can i do for you(?: today)?"
    r"|(?:please )?(?:let me know|feel free to ask)"
    r"(?: if (?:you (?:need|have|want)|there(?:s| is)) "
    r"(?:anything(?: else)?|any (?:other )?(?:help|questions?|trouble)|more (?:help|questions?)))?"
    r"|(?:i m|i am) (?:always )?(?:here|at your service)(?: to help)?(?: you)?)")


def _is_filler(sentence: str) -> bool:
    if any(ord(c) > 127 and c.isalpha() for c in sentence):
        return False                      # the patterns are English: never match accented (Vietnamese) text
    plain = sentence.replace("’", "'").replace("'", " ")
    plain = " ".join(re.sub(r"[^a-z ]+", " ", plain.lower()).split())
    return bool(_FILLER.fullmatch(plain))


def calm_reply(reply: str) -> str:
    """
    A chat reply as Amy should SPEAK it, calmer than the text. Pure; the written reply is
    untouched. Drops trailing stock filler (closing offers of help, "How about you?", "How is
    your day going?") - only at the end, and never the first sentence, so something is always
    left - then turns "!" into "." because Piper reads it with extra energy. A real question
    in the middle, or a reply that is only a question, is kept. Call it on CLEANED text: it
    joins sentences with spaces, so on raw markdown it would defeat the line-anchored
    bullet/heading/quote stripping in `speech.clean_for_speech`.
    """
    sentences = re.split(r"(?<=[.!?])\s+", reply.strip())
    while len(sentences) > 1 and _is_filler(sentences[-1]):
        sentences.pop()
    text = " ".join(sentences)
    text = re.sub(r"\?+!+|!+\?+", "?", text)
    return re.sub(r"!+(?!=)", ".", text)       # not the "!" of a spoken "a != b"


REST_IN_CHAT_VI = ["Phần còn lại mình để trong khung chat.", "Bạn xem phần còn lại trong khung chat nhé.",
                   "Chi tiết mình đã ghi trong khung chat."]


def vietnamese_speech(cleaned: str, rng: Optional[random.Random] = None) -> str:
    """
    What to say of a cleaned Vietnamese reply: as written when short, else the opening sentences
    and a Vietnamese pointer to the chat. Never the English paraphrase step: it would rewrite
    the answer in English, and one reply must stay in one language (and one voice).
    """
    if len(cleaned) <= SHORT_REPLY_CHARS:
        return cleaned
    return fallback_summary(cleaned, rng, REST_IN_CHAT_VI)


def plan_reply(reply: str, rng: Optional[random.Random] = None, vi_ok: bool = False) -> Tuple[str, str]:
    """
    How to speak a chat reply. Returns (kind, text):
      ("nothing", "")       - nothing speakable in it
      ("foreign", line)     - not English: a short English line instead (D6)
      ("read", text)        - short enough to read as written
      ("paraphrase", text)  - too long: `text` is the cleaned reply to paraphrase
      ("vi", text)          - Vietnamese, and `vi_ok` (the engine can read it): `text` is final,
                              to be spoken in Vietnamese as one utterance
    Vietnamese when the engine can't read it is "foreign" like any other language. Other
    languages are always "foreign".
    """
    # NFC first: accents typed as base letter + combining mark would split words and read as English.
    reply = unicodedata.normalize("NFC", reply)
    cleaned = calm_reply(speech.clean_for_speech(reply, max_chars=10_000))   # clean first
    if not cleaned:
        return "nothing", ""
    if vi_ok and speech.is_vietnamese(cleaned):
        return "vi", vietnamese_speech(cleaned, rng)
    if not speech.is_english(cleaned):
        return "foreign", confirmation("foreign", rng=rng)
    if len(cleaned) <= SHORT_REPLY_CHARS:
        return "read", cleaned
    return "paraphrase", cleaned


def fallback_summary(cleaned: str, rng: Optional[random.Random] = None,
                     rest: Sequence[str] = REST_IN_CHAT) -> str:
    """
    When paraphrasing is slow or fails: the opening sentences, up to about SHORT_REPLY_CHARS,
    then a pointer to the chat (`rest`: the English phrasings unless told otherwise). Always at
    least one sentence.
    """
    taken = []
    for sentence in speech.split_sentences(cleaned):
        if taken and len(" ".join(taken + [sentence])) > SHORT_REPLY_CHARS:
            break
        taken.append(sentence)
    head = speech.clean_for_speech(" ".join(taken), max_chars=SHORT_REPLY_CHARS)
    return f"{head} {(rng or random).choice(rest)}"


def judge_paraphrase(text: Optional[str]) -> Optional[str]:
    """The model's paraphrase if it's usable speech, else None (use the fallback). Pure."""
    if not text:
        return None
    cleaned = speech.clean_for_speech(llm.strip_think_tags(text), max_chars=10_000)
    if not cleaned or len(cleaned) > MAX_PARAPHRASE_CHARS:
        return None
    if not speech.is_english(cleaned) or llm.looks_like_reasoning(cleaned):
        return None
    return calm_reply(cleaned)      # the model adds "!" and closing offers here too
