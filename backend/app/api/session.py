from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel

from backend.app.api.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    SessionStore,
)

router = APIRouter(tags=["session"])


class SessionExchangeRequest(BaseModel):
    """Optional one-time launcher bootstrap code for browser session exchange."""

    code: str | None = None


class SessionResponse(BaseModel):
    """Result of creating or checking a local browser session."""

    authenticated: bool = True


def _store(request: Request) -> SessionStore:
    store: SessionStore | None = getattr(request.app.state, "session_store", None)
    if store is None:
        store = SessionStore(request.app.state.settings)
        request.app.state.session_store = store
    return store


@router.post("/session", response_model=SessionResponse)
async def exchange_session(
    request: Request,
    response: Response,
    payload: SessionExchangeRequest | None = None,
) -> SessionResponse:
    """Exchange a one-time bootstrap code or Bearer token for an HttpOnly cookie."""
    store = _store(request)
    response.headers["Cache-Control"] = "no-store"
    if not store.auth_required:
        return SessionResponse(authenticated=True)

    authorization = request.headers.get("Authorization")
    if authorization is not None:
        if not store.validate_bearer_header(authorization):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid credentials.",
                headers={"WWW-Authenticate": "Bearer"},
            )
    elif not store.consume_bootstrap(payload.code if payload else None):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid bootstrap code.",
        )

    session_id = store.issue_session()
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_id,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="strict",
        path="/",
        secure=False,
    )
    return SessionResponse(authenticated=True)


@router.delete("/session", status_code=status.HTTP_204_NO_CONTENT)
async def clear_session(request: Request) -> Response:
    """Clear the current browser session cookie and revoke it server-side."""
    store = _store(request)
    store.revoke_session(request.cookies.get(SESSION_COOKIE_NAME))
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="strict",
        secure=False,
    )
    response.headers["Cache-Control"] = "no-store"
    return response
