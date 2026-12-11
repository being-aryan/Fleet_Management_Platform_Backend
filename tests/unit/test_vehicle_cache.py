import pytest

from app.core.vehicle_cache import (
    cache_vehicle_search,
    invalidate_vehicle_search,
    search_cache_version,
)


class UnavailableRedis:
    async def get(self, name: str) -> str | None:
        raise ConnectionError("Redis is unavailable")

    async def set(self, name: str, value: str, ex: int | None = None) -> None:
        raise ConnectionError("Redis is unavailable")

    async def incr(self, name: str) -> int:
        raise ConnectionError("Redis is unavailable")


@pytest.mark.asyncio
async def test_vehicle_search_cache_degrades_when_redis_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr("app.core.vehicle_cache.redis_client", UnavailableRedis())
    assert await search_cache_version() is None
    await cache_vehicle_search("vehicles:search:test", "{}")
    await invalidate_vehicle_search()
