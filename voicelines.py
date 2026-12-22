import random
import re
import unicodedata
from typing import Mapping, Optional, Sequence, Tuple

import llm
import speech

_BRACKETS = re.compile(r"\s*[\(\[\{][^\)\]\}]*[\)\]\}]")
_TITLE_NOISE = re.compile(r"\b(official|music|lyric|lyrics|audio|video|hd|4k|mv|visualizer)\b",
                          re.I)
MAX_TITLE_CHARS = 60


def speakable_title(title: str) -> str:
    t = re.split(r"\s+(?:\||//)\s+", title, maxsplit=1)[0]
    t = re.sub(r"\.(mp3|m4a|opus|wav|flac|ogg)$", "", t, flags=re.I)
    t = t.replace("_", " ")
    stripped = _BRACKETS.sub("", t).strip(" -")
    if stripped:
        t = stripped
    t = re.sub(r"\s+", " ", speech.clean_for_speech(t, max_chars=200)).strip().rstrip(".")
    if not re.sub(r"[\W_]+", "", _TITLE_NOISE.sub("", t)):
        return "this one"
    if len(t) > MAX_TITLE_CHARS:
        cut = t[:MAX_TITLE_CHARS].rsplit(" ", 1)[0]
        t = cut or t[:MAX_TITLE_CHARS]
    return t


def speakable_time(seconds: float) -> str:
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
    choices = LINES[event]
    line = (rng or random).choice(choices)
    return line.format(**(values or {}))


def should_announce_next(previous: object, next_track: object, *, force_next: bool,
                         going_back: bool, resumed: bool) -> bool:
    return (previous is not None and next_track is not None and next_track is not previous
            and not force_next and not going_back and not resumed)


SHORT_REPLY_CHARS = 200
MAX_PARAPHRASE_CHARS = 300
REST_IN_CHAT = ["The rest is in the chat.", "There's more in the chat.",
                "I've put the details in the chat."]

PARAPHRASE_TIMEOUT = 6.0

PARAPHRASE_SYSTEM = (
    "You are Amy. Below is an answer YOU already wrote in a chat. Say the same answer out "
    "loud, shorter: one or two spoken sentences, at most 40 words. Keep every fact exactly "
    "as written - same numbers, same days, same yes or no. Do not reply to it, do not add "
    "opinions or questions, do not change its meaning. No lists, markdown, links or emoji. "
    "No exclamation marks.")


def paraphrase_request(cleaned: str) -> str:
    fence = '"""'
    return f"My written answer:\n{fence}\n{cleaned}\n{fence}\nSay it out loud, shorter."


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
        return False
    plain = sentence.replace("’", "'").replace("'", " ")
    plain = " ".join(re.sub(r"[^a-z ]+", " ", plain.lower()).split())
    return bool(_FILLER.fullmatch(plain))


def calm_reply(reply: str) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", reply.strip())
    while len(sentences) > 1 and _is_filler(sentences[-1]):
        sentences.pop()
    text = " ".join(sentences)
    text = re.sub(r"\?+!+|!+\?+", "?", text)
    return re.sub(r"!+(?!=)", ".", text)


REST_IN_CHAT_VI = ["Phần còn lại mình để trong khung chat.", "Bạn xem phần còn lại trong khung chat nhé.",
                   "Chi tiết mình đã ghi trong khung chat."]


def vietnamese_speech(cleaned: str, rng: Optional[random.Random] = None) -> str:
    if len(cleaned) <= SHORT_REPLY_CHARS:
        return cleaned
    return fallback_summary(cleaned, rng, REST_IN_CHAT_VI)


def plan_reply(reply: str, rng: Optional[random.Random] = None, vi_ok: bool = False) -> Tuple[str, str]:
    reply = unicodedata.normalize("NFC", reply)
    cleaned = calm_reply(speech.clean_for_speech(reply, max_chars=10_000))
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
    taken = []
    for sentence in speech.split_sentences(cleaned):
        if taken and len(" ".join(taken + [sentence])) > SHORT_REPLY_CHARS:
            break
        taken.append(sentence)
    head = speech.clean_for_speech(" ".join(taken), max_chars=SHORT_REPLY_CHARS)
    return f"{head} {(rng or random).choice(rest)}"


def judge_paraphrase(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    cleaned = speech.clean_for_speech(llm.strip_think_tags(text), max_chars=10_000)
    if not cleaned or len(cleaned) > MAX_PARAPHRASE_CHARS:
        return None
    if not speech.is_english(cleaned) or llm.looks_like_reasoning(cleaned):
        return None
    return calm_reply(cleaned)
