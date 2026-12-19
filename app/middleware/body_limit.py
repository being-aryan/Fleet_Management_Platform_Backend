from __future__ import annotations

from fastapi.responses import ORJSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import get_settings
from app.core.exceptions import PayloadTooLargeException

_UPLOAD_PATH_SUFFIXES = ("/images", "/documents", "/photos")


class BodySizeLimitMiddleware:
    """Enforce a maximum request body size on non-upload HTTP endpoints."""

    def __init__(self, app: ASGIApp, *, max_bytes: int | None = None) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        if path.endswith(_UPLOAD_PATH_SUFFIXES):
            await self.app(scope, receive, send)
            return

        limit = self.max_bytes or get_settings().json_body_max_bytes
        content_length_raw: str | None = None
        for name, value in scope.get("headers", []):
            if name.lower() == b"content-length":
                content_length_raw = value.decode("latin-1").strip()
                break

        if content_length_raw:
            try:
                content_length = int(content_length_raw)
            except ValueError:
                content_length = 0
            if content_length > limit:
                request_id = scope.get("state", {}).get("request_id")
                response = ORJSONResponse(
                    status_code=413,
                    content={
                        "error": {
                            "code": "payload_too_large",
                            "message": f"Request payload exceeds {limit} bytes limit",
                            "details": None,
                        },
                        "request_id": request_id,
                    },
                )
                await response(scope, receive, send)
                return

        received_bytes = 0

        async def limited_receive() -> Message:
            nonlocal received_bytes
            message: Message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                received_bytes += len(chunk)
                if received_bytes > limit:
                    raise PayloadTooLargeException(f"Request payload exceeds {limit} bytes limit")
            return message

        await self.app(scope, limited_receive, send)
