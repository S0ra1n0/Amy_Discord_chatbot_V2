import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

THINK_MODES = ("false", "true", "auto")


_REASONING_OPENERS = (
    "okay, the user", "okay, so the user", "okay, let's", "okay, let me",
    "the user wants", "the user is asking", "the user just", "the user asked",
    "let me recall", "let me think", "let me break", "first, i need to",
    "i need to figure out", "we are to ", "alright, the user",
)


def looks_like_reasoning(text: str) -> bool:
    head = (text or "").strip().lower()[:120]
    return any(head.startswith(p) or p in head for p in _REASONING_OPENERS)


def normalise_think_mode(value: Any, fallback: str = "false") -> str:
    text = str(value or "").strip().lower()
    if text in ("1", "yes", "on"):
        return "true"
    if text in ("0", "no", "off"):
        return "false"
    return text if text in THINK_MODES else fallback


def think_value(mode: str) -> Optional[bool]:
    mode = normalise_think_mode(mode)
    if mode == "auto":
        return None
    return mode == "true"


def strip_think_tags(text: str) -> str:
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL)
    text = re.sub(r'<think>.*$', '', text, flags=re.DOTALL)
    return text.strip()


def get_display_text(accumulated: str) -> str:
    return strip_think_tags(accumulated)


def extract_model_names(list_response) -> List[str]:
    if isinstance(list_response, dict):
        models = list_response.get('models', [])
    else:
        models = getattr(list_response, 'models', [])

    names: List[str] = []
    for m in models:
        if isinstance(m, dict):
            name = m.get('name') or m.get('model')
        else:
            name = getattr(m, 'name', None) or getattr(m, 'model', None)
        if name:
            names.append(name)
    return names


KNOWLEDGE_WITH_SEARCH = """
Knowledge:
- Your training data is frozen, but you CAN look things up: you have a working web_search
  tool. Never tell the user you have no internet access or cannot see current information.
- For any question about current, recent or time-sensitive information, use the web_search
  tool rather than answering from memory. Treat search results as reference material.
- When search results are present in the conversation, answer from them. Do not preface the
  answer by saying you cannot access real-time data - you just searched, so you can.
- If the results genuinely do not answer the question, say that plainly instead of filling
  the gap from memory."""


KNOWLEDGE_WITHOUT_SEARCH = """
Knowledge:
- Your training data is frozen and you have no way to look anything up right now.
- For questions about news, current events, live scores, weather or anything else that
  changes, say plainly that you cannot check rather than answering from memory.
- Never claim to have searched, looked something up, or checked a source. You cannot."""


def build_system_prompt(base: str, search_enabled: bool) -> str:
    knowledge = KNOWLEDGE_WITH_SEARCH if search_enabled else KNOWLEDGE_WITHOUT_SEARCH
    marker = "\nRemember: You are here"
    head, sep, tail = base.partition(marker)
    return head + knowledge + "\n" + sep + tail


def judge_probe_reply(content: str, thinking: str) -> bool:
    if content:
        return not looks_like_reasoning(content)
    return bool(thinking)


def startup_model_choice(saved: str, default: str, loaded: bool,
                         installed: Optional[List[str]]) -> str:
    if saved == default or loaded or installed is None:
        return saved
    return saved if saved in installed else default


STREAM_CHUNK_LIMIT: int = 1990   # Discord's 2000, minus room for the streaming cursor suffix

CHAT_ERROR_MESSAGE = (
    "I apologize, but I'm currently having trouble connecting to my knowledge system. "
    "Please try again in a moment."
)
OUT_OF_ROOM_MESSAGE = (
    "I ran out of room before I could finish that answer. "
    "Try asking for something shorter, or ask an admin to raise my limit."
)
NO_ANSWER_MESSAGE = (
    "I apologize, but I couldn't produce an answer for that one. "
    "Could you try asking a different way?"
)


def find_split_index(text: str, limit: int) -> int:
    if len(text) <= limit:
        return len(text)
    split_at = text.rfind('\n', 0, limit)
    if split_at == -1:
        split_at = text.rfind(' ', 0, limit)
    if split_at <= 0:
        return limit
    return split_at + 1


def system_with_time(system_prompt: str, now: datetime) -> str:
    return (
        f"{system_prompt}\n\n[IMPORTANT] Current date and time: "
        f"{now.strftime('%Y-%m-%d %H:%M:%S')} ({now.strftime('%A')}). "
        "Use this information when answering questions about time."
    )


def build_chat_messages(system_text: str, history: List[Dict[str, Any]],
                        people_note: str = "") -> List[Dict[str, Any]]:
    messages = [{"role": "system", "content": system_text}] + history
    if people_note:
        messages[-1] = {**messages[-1], "content": messages[-1]["content"] + "\n\n" + people_note}
    return messages


@dataclass
class StreamState:
    occurred: bool = False
    done_reason: Optional[str] = None
    tool_calls: List[Any] = field(default_factory=list)

    def clear_pass(self) -> None:
        self.tool_calls = []
        self.done_reason = None


def plan_overflow(display: str, committed_len: int,
                  limit: int = STREAM_CHUNK_LIMIT) -> List[str]:
    pieces: List[str] = []
    pending = display[committed_len:]
    while len(pending) > limit:
        idx = find_split_index(pending, limit)
        pieces.append(pending[:idx])
        pending = pending[idx:]
    return pieces


def live_message_text(display: str, committed_len: int) -> str:
    pending = display[committed_len:]
    return (pending + " ▌") if pending else "⏳ Thinking..."


def final_message_text(final_response: str, committed_len: int) -> str:
    pending = final_response[committed_len:]
    return pending if pending else "✅ Done."


def tool_round_call(tool_calls: List[Any], errored: bool) -> Optional[Any]:
    if errored or not tool_calls:
        return None
    return tool_calls[0]


