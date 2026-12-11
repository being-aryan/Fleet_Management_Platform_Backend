from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.core.exceptions import AuthenticationException, ExternalServiceException
from app.core.token_revocation import (
    cache_token_version,
    is_token_revoked,
    require_matching_token_version,
    revoke_token,
    revoked_jti_key,
    token_version_key,
)


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.failure = False

    async def get(self, name: str) -> str | None:
        if self.failure:
            raise ConnectionError
        return self.values.get(name)

    async def set(self, name: str, value: str, ex: int | None = None) -> bool:
        if self.failure:
            raise ConnectionError
        self.values[name] = value
        if ex is not None:
            self.ttls[name] = ex
        return True

    async def exists(self, name: str) -> int:
        if self.failure:
            raise ConnectionError
        return int(name in self.values)


@pytest.mark.asyncio
async def test_revoked_token_is_stored_until_expiration() -> None:
    redis = FakeRedis()
    token_id = uuid4()

    await revoke_token(
        redis, token_id=token_id, expires_at=datetime.now(UTC) + timedelta(minutes=10)
    )

    assert await is_token_revoked(redis, token_id=token_id)
    assert redis.ttls[revoked_jti_key(token_id)] > 0


@pytest.mark.asyncio
async def test_expired_token_is_not_added_to_blocklist() -> None:
    redis = FakeRedis()
    token_id = uuid4()

    await revoke_token(
        redis, token_id=token_id, expires_at=datetime.now(UTC) - timedelta(seconds=1)
    )

    assert not await is_token_revoked(redis, token_id=token_id)


@pytest.mark.asyncio
async def test_token_version_must_match_cached_version() -> None:
    redis = FakeRedis()
    user_id = uuid4()
    await cache_token_version(redis, user_id=user_id, token_version=3)

    await require_matching_token_version(redis, user_id=user_id, token_version=3)
    with pytest.raises(AuthenticationException, match="Token has been revoked"):
        await require_matching_token_version(redis, user_id=user_id, token_version=2)
    assert token_version_key(user_id) in redis.values


@pytest.mark.asyncio
async def test_redis_failure_fails_closed() -> None:
    redis = FakeRedis()
    redis.failure = True

    with pytest.raises(ExternalServiceException):
        await is_token_revoked(redis, token_id=uuid4())


@pytest.mark.asyncio
async def test_token_version_falls_back_to_db_and_repopulates_cache() -> None:
    redis = FakeRedis()
    user_id = uuid4()

    async def load_version() -> int | None:
        return 4

    await require_matching_token_version(
        redis,
        user_id=user_id,
        token_version=4,
        fallback_version_loader=load_version,
    )
    assert redis.values[token_version_key(user_id)] == "4"
    assert redis.ttls[token_version_key(user_id)] > 0

    with pytest.raises(AuthenticationException, match="Token has been revoked"):
        await require_matching_token_version(
            redis,
            user_id=user_id,
            token_version=3,
            fallback_version_loader=load_version,
        )
