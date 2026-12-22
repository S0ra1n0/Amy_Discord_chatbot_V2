import logging
import logging.handlers
import sys
from typing import Optional

CONSOLE_FORMAT = "[%(levelname)s] %(message)s"
FILE_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
MAX_BYTES = 1_000_000
BACKUPS = 5
FILE_LEVEL = logging.INFO

QUIET = {"discord": logging.INFO, "httpx": logging.WARNING, "httpcore": logging.WARNING,
         "asyncio": logging.INFO}

_MARK = "_amy_handler"


class _SafeConsoleHandler(logging.StreamHandler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = self.format(record) + self.terminator
            try:
                self.stream.write(text)
            except UnicodeEncodeError:
                buffer = getattr(self.stream, "buffer", None)
                if buffer is None:
                    raise
                buffer.write(text.encode("utf-8", errors="replace"))
            self.flush()
        except Exception:
            self.handleError(record)


def setup_logging(log_file: Optional[str]) -> Optional[str]:
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _MARK, False):
            root.removeHandler(handler)
            handler.close()
    root.setLevel(logging.DEBUG)

    console = _SafeConsoleHandler(sys.stdout)
    console.setFormatter(logging.Formatter(CONSOLE_FORMAT))
    setattr(console, _MARK, True)
    root.addHandler(console)

    for name, level in QUIET.items():
        logging.getLogger(name).setLevel(level)

    if not log_file:
        return None
    try:
        handler = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
    except OSError as e:
        return (f"Couldn't open the log file set by AMY_LOG_FILE ({e.strerror or type(e).__name__}); "
                f"logging to the console only.")
    handler.setLevel(FILE_LEVEL)
    handler.setFormatter(logging.Formatter(FILE_FORMAT))
    setattr(handler, _MARK, True)
    root.addHandler(handler)
    return None


def log_failure(message: str, exc: BaseException, expected: tuple,
                level: int = logging.ERROR, logger: Optional[logging.Logger] = None) -> None:
    log = logger or logging.getLogger("amy")
    detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    if isinstance(exc, expected):
        log.log(level, f"{message}: {detail}")
    else:
        log.log(level, f"{message}: {detail}", exc_info=exc)
