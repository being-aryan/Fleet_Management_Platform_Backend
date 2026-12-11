import struct
import zlib
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.exceptions import ExternalServiceException, RateLimitException
from app.core.file_uploads import enforce_upload_rate_limit
from app.core.file_validation import InvalidFileException, sanitize_image, validate_pdf
from app.integrations.storage.object_storage import LocalObjectStorage


def png_chunk(kind: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def test_jpeg_validation_removes_exif_segment() -> None:
    frame = b"\x08\x00\x01\x00\x01\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    jpeg = (
        b"\xff\xd8\xff\xe1\x00\x06Exif"
        + b"\xff\xc0\x00\x11"
        + frame
        + b"\xff\xda\x00\x02pixels\xff\xd9"
    )
    sanitized, suffix = sanitize_image(jpeg, content_type="image/jpeg")
    assert suffix == ".jpg"
    assert b"Exif" not in sanitized
    assert sanitized.startswith(b"\xff\xd8")


def test_png_validation_removes_metadata_chunks() -> None:
    header = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", header)
        + png_chunk(b"eXIf", b"private-metadata")
        + png_chunk(b"IDAT", b"pixels")
        + png_chunk(b"IEND", b"")
    )
    sanitized, suffix = sanitize_image(png, content_type="image/png")
    assert suffix == ".png"
    assert b"private-metadata" not in sanitized


def test_upload_validation_rejects_mismatched_media_types() -> None:
    with pytest.raises(InvalidFileException):
        sanitize_image(b"%PDF-1.7", content_type="image/jpeg")
    with pytest.raises(InvalidFileException):
        validate_pdf(b"not a pdf", content_type="application/pdf")
    with pytest.raises(InvalidFileException, match="embedded scripts"):
        validate_pdf(b"%PDF-1.7\n/JavaScript (alert(1))", content_type="application/pdf")


@pytest.mark.asyncio
async def test_local_storage_round_trip_and_key_traversal_guard(tmp_path) -> None:
    storage = LocalObjectStorage(str(tmp_path / "objects"))
    await storage.save(
        key="vehicles/one/test.pdf", content=b"%PDF-1.7", content_type="application/pdf"
    )
    assert await storage.read(key="vehicles/one/test.pdf") == b"%PDF-1.7"
    await storage.delete(key="vehicles/one/test.pdf")
    with pytest.raises(ExternalServiceException):
        await storage.read(key="../outside.pdf")


class FakeUploadRedis:
    def __init__(self, *, fail: bool = False) -> None:
        self.counts: dict[str, int] = {}
        self.expirations: dict[str, int] = {}
        self.fail = fail

    async def incr(self, name: str) -> int:
        if self.fail:
            raise ConnectionError("redis down")
        self.counts[name] = self.counts.get(name, 0) + 1
        return self.counts[name]

    async def expire(self, name: str, time: int) -> bool:
        self.expirations[name] = time
        return True


def make_upload_request(host: str = "127.0.0.1") -> SimpleNamespace:
    return SimpleNamespace(client=SimpleNamespace(host=host), headers={})


@pytest.mark.asyncio
async def test_upload_rate_limit_blocks_excess_requests_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.core.file_uploads.get_settings",
        lambda: SimpleNamespace(
            trusted_proxy_networks=[],
            upload_rate_limit_max_requests=2,
            upload_rate_limit_window_seconds=60,
        ),
    )
    redis = FakeUploadRedis()
    user_id = uuid4()
    request = make_upload_request("203.0.113.10")

    await enforce_upload_rate_limit(request, user_id=user_id, redis=redis)  # type: ignore[arg-type]
    await enforce_upload_rate_limit(request, user_id=user_id, redis=redis)  # type: ignore[arg-type]
    assert len(redis.expirations) == 2

    with pytest.raises(RateLimitException, match="Too many file upload requests"):
        await enforce_upload_rate_limit(request, user_id=user_id, redis=redis)  # type: ignore[arg-type]

    failing_redis = FakeUploadRedis(fail=True)
    with pytest.raises(ExternalServiceException, match="unavailable"):
        await enforce_upload_rate_limit(
            request,
            user_id=user_id,
            redis=failing_redis,  # type: ignore[arg-type]
        )
