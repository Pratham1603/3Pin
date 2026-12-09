import hmac

from fastapi import HTTPException, Request, status

from backend.app.config import Settings


async def require_api_token(request: Request) -> None:
    """Enforce optional single-token Authorization: Bearer authentication."""
    settings: Settings = request.app.state.settings
    expected = settings.api_token.get_secret_value() if settings.api_token else None
    if not expected:
        return

    auth_header = request.headers.get("Authorization", "")
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not hmac.compare_digest(token.strip(), expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
