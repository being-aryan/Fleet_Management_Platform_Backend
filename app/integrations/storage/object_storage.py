import asyncio
import hashlib
import hmac
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlsplit

import httpx

from app.config import Settings, get_settings
from app.core.exceptions import ExternalServiceException


class ObjectStorage(Protocol):
    async def save(self, *, key: str, content: bytes, content_type: str) -> None: ...

    async def read(self, *, key: str) -> bytes: ...

    async def delete(self, *, key: str) -> None: ...


class LocalObjectStorage:
    def __init__(self, root: str) -> None:
        self.root = Path(root).resolve()

    async def save(self, *, key: str, content: bytes, content_type: str) -> None:
        try:
            await asyncio.to_thread(self._save_sync, key, content)
        except OSError as error:
            raise ExternalServiceException("Stored file could not be written") from error

    async def read(self, *, key: str) -> bytes:
        try:
            return await asyncio.to_thread(self._path_for(key).read_bytes)
        except OSError as error:
            raise ExternalServiceException("Stored file could not be read") from error

    async def delete(self, *, key: str) -> None:
        try:
            await asyncio.to_thread(self._path_for(key).unlink, missing_ok=True)
        except OSError as error:
            raise ExternalServiceException("Stored file could not be deleted") from error

    def _save_sync(self, key: str, content: bytes) -> None:
        path = self._path_for(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def _path_for(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if path != self.root and self.root not in path.parents:
            raise ExternalServiceException("Invalid storage key")
        return path


class S3CompatibleObjectStorage:
    def __init__(self, settings: Settings) -> None:
        if not all(
            (
                settings.s3_endpoint_url,
                settings.s3_bucket_name,
                settings.s3_access_key_id,
                settings.s3_secret_access_key,
            )
        ):
            raise ExternalServiceException("S3 storage settings are incomplete")
        self.endpoint = (settings.s3_endpoint_url or "").rstrip("/")
        self.bucket = quote(settings.s3_bucket_name or "", safe="")
        self.region = settings.s3_region
        self.access_key = settings.s3_access_key_id or ""
        self.secret_key = settings.s3_secret_access_key or ""

    async def save(self, *, key: str, content: bytes, content_type: str) -> None:
        await self._request("PUT", key, content, content_type)

    async def read(self, *, key: str) -> bytes:
        response = await self._request("GET", key, b"")
        return response.content

    async def delete(self, *, key: str) -> None:
        await self._request("DELETE", key, b"")

    async def _request(
        self, method: str, key: str, content: bytes, content_type: str | None = None
    ) -> httpx.Response:
        endpoint = urlsplit(self.endpoint)
        path = f"{endpoint.path.rstrip('/')}/{self.bucket}/{quote(key, safe='/')}"
        url = f"{endpoint.scheme}://{endpoint.netloc}{path}"
        now = datetime.now(UTC)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(content).hexdigest()
        host = endpoint.netloc
        headers_to_sign = {
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if content_type is not None:
            headers_to_sign["content-type"] = content_type
        signed_headers = ";".join(sorted(headers_to_sign))
        canonical_headers = "".join(
            f"{name}:{headers_to_sign[name]}\n" for name in sorted(headers_to_sign)
        )
        canonical_request = "\n".join(
            (
                method,
                path,
                "",
                canonical_headers,
                signed_headers,
                payload_hash,
            )
        )
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            (
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode()).hexdigest(),
            )
        )
        signing_key = self._signing_key(date_stamp)
        signature = hmac.new(signing_key, string_to_sign.encode(), hashlib.sha256).hexdigest()
        headers = {
            "Authorization": (
                f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
                f"SignedHeaders={signed_headers}, Signature={signature}"
            ),
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if content_type is not None:
            headers["content-type"] = content_type
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.request(method, url, content=content, headers=headers)
                response.raise_for_status()
                return response
        except httpx.HTTPError as error:
            raise ExternalServiceException("S3-compatible storage request failed") from error

    def _signing_key(self, date_stamp: str) -> bytes:
        date_key = hmac.new(
            f"AWS4{self.secret_key}".encode(), date_stamp.encode(), hashlib.sha256
        ).digest()
        region_key = hmac.new(date_key, self.region.encode(), hashlib.sha256).digest()
        service_key = hmac.new(region_key, b"s3", hashlib.sha256).digest()
        return hmac.new(service_key, b"aws4_request", hashlib.sha256).digest()


def create_object_storage() -> ObjectStorage:
    settings = get_settings()
    if settings.storage_backend == "s3":
        return S3CompatibleObjectStorage(settings)
    return LocalObjectStorage(settings.local_storage_root)
