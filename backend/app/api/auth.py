import hmac
import secrets
import time

from fastapi import HTTPException, Request, status

from backend.app.config import Settings

SESSION_COOKIE_NAME = "three_pin_session"
SESSION_TTL_SECONDS = 12 * 60 * 60


class SessionStore:
    """Per-process cookie sessions plus one-time launcher bootstrap exchange."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._sessions: dict[str, float] = {}
        self._bootstrap_consumed = False

    @property
    def auth_required(self) -> bool:
        return self.settings.api_token is not None

    def _prune(self) -> None:
        now = time.monotonic()
        expired = [token for token, expires in self._sessions.items() if expires <= now]
        for token in expired:
            self._sessions.pop(token, None)

    def issue_session(self) -> str:
        """Create and return a random opaque session ID."""
        self._prune()
        session_id = secrets.token_urlsafe(32)
        self._sessions[session_id] = time.monotonic() + SESSION_TTL_SECONDS
        return session_id

    def is_session_valid(self, session_id: str | None) -> bool:
        """Return True when a session ID exists and has not expired."""
        if not session_id:
            return False
        self._prune()
        return session_id in self._sessions

    def revoke_session(self, session_id: str | None) -> None:
        """Remove one session ID if present."""
        if session_id:
            self._sessions.pop(session_id, None)

    def clear(self) -> None:
        """Drop all active sessions (used by tests and shutdown)."""
        self._sessions.clear()

    def validate_bearer_header(self, authorization: str | None) -> bool:
        """Validate an `Authorization: Bearer` header against API_TOKEN."""
        expected = (
            self.settings.api_token.get_secret_value()
            if self.settings.api_token
            else None
        )
        if not expected:
            return True
        if not authorization:
            return False
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            return False
        return hmac.compare_digest(token.strip(), expected)

    def consume_bootstrap(self, code: str | None) -> bool:
        """Consume the one-time launcher bootstrap code if it matches."""
        if not code:
            return False
        expected = (
            self.settings.bootstrap_code.get_secret_value()
            if self.settings.bootstrap_code
            else None
        )
        if not expected or self._bootstrap_consumed:
            return False
        if not hmac.compare_digest(code, expected):
            return False
        self._bootstrap_consumed = True
        return True

    def authenticate_request(self, request: Request) -> bool:
        """Accept a valid Bearer header or, when absent, a valid session cookie."""
        if not self.auth_required:
            return True
        authorization = request.headers.get("Authorization")
        if authorization is not None:
            return self.validate_bearer_header(authorization)
        return self.is_session_valid(request.cookies.get(SESSION_COOKIE_NAME))


async def require_api_token(request: Request) -> None:
    """Enforce optional single-token Bearer or session-cookie authentication."""
    store: SessionStore | None = getattr(request.app.state, "session_store", None)
    if store is None:
        store = SessionStore(request.app.state.settings)
        request.app.state.session_store = store
    if store.authenticate_request(request):
        return
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing or invalid credentials.",
        headers={"WWW-Authenticate": "Bearer"},
    )
