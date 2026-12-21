import enum
from typing import Dict, Iterable, Tuple


class Level(enum.IntEnum):
    OUTSIDER = 0
    LISTENER = 1
    DJ = 2
    ADMIN = 3


def access_level(is_admin: bool, in_channel: bool, dj_role_set: bool,
                 has_dj_role: bool, alone: bool) -> Level:
    if is_admin:
        return Level.ADMIN
    if not in_channel:
        return Level.OUTSIDER
    if not dj_role_set or has_dj_role or alone:
        return Level.DJ
    return Level.LISTENER


ACTIONS: Dict[str, Level] = {
    "stop": Level.DJ,
    "skip_force": Level.DJ,
    "skipto": Level.DJ,
    "previous": Level.DJ,
    "seek": Level.DJ,
    "replay": Level.DJ,
    "filter_set": Level.DJ,
    "loop": Level.DJ,
    "shuffle": Level.DJ,
    "pause": Level.DJ,
    "resume": Level.DJ,
    "autoplay_set": Level.DJ,
    "remove_other": Level.DJ,
    "play": Level.LISTENER,
    "search_pick": Level.LISTENER,
    "skip_own": Level.LISTENER,
    "remove_own": Level.LISTENER,
    "shush": Level.LISTENER,
    "queue_view": Level.OUTSIDER,
    "nowplaying": Level.OUTSIDER,
    "lyrics": Level.OUTSIDER,
    "filter_status": Level.OUTSIDER,
    "autoplay_status": Level.OUTSIDER,
}

ADMIN_WITHOUT_ROLE = frozenset({"remove_other"})


def required_level(action: str, dj_role_set: bool = False) -> Level:
    if action in ADMIN_WITHOUT_ROLE and not dj_role_set:
        return Level.ADMIN
    return ACTIONS[action]


def allowed(level: Level, action: str, dj_role_set: bool = False) -> bool:
    return level >= required_level(action, dj_role_set)


class SkipDecision(enum.Enum):
    ALLOWED = "allowed"
    VOTE = "vote"
    NOT_IN_CALL = "not_in_call"


def skip_decision(level: Level, is_requester: bool, alone: bool,
                  dj_role_set: bool) -> SkipDecision:
    if level >= Level.ADMIN:
        return SkipDecision.ALLOWED
    if level < Level.LISTENER:
        return SkipDecision.NOT_IN_CALL
    if is_requester or alone or (dj_role_set and level >= Level.DJ):
        return SkipDecision.ALLOWED
    return SkipDecision.VOTE


def votes_needed(humans: int, share: str) -> int:
    n = max(0, humans)
    if share == "majority":
        need = n // 2 + 1
    elif share == "two-thirds":
        need = -(-2 * n // 3)
    else:
        need = -(-n // 2)
    return max(1, need)


def tally_votes(voter_ids: Iterable[int], present_ids: Iterable[int],
                share: str) -> Tuple[int, int, bool]:
    present = set(present_ids)
    count = len(set(voter_ids) & present)
    needed = votes_needed(len(present), share)
    return count, needed, count >= needed
