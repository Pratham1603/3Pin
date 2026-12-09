from redis.asyncio import Redis

from backend.app.config import Settings
from backend.app.models.events import AgentEvent

STREAM_MAX_LEN = 5000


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


def thread_stream_key(thread_id: str) -> str:
    """Return the Redis Stream key for a thread's live events."""
    return f"thread:{thread_id}:events"


async def append_stream_event(client: Redis, event: AgentEvent) -> str:
    """Push an AgentEvent onto the thread's Redis Stream and return its stream ID."""
    stream_id = await client.xadd(
        thread_stream_key(event.thread_id),
        event.to_stream_fields(),
        maxlen=STREAM_MAX_LEN,
        approximate=True,
    )
    return str(stream_id)


async def read_stream_events(
    client: Redis,
    thread_id: str,
    *,
    after: str | None = None,
    count: int = 200,
) -> list[AgentEvent]:
    """Read AgentEvents from a thread's Redis Stream strictly after `after`."""
    min_id = f"({after}" if after and after not in ("0", "0-0") else "-"
    entries = await client.xrange(
        thread_stream_key(thread_id),
        min=min_id,
        max="+",
        count=count,
    )
    return [AgentEvent.from_stream_entry(str(stream_id), fields) for stream_id, fields in entries]
