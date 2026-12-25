
import re
from typing import Iterable, List, Mapping, Optional, Tuple, Union

TRUE_WORDS = ("1", "true", "yes", "on")
FALSE_WORDS = ("0", "false", "no", "off")
_KEEP_ALIVE = re.compile(r"[+-]?(\d+|((\d+(\.\d*)?|\.\d+)(ns|us|µs|μs|ms|s|m|h))+)")
_SECRET_SHAPE = re.compile(r"^sk[-_]|[A-Za-z0-9]{24}", re.IGNORECASE)


def parse_bool(name: str, raw: Optional[str], default: bool) -> Tuple[bool, Optional[str]]:
    if raw is None or not raw.strip():
        return default, None
    word = raw.strip().lower()
    if word in TRUE_WORDS:
        return True, None
    if word in FALSE_WORDS:
        return False, None
    fallback = "true" if default else "false"
    return default, (f"{name} isn't true or false (use true/false, yes/no "
                     f"or on/off); using {fallback}.")


def parse_keep_alive(name: str, raw: Optional[str], default: str) -> Tuple[Union[str, int], Optional[str]]:
    if raw is None or not raw.strip():
        return default, None
    value = raw.strip()
    if _KEEP_ALIVE.fullmatch(value):
        return (int(value) if value[-1].isdigit() else value), None
    return default, f"{name} isn't a duration (like 30m, 2h or 0); using {default}."


def parse_model_name(name: str, raw: Optional[str], default: str) -> Tuple[str, Optional[str]]:
    value = (raw or "").strip()
    if _SECRET_SHAPE.search(value):
        return default, f"{name} doesn't look like a model name (like {default}); using {default}."
    return value or default, None


AUTOPLAY_KEY = "autoplay"
UP_NEXT_KEY = "up_next"
DJ_ROLE_KEY = "dj_role"
VOTE_SHARE_KEY = "vote_share"
VOLUME_KEY = "volume"

VOTE_SHARES = ("half", "majority", "two-thirds")
DEFAULT_VOTE_SHARE = "half"


def parse_vote_share(raw: Optional[str]) -> str:
    word = (raw or "").strip().lower()
    return word if word in VOTE_SHARES else DEFAULT_VOTE_SHARE


def parse_volume(raw: Optional[str]) -> Optional[float]:
    text = (raw or "").strip()
    if not text.isascii() or not text.isdigit() or int(text) > 100:
        return None
    return int(text) / 100


def parse_role_id(raw: Optional[str]) -> Optional[int]:
    text = (raw or "").strip()
    if not text.isascii() or not text.isdigit():
        return None
    value = int(text)
    return value if value > 0 else None


def resolve_bool(guild_raw: Optional[str], bot_raw: Optional[str], default: bool) -> bool:
    for raw in (guild_raw, bot_raw):
        if raw is not None:
            value, problem = parse_bool("", raw, default)
            if problem is None and raw.strip():
                return value
    return default


def parse_int(name: str, raw: Optional[str], default: int,
              minimum: int) -> Tuple[int, Optional[str]]:
    if raw is None or not raw.strip():
        return default, None
    try:
        value = int(raw.strip())
    except ValueError:
        return default, f"{name} isn't a whole number; using {default}."
    if value < minimum:
        return minimum, f"{name}={value} is below the minimum of {minimum}; using {minimum}."
    return value, None


def parse_float(name: str, raw: Optional[str], default: float,
                minimum: float, maximum: float) -> Tuple[float, Optional[str]]:
    if raw is None or not raw.strip():
        return default, None
    try:
        value = float(raw.strip())
    except ValueError:
        return default, f"{name} isn't a number; using {default}."
    if value != value:
        return default, f"{name} isn't a number; using {default}."
    if value < minimum:
        return minimum, f"{name}={value} is below the minimum of {minimum}; using {minimum}."
    if value > maximum:
        return maximum, f"{name}={value} is above the maximum of {maximum}; using {maximum}."
    return value, None


def shadowed_settings(env_before_dotenv: Mapping[str, str],
                      dotenv_file: Mapping[str, Optional[str]]) -> List[str]:
    shadowed: Iterable[str] = (
        name for name, file_value in dotenv_file.items()
        if file_value is not None and name in env_before_dotenv
        and env_before_dotenv[name] != file_value
    )
    return sorted(shadowed)
