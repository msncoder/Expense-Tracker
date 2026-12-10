"""Async Redis connection pool and health utilities."""

from collections.abc import AsyncGenerator

from redis.asyncio import Redis

from app.core.config import settings

_redis_client: Redis | None = None


def create_redis_client(url: str | None = None) -> Redis:
    """Create a configured async Redis client."""
    return Redis.from_url(
        url or settings.REDIS_URL,
        encoding="utf-8",
        decode_responses=True,
    )


async def init_redis() -> Redis:
    """Initialize the shared application Redis client."""
    global _redis_client
    if _redis_client is None:
        _redis_client = create_redis_client()
    return _redis_client


async def close_redis() -> None:
    """Close the shared Redis client on application shutdown."""
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
        _redis_client = None


async def get_redis() -> AsyncGenerator[Redis, None]:
    """FastAPI dependency yielding the active async Redis client."""
    client = await init_redis()
    yield client


async def check_redis_health() -> bool:
    """Verify Redis connectivity using PING."""
    try:
        client = await init_redis()
        return bool(await client.ping())
    except Exception:
        return False
