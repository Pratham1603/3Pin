from typing import Any

from pymongo import AsyncMongoClient

from backend.app.config import Settings


def create_mongo_client(settings: Settings) -> AsyncMongoClient[dict[str, Any]]:
    """Create a PyMongo async client configured for the application."""
    return AsyncMongoClient(
        settings.mongo_uri,
        tz_aware=True,
        serverSelectionTimeoutMS=2000,
        connectTimeoutMS=2000,
    )


async def ping_mongo(client: AsyncMongoClient[dict[str, Any]]) -> bool:
    """Return True if MongoDB responds to a ping command."""
    try:
        await client.admin.command("ping")
        return True
    except Exception:
        return False
