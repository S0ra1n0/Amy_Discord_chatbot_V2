import re

_MD_CHARS = re.compile(r"([\\*_~`|\[\]<>])")
_MD_LINE_START = re.compile(r"^(\s*)([#>-])", re.M)


def escape_markdown(text: str) -> str:
    escaped = _MD_CHARS.sub(lambda m: "\\" + m.group(1), text)
    return _MD_LINE_START.sub(lambda m: m.group(1) + "\\" + m.group(2), escaped)
