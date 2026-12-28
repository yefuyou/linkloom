"""Loopback-only HTTP server for the dashboard (Spec §6, §5.3).

Defenses, all enforced before a request reaches the API:

* the socket binds to ``127.0.0.1`` only;
* ``Host`` must be ``127.0.0.1`` or ``localhost`` on this server's port (DNS rebinding);
* state-changing methods need a same-origin ``Origin`` (or none plus a non
  cross-site ``Sec-Fetch-Site``) and ``Content-Type: application/json``, which
  a cross-site HTML form cannot send;
* every response carries a strict Content-Security-Policy and related headers.
"""

import json
import logging
import mimetypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qsl, unquote, urlsplit

from ..web.api import ProductAPI
from ..web.imports import multipart
from .api import DashboardAPI

LOOPBACK_HOST = "127.0.0.1"
LOCAL_NAMES = (LOOPBACK_HOST, "localhost")
STATIC_DIR = Path(__file__).parent / "static"
MAX_BODY_BYTES = 64 * 1024
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".woff2": "font/woff2",
}

log = logging.getLogger(__name__)


class _Rejected(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class DashboardServer(ThreadingHTTPServer):
    """``ThreadingHTTPServer`` bound to loopback, carrying the API instance."""

    daemon_threads = True

    def __init__(
        self,
        host: str,
        port: int,
        api: DashboardAPI,
        default_project: str | None = None,
        product_api: ProductAPI | None = None,
    ):
        if host != LOOPBACK_HOST:
            raise ValueError(f"dashboard only binds to {LOOPBACK_HOST}, got {host!r}")
        if not isinstance(port, int) or not 0 <= port <= 65535:
            raise ValueError(f"invalid port: {port!r}")
        self.api = api
        self.product_api = product_api
        self.product_lock = Lock()
        self.default_project = default_project
        super().__init__((host, port), _Handler)

    @property
    def port(self) -> int:
        return self.server_address[1]


class _Handler(BaseHTTPRequestHandler):
    server: DashboardServer
    server_version = "LinkLoomDashboard"
    sys_version = ""
    protocol_version = "HTTP/1.0"  # one request per connection: no unread-body state

    def log_message(self, format: str, *args: object) -> None:
        log.debug(format, *args)

    # -- verbs

    def do_GET(self) -> None:
        self._serve(self._get)

    def do_POST(self) -> None:
        self._serve(self._post)

    def do_PUT(self) -> None:
        self._serve(self._unsupported)

    do_DELETE = do_PUT
    do_PATCH = do_POST

    def _serve(self, action) -> None:
        try:
            self._check_host()
            if self.command in WRITE_METHODS:
                self._check_write_origin()
            action()
        except _Rejected as exc:
            self._json(exc.status, {"error": exc.message})
        except Exception:
            log.exception("dashboard request failed")
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "内部错误"})

    # -- guards

    def _allowed_origins(self) -> set[str]:
        return {f"http://{name}:{self.server.port}" for name in LOCAL_NAMES}

    def _check_host(self) -> None:
        host = self.headers.get("Host", "")
        name, _, port = host.partition(":")
        if name not in LOCAL_NAMES or (port and port != str(self.server.port)):
            raise _Rejected(HTTPStatus.FORBIDDEN, "不允许的 Host")

    def _check_write_origin(self) -> None:
        origin = self.headers.get("Origin")
        if origin is not None and origin not in self._allowed_origins():
            raise _Rejected(HTTPStatus.FORBIDDEN, "不允许的 Origin")
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in (
            "same-origin",
            "none",
        ):
            raise _Rejected(HTTPStatus.FORBIDDEN, "拒绝跨站请求")

    # -- handlers

    def _unsupported(self) -> None:
        raise _Rejected(HTTPStatus.METHOD_NOT_ALLOWED, "不支持的请求方法")

    def _get(self) -> None:
        url = urlsplit(self.path)
        if url.path.startswith("/api/"):
            self._api("GET", url, None)
        elif url.path == "/api":
            self._json(HTTPStatus.NOT_FOUND, {"error": "未找到"})
        else:
            self._static(url.path)

    def _post(self) -> None:
        url = urlsplit(self.path)
        if not url.path.startswith("/api/"):
            raise _Rejected(HTTPStatus.METHOD_NOT_ALLOWED, "不支持的请求方法")
        if self.command == "PATCH" and not url.path.startswith("/api/v2/"):
            self._unsupported()
        upload = self.command == "POST" and url.path in (
            "/api/v2/import/preview",
            "/api/v2/import/commit",
        )
        media = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        form = upload and media == "multipart/form-data"
        if not form and media != "application/json":
            raise _Rejected(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "需要 Content-Type: application/json"
            )
        self._api(self.command, url, self._read_body(upload, form))

    def _read_body(self, upload, form) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise _Rejected(HTTPStatus.BAD_REQUEST, "Content-Length 无效") from None
        if length < 0 or length > (64 * 1024 * 1024 if upload else MAX_BODY_BYTES):
            raise _Rejected(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "请求体过大")
        if length == 0:
            return {}
        try:
            raw = self.rfile.read(length)
            if form:
                return multipart(self.headers["Content-Type"], raw)
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise _Rejected(HTTPStatus.BAD_REQUEST, "请求体不是有效的 JSON") from None
        if not isinstance(body, dict):
            raise _Rejected(HTTPStatus.BAD_REQUEST, "请求体必须是 JSON 对象")
        return body

    def _api(self, method: str, url, body: dict | None) -> None:
        path = "/".join(unquote(part) for part in url.path.split("/"))
        query = dict(parse_qsl(url.query, keep_blank_values=True))
        api = self.server.api
        if path.startswith("/api/v2/"):
            with self.server.product_lock:
                if self.server.product_api is None:
                    self.server.product_api = ProductAPI(api.db_path)
                api = self.server.product_api
        status, payload = api.handle(method, path, query, body)
        if path == "/api/projects" and status == 200:
            payload = {**payload, "default_project": self.server.default_project}
        self._json(HTTPStatus(status), payload)

    def _static(self, request_path: str) -> None:
        relative = unquote(request_path).lstrip("/") or "index.html"
        if "\x00" in relative or "\\" in relative:
            raise _Rejected(HTTPStatus.NOT_FOUND, "未找到")
        root = STATIC_DIR.resolve()
        target = (root / relative).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise _Rejected(HTTPStatus.NOT_FOUND, "未找到")
        content_type = CONTENT_TYPES.get(
            target.suffix.lower(),
            mimetypes.guess_type(target.name)[0] or "application/octet-stream",
        )
        self._send(HTTPStatus.OK, content_type, target.read_bytes(), cache="no-cache")

    # -- output

    def _json(self, status: HTTPStatus, payload: dict) -> None:
        if status >= 400 and self.path.startswith("/api/v2/"):
            payload.setdefault("code", status.name.lower())
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, "application/json; charset=utf-8", body, cache="no-store")

    def _send(
        self, status: HTTPStatus, content_type: str, body: bytes, *, cache: str
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


def make_server(
    api: DashboardAPI,
    *,
    host: str = LOOPBACK_HOST,
    port: int = 8765,
    default_project: str | None = None,
    product_api: ProductAPI | None = None,
) -> DashboardServer:
    """Create the server (not yet serving). Raises ValueError for a non-loopback host."""
    return DashboardServer(host, port, api, default_project, product_api)
