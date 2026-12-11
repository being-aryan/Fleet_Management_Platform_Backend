from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from app.config import get_settings
from app.core.exceptions import AuthenticationException, ExternalServiceException


class RedisStore(Protocol):
    async def get(self, name: str) -> str | None: ...

    async def set(self, name: str, value: str, ex: int | None = None) -> object: ...

    async def exists(self, name: str) -> int: ...


def token_version_key(user_id: UUID) -> str:
    return f"user:token_version:{user_id}"


def revoked_jti_key(token_id: UUID) -> str:
    return f"jwt:revoked:{token_id}"


async def revoke_token(redis: RedisStore, *, token_id: UUID, expires_at: datetime) -> None:
    ttl = int((expires_at - datetime.now(UTC)).total_seconds())
    if ttl <= 0:
        return
    try:
        await redis.set(revoked_jti_key(token_id), "1", ex=ttl)
    except Exception as error:
        raise ExternalServiceException("Token revocation service is unavailable") from error


async def is_token_revoked(redis: RedisStore, *, token_id: UUID) -> bool:
    try:
        return bool(await redis.exists(revoked_jti_key(token_id)))
    except Exception as error:
        raise ExternalServiceException("Token revocation service is unavailable") from error


async def cache_token_version(redis: RedisStore, *, user_id: UUID, token_version: int) -> None:
    if token_version < 1:
        raise ValueError("Token version must be positive")
    ttl_seconds = get_settings().jwt_refresh_token_ttl_days * 86_400
    try:
        await redis.set(token_version_key(user_id), str(token_version), ex=ttl_seconds)
    except Exception as error:
        raise ExternalServiceException("Token revocation service is unavailable") from error


async def require_matching_token_version(
    redis: RedisStore,
    *,
    user_id: UUID,
    token_version: int,
    fallback_version_loader: Callable[[], Awaitable[int | None]] | None = None,
) -> None:
    try:
        cached_version = await redis.get(token_version_key(user_id))
    except Exception as error:
        raise ExternalServiceException("Token revocation service is unavailable") from error
    if cached_version is None:
        if fallback_version_loader is None:
            raise ExternalServiceException("Token version cache is not initialized")
        db_version = await fallback_version_loader()
        if db_version is None:
            raise AuthenticationException("This account cannot access the platform")
        await cache_token_version(redis, user_id=user_id, token_version=db_version)
        if db_version != token_version:
            raise AuthenticationException("Token has been revoked")
        return
    if not cached_version.isdecimal() or int(cached_version) != token_version:
        raise AuthenticationException("Token has been revoked")
