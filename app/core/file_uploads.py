import hashlib
from typing import Protocol, cast
from uuid import UUID

from fastapi import Request

from app.config import get_settings
from app.core.client_ip import get_client_ip
from app.core.exceptions import (
    ExternalServiceException,
    PayloadTooLargeException,
    RateLimitException,
)
from app.database.redis import redis_client


class UploadRateLimitRedis(Protocol):
    async def incr(self, name: str) -> int: ...

    async def expire(self, name: str, time: int) -> bool: ...


def upload_ip_rate_limit_key(ip_address: str) -> str:
    ip_hash = hashlib.sha256(ip_address.encode("utf-8")).hexdigest()
    return f"upload:rate:ip:{ip_hash}"


def upload_user_rate_limit_key(user_id: UUID) -> str:
    return f"upload:rate:user:{user_id}"


async def enforce_upload_rate_limit(
    request: Request,
    *,
    user_id: UUID | None = None,
    redis: UploadRateLimitRedis | None = None,
) -> None:
    settings = get_settings()
    store = redis or cast(UploadRateLimitRedis, redis_client)
    keys = [upload_ip_rate_limit_key(get_client_ip(request))]
    if user_id is not None:
        keys.append(upload_user_rate_limit_key(user_id))
    for key in keys:
        try:
            attempts = await store.incr(key)
            if attempts == 1:
                await store.expire(key, settings.upload_rate_limit_window_seconds)
        except Exception as error:
            raise ExternalServiceException("Upload rate limiting is unavailable") from error
        if attempts > settings.upload_rate_limit_max_requests:
            raise RateLimitException("Too many file upload requests; please try again later")


async def read_limited_body(request: Request) -> bytes:
    maximum = get_settings().upload_max_bytes
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > maximum:
            raise PayloadTooLargeException("Uploaded file exceeds the configured size limit")
    if not content:
        raise PayloadTooLargeException("Uploaded file is empty")
    return bytes(content)