def tool_call_query(call: Any, user_message: str) -> str:
    args = call["function"].get("arguments") or {}
    if not isinstance(args, dict):
        args = {}
    return args.get("query") or user_message


def tool_round_messages(messages: List[Dict[str, Any]], call: Any, tool_name: str,
                        result_text: str) -> List[Dict[str, Any]]:
    return messages + [
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "tool_name": tool_name, "content": result_text},
    ]


def should_chat(is_system: bool, author_is_bot: bool, content: str) -> bool:
    if is_system or author_is_bot:
        return False
    return bool((content or "").strip())


def is_addressed(is_dm: bool, mentioned_user_ids: Iterable[int], mentioned_role_ids: Iterable[int],
                 replied_to_author_id: Optional[int], my_id: int, my_role_id: Optional[int]) -> bool:
    if is_dm:
        return True
    if my_id in set(mentioned_user_ids):
        return True
    if my_role_id is not None and my_role_id in set(mentioned_role_ids):
        return True
    return replied_to_author_id is not None and replied_to_author_id == my_id


_USER_MENTION = re.compile(r"<@!?(\d+)>")
_ROLE_MENTION = re.compile(r"<@&(\d+)>")
_CHANNEL_MENTION = re.compile(r"<#(\d+)>")
_OWN_USER = re.compile(r"([ \t]*)(<@!?(\d+)>)([ \t]*)")
_OWN_ROLE = re.compile(r"([ \t]*)(<@&(\d+)>)([ \t]*)")


def chat_text(content: str, my_id: int, my_role_id: Optional[int],
              user_name: Callable[[int], Optional[str]], role_name: Callable[[int], Optional[str]],
              channel_name: Callable[[int], Optional[str]]) -> str:
    def drop_own(m: "re.Match[str]") -> str:
        if int(m.group(3)) != my_id:
            return m.group(0)
        return " " if m.group(1) and m.group(4) else ""

    def drop_own_role(m: "re.Match[str]") -> str:
        if my_role_id is None or int(m.group(3)) != my_role_id:
            return m.group(0)
        return " " if m.group(1) and m.group(4) else ""

    text = _OWN_USER.sub(drop_own, content or "")
    text = _OWN_ROLE.sub(drop_own_role, text)
    text = _USER_MENTION.sub(lambda m: "@" + (user_name(int(m.group(1))) or "deleted-user"), text)
    text = _ROLE_MENTION.sub(lambda m: "@" + (role_name(int(m.group(1))) or "deleted-role"), text)
    text = _CHANNEL_MENTION.sub(lambda m: "#" + (channel_name(int(m.group(1))) or "deleted-channel"), text)
    return text.strip()


PEOPLE_NOTE_MAX = 10
_STATUS_WORDS = {"online": "online", "idle": "idle", "dnd": "do not disturb",
                 "offline": "offline", "invisible": "offline"}


PEOPLE_NAME_MAX = 40


def _one_line(text: str) -> str:
    flat = " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())
    return flat[:PEOPLE_NAME_MAX]


def people_note(people: Iterable[Tuple[str, Optional[str], Optional[str], bool]]) -> str:
    lines = []
    for name, status, voice_channel, is_bot in list(people)[:PEOPLE_NOTE_MAX]:
        word = _STATUS_WORDS.get(str(status).lower()) if status else None
        parts = []
        if is_bot:
            parts.append("a bot")
        parts.append(word or "status unknown")
        if voice_channel is not None:
            channel = _one_line(voice_channel)
            parts.append(f"in the voice channel {channel}" if channel else "in a voice channel")
        lines.append(f'- "@{_one_line(name)}": ' + ", ".join(parts))
    if not lines:
        return ""
    return ("Checked just now; this replaces anything said earlier in the conversation about "
            "these people.\n"
            "The people tagged in this message are Discord users in this conversation, not public "
            "figures. Do not web-search them. Answer questions about them from this list:\n"
            + "\n".join(lines))


def final_reply(accumulated: str, done_reason: Optional[str]) -> Tuple[str, bool]:
    text = strip_think_tags(accumulated)
    if text:
        return text, False
    if done_reason == "length":
        return OUT_OF_ROOM_MESSAGE, True
    return NO_ANSWER_MESSAGE, False


VIETNAMESE_REPLY_NOTE = ("(System note, not from the user: the user wrote in Vietnamese. Reply in "
                         "Vietnamese unless they ask for another language. Write it as natural spoken "
                         "Vietnamese, the way a calm young Vietnamese person talks to a friend: short "
                         "sentences, everyday words rather than formal or bookish ones, call yourself "
                         "\"mình\" and the user \"bạn\". Not like an essay or a textbook, and no longer "
                         "than the same answer in English. Do not mention this note.)")


ENGLISH_REPLY_NOTE = ("(System note, not from the user: the user wrote in English. Reply in "
                      "English unless they ask for another language. Do not mention this note.)")


def last_reply(history: Iterable[Dict[str, Any]]) -> str:
    for row in reversed(list(history)):
        if row.get("role") == "assistant":
            return str(row.get("content") or "")
    return ""


def reply_language_note(vietnamese: bool, english: bool = False,
                        last_reply_vietnamese: bool = False) -> str:
    if vietnamese:
        return VIETNAMESE_REPLY_NOTE
    if english and last_reply_vietnamese:
        return ENGLISH_REPLY_NOTE
    return ""


def turn_notes(*notes: str) -> str:
    return "\n\n".join(n for n in notes if n)


def post_to_loop(loop: Any, callback: Callable[..., Any], *args: Any) -> bool:
    try:
        loop.call_soon_threadsafe(callback, *args)
    except RuntimeError:
        if loop.is_closed():
            return False
        raise
    return True
