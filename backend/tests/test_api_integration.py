import asyncio
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from backend.app.config import Settings
from backend.app.db.mongo import create_mongo_client, ping_mongo
from backend.app.db.redis_client import create_redis_client, ping_redis, thread_stream_key
from backend.app.main import create_app


async def test_live_api_end_to_end_with_docker_mongo_and_redis(tmp_path: Path) -> None:
    """Live end-to-end API flow using real MongoDB and Redis containers."""
    base = Settings(_env_file=".env")
    test_db = f"agenthub_api_test_{uuid4().hex[:8]}"
    settings = Settings(
        _env_file=None,
        mongo_uri=base.mongo_uri,
        mongo_db=test_db,
        redis_url=base.redis_url,
        allowed_workspace_roots=[str(tmp_path)],
    )

    probe_mongo = create_mongo_client(settings)
    probe_redis = create_redis_client(settings)
    reachable = await ping_mongo(probe_mongo) and await ping_redis(probe_redis)
    if not reachable:
        await probe_redis.aclose()
        await probe_mongo.close()
        pytest.skip("Live MongoDB or Redis is not reachable")

    app = create_app(settings)
    created_thread_id: str | None = None

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok", "mongo": "ok", "redis": "ok"}

            agents = await client.get("/agents")
            assert agents.status_code == 200
            assert any(a["name"] == "fake" for a in agents.json())

            created = await client.post(
                "/threads",
                json={"title": "Live E2E", "agent": "fake", "workspace": str(tmp_path)},
            )
            assert created.status_code == 201
            created_thread_id = created.json()["id"]

            run_resp = await client.post(
                f"/threads/{created_thread_id}/messages",
                json={"content": "Run live E2E"},
            )
            assert run_resp.status_code == 202
            assert run_resp.json()["run_id"]

            events = []
            cursor: str | None = None
            for _ in range(40):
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

            detail = await client.get(f"/threads/{created_thread_id}")
            assert detail.status_code == 200
            detail_json = detail.json()
            assert detail_json["status"] == "idle"
            assert [m["role"] for m in detail_json["messages"]] == ["user", "assistant"]
            assert "Run live E2E" in detail_json["messages"][1]["content"]
    finally:
        if created_thread_id is not None:
            await probe_redis.delete(thread_stream_key(created_thread_id))
        await probe_mongo.drop_database(test_db)
        await probe_redis.aclose()
        await probe_mongo.close()
