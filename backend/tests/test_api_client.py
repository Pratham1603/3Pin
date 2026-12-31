import httpx
import pytest

from ui.api_client import ApiClientError, ThreePinClient


def _make_client(handler) -> ThreePinClient:
    transport = httpx.MockTransport(handler)
    raw = httpx.Client(transport=transport, base_url="http://127.0.0.1:8000")
    return ThreePinClient(base_url="http://127.0.0.1:8000", client=raw)


def test_api_client_success_endpoints() -> None:
    """Verify ThreePinClient calls expected paths, payloads, and query params."""
    seen: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.url.query.decode()))
        if request.url.path == "/config" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "configured": True,
                    "allowed_workspace_roots": ["."],
                    "worktree_root": None,
                    "broad_root_warnings": [],
                },
            )
        if request.url.path == "/config" and request.method == "PUT":
            return httpx.Response(
                200,
                json={
                    "configured": True,
                    "allowed_workspace_roots": ["C:\\sandbox"],
                    "worktree_root": None,
                    "broad_root_warnings": [],
                },
            )
        if request.url.path == "/agents":
            return httpx.Response(200, json=[{"name": "fake", "display_name": "Fake Agent"}])
        if request.url.path == "/agents/status":
            return httpx.Response(
                200,
                json=[{"name": "fake", "installed": True, "works": "not_tested"}],
            )
        if request.url.path == "/threads" and request.method == "POST":
            return httpx.Response(201, json={"id": "t1", "title": "New thread", "status": "idle"})
        if request.url.path == "/threads" and request.method == "GET":
            return httpx.Response(200, json=[{"id": "t1", "title": "New thread"}])
        if request.url.path == "/threads/t1" and request.method == "GET":
            return httpx.Response(200, json={"id": "t1", "messages": []})
        if request.url.path == "/threads/t1" and request.method == "DELETE":
            return httpx.Response(204)
        if request.url.path == "/threads/t1" and request.method == "PATCH":
            return httpx.Response(200, json={"id": "t1", "agent": "fake", "workspace": "."})
        if request.url.path == "/threads/t1/messages":
            return httpx.Response(202, json={"thread_id": "t1", "run_id": "r1"})
        if request.url.path == "/threads/t1/events":
            return httpx.Response(200, json={"thread_id": "t1", "events": [], "last_id": "e1:10"})
        if request.url.path == "/threads/t1/stop":
            return httpx.Response(200, json={"id": "t1", "status": "stopped"})
        if request.url.path == "/threads/t1/new-conversation":
            return httpx.Response(200, json={"id": "t1", "agent_session_id": None})
        if request.url.path == "/threads/t1/diff":
            return httpx.Response(
                200,
                json={
                    "is_git_repo": True,
                    "diff": "+hello",
                    "untracked_files": ["a.txt"],
                    "truncated": False,
                },
            )
        if request.url.path == "/threads/t1/approvals":
            return httpx.Response(
                200,
                json={"id": "t1", "status": "running", "awaiting_approval": False},
            )
        if request.url.path == "/threads/t1/model-options":
            return httpx.Response(
                200,
                json=[
                    {"value": "fake/default", "name": "Fake Default"},
                    {"value": "fake/fast", "name": "Fake Fast"},
                ],
            )
        if request.url.path == "/runs" and request.method == "GET":
            return httpx.Response(
                200,
                json=[
                    {
                        "run_id": "r1",
                        "thread_id": "t1",
                        "agent": "fake",
                        "outcome": "completed",
                        "duration_ms": 100,
                        "event_count": 2,
                        "tool_call_count": 1,
                    }
                ],
            )
        if request.url.path == "/runs/r1" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "run_id": "r1",
                    "thread_id": "t1",
                    "agent": "fake",
                    "outcome": "completed",
                    "events": [{"seq": 1, "type": "status", "text": "ok"}],
                    "tool_calls": [],
                },
            )
        if request.url.path == "/runs/r1/export" and request.method == "GET":
            return httpx.Response(
                200,
                text='{"run_id": "r1"}',
                headers={"Content-Type": "application/json"},
            )
        return httpx.Response(404, json={"detail": "Not found"})

    client = _make_client(handler)
    assert client.get_config()["configured"] is True
    assert client.save_config(["."], confirm_broad_roots=True)[
        "allowed_workspace_roots"
    ] == ["C:\\sandbox"]
    assert client.list_agents()[0]["name"] == "fake"
    assert client.agent_status()[0]["works"] == "not_tested"
    assert client.create_thread()["id"] == "t1"
    assert len(client.list_threads(limit=20)) == 1
    assert client.get_thread("t1")["id"] == "t1"
    client.delete_thread("t1")
    assert client.get_model_options("t1")[1]["value"] == "fake/fast"
    assert client.update_thread("t1", agent="fake")["agent"] == "fake"
    assert client.send_message("t1", "hello")["run_id"] == "r1"
    ev = client.get_events("t1", after="e1:9")
    assert ev["last_id"] == "e1:10"
    assert client.stop_thread("t1")["status"] == "stopped"
    assert client.new_conversation("t1")["agent_session_id"] is None
    diff = client.get_diff("t1")
    assert diff["is_git_repo"] is True
    assert diff["untracked_files"] == ["a.txt"]
    approved = client.submit_approval("t1", "req-1", "approve")
    assert approved["awaiting_approval"] is False
    assert len(client.list_runs(limit=10)) == 1
    assert client.get_run("r1")["run_id"] == "r1"
    assert client.export_run("r1") == '{"run_id": "r1"}'

    assert ("GET", "/runs", "limit=10") in seen
    assert ("GET", "/runs/r1", "") in seen
    assert ("GET", "/runs/r1/export", "") in seen
    assert ("GET", "/threads/t1/events", "limit=200&after=e1%3A9") in seen
    assert ("GET", "/threads", "limit=20") in seen
    assert ("GET", "/agents/status", "") in seen
    assert ("GET", "/config", "") in seen
    assert ("PUT", "/config", "") in seen


