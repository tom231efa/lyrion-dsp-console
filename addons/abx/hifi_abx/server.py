"""Local HTTP front end. Only the standard library, so nothing it needs can break with the main console."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import socket
import sys
import threading
import traceback

from . import config, i18n
from .catalog import NotReady
from .i18n import Text
from .lms import Lms, LmsError, as_float, as_int
from .session import INVALID, Manager, WATCH_SEC, clear_cache
from .transport import recover

STATIC = Path(__file__).parent / "static"
FILES = {
    "/abx.css": ("abx.css", "text/css; charset=utf-8"),
    "/abx.js": ("abx.js", "text/javascript; charset=utf-8"),
}
MAX_BODY = 4096
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "abx", ""
    timeout = 15
    manager: Manager
    language: i18n.Language

    def log_message(self, *_args) -> None:
        pass

    def _send(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, data: dict) -> None:
        """Every Text in the data becomes words here, so also what was kept for a while follows the language of LMS."""
        lang = self.language.now()
        body = json.dumps(data, ensure_ascii=False, default=lambda text: text.show(lang))
        self._send(code, body.encode(), "application/json; charset=utf-8")

    def _page(self) -> None:
        source = (STATIC / "index.html").read_text(encoding="utf-8")
        self._send(200, i18n.page(source, self.language.now(fresh=True)).encode(), "text/html; charset=utf-8")

    def _view(self) -> dict:
        return {**self.manager.view(), "lang": i18n.HTML_LANG.get(self.language.now(), "")}

    def _guard(self, action) -> None:
        try:
            self._json(200, action())
        except NotReady as exc:
            self._json(409, {"error": exc.text})
        except LmsError as exc:
            print(f"hifi-abx: LMS: {exc}", file=sys.stderr)
            self._json(502, {"error": Text("The music server is not responding. Please try again later.")})
        except (ConnectionError, TimeoutError):
            raise
        except Exception:
            traceback.print_exc()
            self._json(500, {"error": Text("An internal error occurred. Please start again.")})

    def do_GET(self) -> None:
        self.manager.seen(acted=False)
        path = self.path.partition("?")[0]
        if path == "/":
            self._page()
        elif path == "/api/state":
            self._guard(self._view)
        elif path == "/api/options":
            self._guard(self.manager.options)
        elif path in FILES:
            name, kind = FILES[path]
            self._send(200, (STATIC / name).read_bytes(), kind)
        else:
            self._json(404, {"error": Text("The page does not exist.")})

    do_HEAD = do_GET

    def do_POST(self) -> None:
        kind = (self.headers.get("Content-Type") or "").partition(";")[0].strip().lower()
        site = self.headers.get("Sec-Fetch-Site") or "same-origin"
        size = as_int(self.headers.get("Content-Length"), -1)
        if kind != "application/json" or site != "same-origin" or not 0 <= size <= MAX_BODY:
            self.close_connection = True
            self._json(403, {"error": INVALID})
            return
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            self._json(400, {"error": INVALID})
            return
        action = {
            "/api/start": lambda: self.manager.start(
                str(body.get("player") or ""), str(body.get("a") or ""), str(body.get("b") or ""),
                as_int(body.get("seconds")), as_int(body.get("trials")),
                None if body.get("start") is None else as_float(body["start"]),
            ),
            "/api/play": lambda: self.manager.play(str(body.get("which") or "")),
            "/api/answer": lambda: self.manager.answer(str(body.get("choice") or ""), as_int(body.get("trial"))),
            "/api/finish": self.manager.finish,
        }.get(self.path)
        if action is None:
            self._json(404, {"error": Text("This action is not supported.")})
            return
        self.manager.seen(acted=True)
        self._guard(lambda: (action(), self._view())[1])


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32

    def handle_error(self, request, client_address) -> None:
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


def _make_server() -> tuple[Server, bool]:
    """Use the socket systemd passes in, or listen directly when started by hand."""
    activated = os.environ.get("LISTEN_PID") == str(os.getpid()) and as_int(os.environ.get("LISTEN_FDS")) >= 1
    if not activated:
        return Server((config.LISTEN_HOST, config.LISTEN_PORT), Handler), False
    server = Server((config.LISTEN_HOST, config.LISTEN_PORT), Handler, bind_and_activate=False)
    server.socket.close()
    server.socket = socket.socket(fileno=3)
    server.server_address = server.socket.getsockname()
    return server, True


def serve() -> int:
    os.umask(0o022)
    lms = Lms()
    Handler.manager = manager = Manager(lms)
    Handler.language = i18n.Language(Lms(timeout=2.0))
    clear_cache()
    server, activated = _make_server()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    while not stop.wait(WATCH_SEC):
        try:
            manager.tick()
        except Exception:
            traceback.print_exc()
        if activated and manager.idle_for() > config.SERVICE_IDLE_SEC:
            break
    server.shutdown()
    manager.shutdown()
    return 0


def restore() -> int:
    """Stop step of the unit: runs after a clean exit, a crash or a kill alike."""
    recover(Lms(timeout=3.0))
    clear_cache()
    return 0
