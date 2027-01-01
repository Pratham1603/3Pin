import asyncio
from pathlib import Path

import httpx

from backend.app.config import Settings
from backend.app.main import create_app


async def test_api_end_to_end_with_sqlite(tmp_path: Path) -> None:
    """End-to-end API flow backed by an on-disk SQLite database."""
    settings = Settings(
        _env_file=None,
        allowed_workspace_roots=[str(tmp_path)],
        data_dir=str(tmp_path / "data"),
    )
    app = create_app(settings)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        ) as client,
    ):
        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json() == {
            "status": "ok",
            "storage": "ok",
            "storage_backend": "sqlite",
        }
        assert (tmp_path / "data" / "3pin.sqlite3").exists()

        agents = await client.get("/agents")
        assert agents.status_code == 200
        assert any(a["name"] == "fake" for a in agents.json())

        created = await client.post(
            "/threads",
            json={"title": "SQLite E2E", "agent": "fake", "workspace": str(tmp_path)},
        )
        assert created.status_code == 201
        created_thread_id = created.json()["id"]

        run_resp = await client.post(
            f"/threads/{created_thread_id}/messages",
            json={"content": "Run SQLite E2E"},
        )
        assert run_resp.status_code == 202
        assert run_resp.json()["run_id"]

        events = []
        cursor: str | None = None
        event_deadline = asyncio.get_running_loop().time() + 15.0
        while asyncio.get_running_loop().time() < event_deadline:
            params = {"after": cursor} if cursor else {}
            ev = await client.get(
                f"/threads/{created_thread_id}/events", params=params
            )
            assert ev.status_code == 200
            data = ev.json()
            events.extend(data["events"])
            cursor = data["last_id"]
            if any(item["type"] == "done" for item in events):
                break
            await asyncio.sleep(0.05)

        assert any(item["type"] == "done" for item in events)
        assert cursor is not None
        assert cursor.startswith("e1:")

        detail = await client.get(f"/threads/{created_thread_id}")
        assert detail.status_code == 200
        detail_json = detail.json()
        assert detail_json["status"] == "idle"
        assert [m["role"] for m in detail_json["messages"]] == ["user", "assistant"]
        assert "Run SQLite E2E" in detail_json["messages"][1]["content"]
