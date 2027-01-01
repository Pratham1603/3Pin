from __future__ import annotations

from urllib.parse import urlsplit

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.app.api.auth import SESSION_COOKIE_NAME
from backend.app.config import LOOPBACK_HOSTNAMES, Settings

STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
CORS_ALLOWED_METHODS = "GET,POST,PUT,PATCH,DELETE,OPTIONS"
CORS_ALLOWED_HEADERS = "Authorization,Content-Type,Last-Event-ID"
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


def _host_header_allowed(host: str, allowed_ports: set[int]) -> bool:
    """Validate a Host header against loopback hostnames and bound ports."""
    if not host or "@" in host or "/" in host or any(ch.isspace() for ch in host):
        return False
    try:
        parsed = urlsplit(f"//{host}")
        port = parsed.port
    except ValueError:
        return False
    if parsed.username or parsed.password or parsed.path not in {"", "/"}:
        return False
    if parsed.query or parsed.fragment:
        return False
    hostname = (parsed.hostname or "").lower()
    if hostname not in LOOPBACK_HOSTNAMES:
        return False
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    return port in allowed_ports


def _normalized_origin(origin: str) -> str | None:
    """Return a normalized exact origin or None when malformed."""
    if not origin:
        return None
    try:
        parsed = urlsplit(origin)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.username or parsed.password:
        return None
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        return None
    hostname = parsed.hostname.lower()
    if ":" in hostname:
        hostname = f"[{hostname}]"
    default_port = 80 if parsed.scheme == "http" else 443
    if port is not None and port != default_port:
        hostname = f"{hostname}:{port}"
    return f"{parsed.scheme}://{hostname}"


def _request_ports(scope: Scope, settings: Settings) -> set[int]:
    ports = {settings.port}
    server = scope.get("server")
    if isinstance(server, (list, tuple)) and len(server) >= 2:
        raw_port = server[1]
        if isinstance(raw_port, int) and raw_port > 0:
            ports.add(raw_port)
    return ports


def _allowed_origins(settings: Settings, ports: set[int]) -> set[str]:
    origins = set(settings.dev_origins)
    for port in ports:
        for host in ("127.0.0.1", "localhost", "[::1]"):
            suffix = "" if port == 80 else f":{port}"
            origins.add(f"http://{host}{suffix}")
    return origins


def _looks_like_frontend(path: str) -> bool:
    return path == "/" or path == "/app" or path.startswith("/app/")


def _apply_security_headers(
    headers: MutableHeaders,
    path: str,
    *,
    is_error: bool = False,
) -> None:
    headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("Referrer-Policy", "no-referrer")
    headers.setdefault("X-Frame-Options", "DENY")
    headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    if is_error:
        headers.setdefault("Cache-Control", "no-store")
    elif path.startswith("/app/assets/"):
        headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
    elif path.startswith("/api") or _looks_like_frontend(path):
        headers.setdefault("Cache-Control", "no-store")


def _has_session_cookie(request: Request) -> bool:
    return SESSION_COOKIE_NAME in request.cookies


class SecurityMiddleware:
    """Host/Origin/CORS enforcement plus CSP and response security headers."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def _reject(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        status_code: int,
        detail: str,
    ) -> None:
        path = str(scope.get("path", ""))
        response = JSONResponse({"detail": detail}, status_code=status_code)
        _apply_security_headers(response.headers, path, is_error=True)
        await response(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        ports = _request_ports(scope, self.settings)
        request = Request(scope, receive=receive)

        host = request.headers.get("host", "")
        if not _host_header_allowed(host, ports):
            await self._reject(
                scope, receive, send, 400, "Invalid Host header."
            )
            return

        allowed_origins = _allowed_origins(self.settings, ports)
        raw_origin = request.headers.get("origin")
        origin = _normalized_origin(raw_origin) if raw_origin is not None else None
        if raw_origin is not None and (origin is None or origin not in allowed_origins):
            await self._reject(
                scope, receive, send, 403, "Origin is not allowed."
            )
            return

        method = str(scope.get("method", "GET")).upper()
        request_origin_allowed = origin if origin in allowed_origins else None

        # Strict CORS preflight handling for explicitly configured dev origins.
        if (
            method == "OPTIONS"
            and request_origin_allowed is not None
            and "access-control-request-method" in request.headers
        ):
            requested_method = request.headers.get(
                "access-control-request-method", ""
            ).upper()
            if requested_method not in CORS_ALLOWED_METHODS.split(","):
                await self._reject(
                    scope, receive, send, 403, "CORS method is not allowed."
                )
                return
            allowed_headers = {
                item.strip().lower()
                for item in CORS_ALLOWED_HEADERS.split(",")
            }
            requested_headers = {
                item.strip().lower()
                for item in request.headers.get(
                    "access-control-request-headers", ""
                ).split(",")
                if item.strip()
            }
            if not requested_headers.issubset(allowed_headers):
                await self._reject(
                    scope, receive, send, 403, "CORS headers are not allowed."
                )
                return
            response = Response(status_code=204)
            response.headers["Access-Control-Allow-Origin"] = request_origin_allowed
            response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["Access-Control-Allow-Methods"] = CORS_ALLOWED_METHODS
            response.headers["Access-Control-Allow-Headers"] = CORS_ALLOWED_HEADERS
            response.headers["Access-Control-Max-Age"] = "600"
            response.headers["Vary"] = (
                "Origin, Access-Control-Request-Method, Access-Control-Request-Headers"
            )
            _apply_security_headers(response.headers, path)
            await response(scope, receive, send)
            return

        if method in STATE_CHANGING_METHODS:
            sec_fetch_site = request.headers.get("sec-fetch-site")
            if sec_fetch_site is not None and sec_fetch_site not in {
                "same-origin",
                "same-site",
                "none",
            }:
                await self._reject(
                    scope, receive, send, 403, "Cross-site request is not allowed."
                )
                return
            if raw_origin is None and _has_session_cookie(request):
                await self._reject(
                    scope,
                    receive,
                    send,
                    403,
                    "Origin header is required for cookie-authenticated requests.",
                )
                return

        async def send_wrapper(message: Message) -> None:
            if message.get("type") == "http.response.start":
                headers = MutableHeaders(scope=message)
                status_code = int(message.get("status", 200))
                _apply_security_headers(
                    headers, path, is_error=status_code >= 400
                )
                if request_origin_allowed is not None:
                    headers["Access-Control-Allow-Origin"] = request_origin_allowed
                    headers["Access-Control-Allow-Credentials"] = "true"
                    existing_vary = headers.get("Vary")
                    headers["Vary"] = (
                        "Origin"
                        if not existing_vary
                        else f"{existing_vary}, Origin"
                    )
            await send(message)

        await self.app(scope, receive, send_wrapper)
