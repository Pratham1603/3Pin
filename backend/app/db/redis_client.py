from redis.asyncio import Redis

from backend.app.config import Settings


def create_redis_client(settings: Settings) -> Redis:
    """Create an async Redis client configured for live event streams."""
    return Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )


async def ping_redis(client: Redis) -> bool:
    """Return True if Redis responds to PING."""
    try:
        return bool(await client.ping())
    except Exception:
        return False
