from __future__ import annotations

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.exceptions import register_exception_handlers
from app.middleware.body_limit import BodySizeLimitMiddleware
from app.middleware.request_id import RequestIDMiddleware
from app.schemas.payment_schema import BookingCheckoutRequest


def test_checkout_redirect_urls_enforce_allowed_hosts() -> None:
    ok = BookingCheckoutRequest(
        success_url="http://localhost:3000/payments/success",
        cancel_url="http://localhost:3000/payments/cancel",
    )
    assert ok.success_url == "http://localhost:3000/payments/success"

    with pytest.raises(ValidationError, match="allowed origins"):
        BookingCheckoutRequest(success_url="https://evil.example.com/phish")

    with pytest.raises(ValidationError, match="credentials"):
        BookingCheckoutRequest(success_url="http://user:pass@localhost:3000/payments/success")


def test_body_size_limit_middleware_blocks_oversized_json_and_skips_uploads() -> None:
    test_app = FastAPI()
    register_exception_handlers(test_app)
    test_app.add_middleware(BodySizeLimitMiddleware, max_bytes=100)
    test_app.add_middleware(RequestIDMiddleware)

    @test_app.post("/echo")
    async def echo(request: Request) -> dict[str, int]:
        raw = await request.body()
        return {"size": len(raw)}

    @test_app.post("/vehicles/1/images")
    async def upload(request: Request) -> dict[str, int]:
        raw = await request.body()
        return {"size": len(raw)}

    with TestClient(test_app) as client:
        small = client.post("/echo", json={"ok": True})
        assert small.status_code == 200

        oversized = client.post("/echo", content=b"x" * 150)
        assert oversized.status_code == 413
        body = oversized.json()
        assert body["error"]["code"] == "payload_too_large"
        assert body["request_id"]

        upload_res = client.post("/vehicles/1/images", content=b"x" * 150)
        assert upload_res.status_code == 200
        assert upload_res.json()["size"] == 150


def test_unhandled_exception_handler_returns_safe_json_with_request_id() -> None:
    test_app = FastAPI()
    register_exception_handlers(test_app)
    test_app.add_middleware(RequestIDMiddleware)

    @test_app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("sensitive internal driver message")

    with TestClient(test_app, raise_server_exceptions=False) as client:
        res = client.get("/boom")
        assert res.status_code == 500
        payload = res.json()
        assert payload["error"]["code"] == "internal_error"
        assert payload["error"]["message"] == "Something went wrong"
        assert "sensitive internal" not in res.text
        assert payload["request_id"]
