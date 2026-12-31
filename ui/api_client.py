import os
from typing import Any, Literal

import httpx


class ApiClientError(Exception):
    """User-friendly error raised when a backend API request fails."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class ThreePinClient:
    """Synchronous REST client used by the Streamlit UI to talk to FastAPI."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        api_token: str | None = None,
        timeout: float = 10.0,
        client: httpx.Client | None = None,
    ) -> None:
        resolved_url = base_url or os.environ.get("THREE_PIN_API_URL", "http://127.0.0.1:8000")
        self.base_url = resolved_url.rstrip("/")
        raw_token = api_token if api_token is not None else os.environ.get("THREE_PIN_API_TOKEN", "")
        self.api_token: str | None = raw_token.strip() or None
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            trust_env=False,
        )

    def set_api_token(self, token: str | None) -> None:
        """Update the Bearer token sent on subsequent backend requests."""
        self.api_token = token.strip() if token and token.strip() else None

    def close(self) -> None:
        """Close the underlying httpx Client if owned by this instance."""
        if self._owns_client:
            self._client.close()

    def _extract_error_message(self, response: httpx.Response) -> str:
        """Extract a clean human-readable message from an HTTP error response."""
        detail: str | None = None
        try:
            payload = response.json()
            if isinstance(payload, dict) and "detail" in payload:
                raw_detail = payload["detail"]
                detail = raw_detail if isinstance(raw_detail, str) else str(raw_detail)
        except Exception:
            detail = None

        code = response.status_code
        if code == 401:
            return (
                "Authentication failed: missing or invalid API token. "
                "Set THREE_PIN_API_TOKEN or enter the token."
            )
        if code == 403:
            return detail or "Access forbidden by the 3PIN backend."
        if code == 404:
            return detail or "Requested resource was not found."
        if code == 409:
            return detail or "Action not allowed while a run or approval is active."
        if code == 422:
            return detail or "Invalid agent or workspace path."
        if code == 503:
            return detail or "Backend storage or Git is unavailable."
        return detail or f"Server returned HTTP {code}."

    def _send_request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Execute an HTTP request and map transport/HTTP failures to ApiClientError."""
        headers = (
            {"Authorization": f"Bearer {self.api_token}"} if self.api_token else None
        )
        try:
            response = self._client.request(
                method, path, json=json_body, params=params, headers=headers
            )
        except httpx.ConnectError as exc:
            raise ApiClientError(
                f"Cannot reach 3PIN backend at {self.base_url}. Is FastAPI running?"
            ) from exc
        except httpx.TimeoutException as exc:
            raise ApiClientError(
                f"Request to 3PIN backend timed out ({method} {path})."
            ) from exc
        except httpx.HTTPError as exc:
            raise ApiClientError(f"Network error contacting backend: {exc}") from exc

        if response.status_code >= 400:
            raise ApiClientError(
                self._extract_error_message(response),
                status_code=response.status_code,
            )
        return response

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """Execute an HTTP request and return decoded JSON (or None for 204)."""
        response = self._send_request(
            method, path, json_body=json_body, params=params
        )
        if response.status_code == 204:
            return None
        return response.json()

    def health(self) -> dict[str, Any]:
        """Check backend health status."""
        return dict(self._request("GET", "/health"))

    def get_config(self) -> dict[str, Any]:
        """Fetch local setup state and allowed folders from GET /config."""
        return dict(self._request("GET", "/config"))

    def save_config(
        self,
        allowed_workspace_roots: list[str],
        *,
        worktree_root: str | None = None,
        confirm_broad_roots: bool = False,
    ) -> dict[str, Any]:
        """Persist allowed folders in the data directory via PUT /config."""
        return dict(
            self._request(
                "PUT",
                "/config",
                json_body={
                    "allowed_workspace_roots": allowed_workspace_roots,
                    "worktree_root": worktree_root,
                    "confirm_broad_roots": confirm_broad_roots,
                },
            )
        )

    def list_agents(self) -> list[dict[str, Any]]:
        """Fetch available agents and their capabilities from GET /agents."""
        return list(self._request("GET", "/agents"))

    def agent_status(self) -> list[dict[str, Any]]:
        """Fetch installed, sign-in guidance, and works status for registered agents."""
        return list(self._request("GET", "/agents/status"))

    def list_threads(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Fetch up to `limit` threads ordered by most recently updated."""
        return list(self._request("GET", "/threads", params={"limit": limit}))

    def create_thread(
        self,
        *,
        title: str = "New thread",
        agent: str = "fake",
        workspace: str = ".",
    ) -> dict[str, Any]:
        """Create a new thread via POST /threads."""
        return dict(
            self._request(
                "POST",
                "/threads",
                json_body={"title": title, "agent": agent, "workspace": workspace},
            )
        )

    def get_thread(self, thread_id: str) -> dict[str, Any]:
        """Fetch thread details and persisted messages via GET /threads/{id}."""
        return dict(self._request("GET", f"/threads/{thread_id}"))

    def list_runs(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Fetch recent run summaries via GET /runs."""
        return list(self._request("GET", "/runs", params={"limit": limit}))

    def get_run(self, run_id: str) -> dict[str, Any]:
        """Fetch one complete run trace via GET /runs/{id}."""
        return dict(self._request("GET", f"/runs/{run_id}"))

    def export_run(self, run_id: str) -> str:
        """Fetch one run trace as downloadable JSON text via GET /runs/{id}/export."""
        response = self._send_request("GET", f"/runs/{run_id}/export")
        return response.text

    def get_model_options(self, thread_id: str) -> list[dict[str, str]]:
        """Fetch model choices reported by the thread's agent."""
        return list(self._request("GET", f"/threads/{thread_id}/model-options"))

    def update_thread(
        self,
        thread_id: str,
        *,
        title: str | None = None,
        agent: str | None = None,
        workspace: str | None = None,
        settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Update thread configuration via PATCH /threads/{id}."""
        body: dict[str, Any] = {}
        if title is not None:
            body["title"] = title
        if agent is not None:
            body["agent"] = agent
        if workspace is not None:
            body["workspace"] = workspace
        if settings is not None:
            body["settings"] = settings
        return dict(self._request("PATCH", f"/threads/{thread_id}", json_body=body))

    def delete_thread(self, thread_id: str) -> None:
        """Delete a thread and its associated messages and event stream."""
        self._request("DELETE", f"/threads/{thread_id}")

    def send_message(self, thread_id: str, content: str) -> dict[str, Any]:
        """Save a user message and start an agent run via POST /threads/{id}/messages."""
        return dict(
            self._request(
                "POST",
                f"/threads/{thread_id}/messages",
                json_body={"content": content},
            )
        )

    def get_events(
        self,
        thread_id: str,
        *,
        after: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Poll live events after the given opaque event cursor."""
        params: dict[str, Any] = {"limit": limit}
        if after is not None:
            params["after"] = after
        return dict(self._request("GET", f"/threads/{thread_id}/events", params=params))

    def stop_thread(self, thread_id: str) -> dict[str, Any]:
        """Stop an active run on the thread via POST /threads/{id}/stop."""
        return dict(self._request("POST", f"/threads/{thread_id}/stop"))

    def new_conversation(self, thread_id: str) -> dict[str, Any]:
        """Clear the stored agent session via POST /threads/{id}/new-conversation."""
        return dict(self._request("POST", f"/threads/{thread_id}/new-conversation"))

    def get_diff(self, thread_id: str) -> dict[str, Any]:
        """Fetch read-only git diff and untracked files via GET /threads/{id}/diff."""
        return dict(self._request("GET", f"/threads/{thread_id}/diff"))

    def submit_approval(
        self,
        thread_id: str,
        request_id: str,
        decision: Literal["approve", "decline"],
    ) -> dict[str, Any]:
        """Submit an Approve or Decline decision via POST /threads/{id}/approvals."""
        return dict(
            self._request(
                "POST",
                f"/threads/{thread_id}/approvals",
                json_body={"request_id": request_id, "decision": decision},
            )
        )