@pytest.mark.parametrize(
    ("status_code", "detail", "expected"),
    [
        (401, "Missing or invalid Bearer token.", "Authentication failed"),
        (404, "Thread not found: x", "Thread not found: x"),
        (409, "Thread is already running", "Thread is already running"),
        (422, "Invalid workspace path", "Invalid workspace path"),
        (503, "git executable was not found", "git executable was not found"),
    ],
)
def test_api_client_maps_http_errors(status_code: int, detail: str, expected: str) -> None:
    """Verify HTTP error statuses produce clean ApiClientError messages."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"detail": detail})

    client = _make_client(handler)
    with pytest.raises(ApiClientError) as exc_info:
        client.get_thread("x")

    assert exc_info.value.status_code == status_code
    assert expected in exc_info.value.message


def test_api_client_sends_bearer_token_when_configured() -> None:
    """Verify ThreePinClient attaches Authorization: Bearer when api_token is set."""
    captured_auth: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_auth.append(request.headers.get("Authorization"))
        return httpx.Response(200, json=[])

    raw = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://127.0.0.1:8000")
    client = ThreePinClient(base_url="http://127.0.0.1:8000", api_token="tok-123", client=raw)
    client.list_threads()
    client.set_api_token(None)
    client.list_threads()

    assert captured_auth == ["Bearer tok-123", None]


def test_api_client_maps_connection_and_timeout_errors() -> None:
    """Verify connection refused and timeouts become user-friendly ApiClientError."""

    def conn_error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timed out", request=request)

    c1 = _make_client(conn_error_handler)
    with pytest.raises(ApiClientError) as exc1:
        c1.list_threads()
    assert "Cannot reach 3PIN backend" in exc1.value.message

    c2 = _make_client(timeout_handler)
    with pytest.raises(ApiClientError) as exc2:
        c2.list_threads()
    assert "timed out" in exc2.value.message.lower()
