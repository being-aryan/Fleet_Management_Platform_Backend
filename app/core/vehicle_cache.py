from typing import Protocol, cast

from app.database.redis import redis_client

VEHICLE_SEARCH_VERSION_KEY = "vehicles:search:version"


class VehicleCacheStore(Protocol):
    async def get(self, name: str) -> str | None: ...

    async def set(self, name: str, value: str, ex: int | None = None) -> object: ...

    async def incr(self, name: str) -> int: ...


async def search_cache_version() -> str | None:
    cache = cast(VehicleCacheStore, redis_client)
    try:
        return await cache.get(VEHICLE_SEARCH_VERSION_KEY) or "0"
    except Exception:
        return None


async def cache_vehicle_search(key: str, value: str) -> None:
    cache = cast(VehicleCacheStore, redis_client)
    try:
        await cache.set(key, value, ex=60)
    except Exception:
        return


async def invalidate_vehicle_search() -> None:
    cache = cast(VehicleCacheStore, redis_client)
    try:
        await cache.incr(VEHICLE_SEARCH_VERSION_KEY)
    except Exception:
        return
