import base64
import hashlib
import hmac
import logging
import secrets
import time
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable, Deque, Dict, Mapping, Optional

from aiohttp import web

from logs import log_failure

log = logging.getLogger("amy.dashboard")
unheard = logging.getLogger("amy.dashboard.http")
unheard.disabled = True

ADDRESS = "127.0.0.1"
PAGE = Path(__file__).with_name("dashboard.html")
MAX_BODY = 16 * 1024
MAX_PROBLEMS = 50
MAX_PROBLEM_CHARS = 300

Read = Callable[[], Awaitable[Dict[str, Any]]]
Action = Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]


class BadRequest(Exception):
    pass


def wanted(data: Dict[str, Any], name: str, kind: type) -> Any:
    value = data.get(name)
    if type(value) is not kind:
        raise BadRequest(f"'{name}' must be of type {kind.__name__}.")
    return value


class RecentProblems(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.lines: Deque[Dict[str, Any]] = deque(maxlen=MAX_PROBLEMS)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append({"time": record.created, "level": record.levelname,
                               "text": record.getMessage()[:MAX_PROBLEM_CHARS]})
        except Exception:       # boundary: a bad log call must not break its caller
            self.handleError(record)


def inline_hash(tag: str, page: str) -> str:
    text = page.split(f"<{tag}>", 1)[1].split(f"</{tag}>", 1)[0]
    return f"'sha256-{base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()}'"


def page_headers(page: str) -> Dict[str, str]:
    return {
        "Content-Security-Policy": (
            f"default-src 'none'; script-src {inline_hash('script', page)}; style-src {inline_hash('style', page)}; "
            "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'"),
        "Referrer-Policy": "same-origin",
        "X-Content-Type-Options": "nosniff",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cache-Control": "no-store",
    }


def refusal(request: web.Request, key: str) -> Optional[str]:
    here = request.transport.get_extra_info("sockname") if request.transport else None
    if here is None or request.host != f"{ADDRESS}:{here[1]}":
        return "Open this page through the link on Amy's console."
    if request.path == "/":
        return None
    given = request.headers.get("Authorization", "").encode("utf-8", "surrogateescape")
    if not hmac.compare_digest(given, f"Bearer {key}".encode()):
        return "This needs the link from Amy's console."
    if request.method != "GET" and request.headers.get("Origin") != f"http://{request.host}":
        return "Changes are only accepted from Amy's own page."
    return None


def problem(status: int, text: str) -> web.Response:
    return web.json_response({"ok": False, "text": text}, status=status)


def build_app(key: str, reads: Mapping[str, Read], actions: Mapping[str, Action]) -> web.Application:
    page = PAGE.read_text(encoding="utf-8")
    headers = page_headers(page)

    @web.middleware
    async def guard(request: web.Request, handler: Any) -> web.StreamResponse:
        try:
            refused = refusal(request, key)
            return problem(403, refused) if refused else await handler(request)
        except BadRequest as e:
            return problem(400, str(e))
        except web.HTTPException as e:
            return problem(e.status, e.reason)
        except Exception as e:      # boundary: a broken page must never reach the bot
            log_failure(f"The dashboard could not answer {request.path}", e, (), logger=log)
            return problem(500, "Something went wrong. Amy's log has the details.")

    async def add_headers(_request: web.Request, response: web.StreamResponse) -> None:
        response.headers.update(headers)

    async def show_page(_request: web.Request) -> web.Response:
        return web.Response(text=page, content_type="text/html")

    def reader(read: Read) -> Any:
        async def answer(_request: web.Request) -> web.Response:
            return web.json_response(await read())
        return answer

    def changer(name: str, action: Action) -> Any:
        async def answer(request: web.Request) -> web.Response:
            try:
                data = await request.json()
            except ValueError:
                data = None
            if not isinstance(data, dict):
                raise BadRequest("The request must be a JSON object.")
            log.info(f"Page action: {name}")
            return web.json_response(await action(data))
        return answer

    app = web.Application(middlewares=[guard], client_max_size=MAX_BODY)
    app.on_response_prepare.append(add_headers)
    app.router.add_get("/", show_page)
    for name, read in reads.items():
        app.router.add_get(f"/api/{name}", reader(read))
    for name, action in actions.items():
        app.router.add_post(f"/api/{name}", changer(name, action))
    return app


async def start(port: int, state: Read, reads: Mapping[str, Read], actions: Mapping[str, Action],
                key: Optional[str] = None,
                extend: Callable[[web.Application], None] = lambda app: None) -> Optional[web.AppRunner]:
    key = key or secrets.token_urlsafe(32)
    started, problems = time.monotonic(), RecentProblems()

    async def full_state() -> Dict[str, Any]:
        return {**await state(), "uptime": time.monotonic() - started,
                "problems": list(problems.lines)}

    runner = None
    try:
        app = build_app(key, {**reads, "state": full_state}, actions)
        extend(app)
        runner = web.AppRunner(app, access_log=None, logger=unheard)
        await runner.setup()
        await web.TCPSite(runner, ADDRESS, port).start()
    except Exception as e:      # boundary: Amy runs on without her page
        if runner is not None:
            await runner.cleanup()
        log_failure(f"Amy runs without the dashboard: port {port} can't be used", e,
                    (OSError, OverflowError), logging.WARNING, log)
        return None
    logging.getLogger().addHandler(problems)
    log.info("Dashboard started. Its link is shown on the console only.")
    print(f"Dashboard: http://{ADDRESS}:{runner.addresses[0][1]}/#{key}", flush=True)
    return runner
