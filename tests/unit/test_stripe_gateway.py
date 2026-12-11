import hashlib
import hmac
import json
import time
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from app.config import Settings
from app.core.exceptions import ApplicationException
from app.integrations.payments.stripe import (
    StripePaymentGateway,
    amount_to_minor_units,
    flatten_form_params,
    minor_units_to_amount,
    safe_stripe_failure,
)


def _sign_stripe_payload(payload: bytes, secret: str, ts: int) -> str:
    signed = f"{ts}.{payload.decode()}".encode()
    digest = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def test_amount_conversions_round_half_up() -> None:
    assert amount_to_minor_units(Decimal("1500.50")) == 150050
    assert amount_to_minor_units(Decimal("99.995")) == 10000
    assert minor_units_to_amount(150050) == Decimal("1500.50")


def test_flatten_form_params_encodes_nested_structures() -> None:
    pairs = dict(
        flatten_form_params(
            {
                "mode": "payment",
                "cancel_at_period_end": True,
                "optional": None,
                "line_items": [{"price": "price_123", "quantity": 1}],
                "metadata": {"booking_id": "abc"},
            }
        )
    )
    assert pairs == {
        "mode": "payment",
        "cancel_at_period_end": "true",
        "line_items[0][price]": "price_123",
        "line_items[0][quantity]": "1",
        "metadata[booking_id]": "abc",
    }


def test_verify_webhook_signature_accepts_valid_event() -> None:
    secret = "whsec_test_secret_value"
    gateway = StripePaymentGateway(
        Settings(stripe_webhook_secret=secret, stripe_webhook_tolerance_seconds=300)
    )
    payload = json.dumps(
        {
            "id": "evt_123",
            "type": "checkout.session.completed",
            "created": int(time.time()),
            "data": {"object": {"id": "cs_test_123", "mode": "payment"}},
        }
    ).encode()
    header = _sign_stripe_payload(payload, secret, int(time.time()))

    event = gateway.verify_webhook_signature(payload=payload, signature_header=header)

    assert event.event_id == "evt_123"
    assert event.event_type == "checkout.session.completed"
    assert event.data_object["id"] == "cs_test_123"


def test_verify_webhook_signature_rejects_expired_tampered_or_missing() -> None:
    secret = "whsec_test_secret_value"
    gateway = StripePaymentGateway(
        Settings(stripe_webhook_secret=secret, stripe_webhook_tolerance_seconds=300)
    )
    payload = json.dumps(
        {"id": "evt_1", "type": "invoice.paid", "data": {"object": {"id": "in_1"}}}
    ).encode()

    with pytest.raises(ApplicationException, match="Missing Stripe-Signature"):
        gateway.verify_webhook_signature(payload=payload, signature_header="")

    stale_ts = int(time.time()) - 600
    stale_header = _sign_stripe_payload(payload, secret, stale_ts)
    with pytest.raises(ApplicationException, match="expired"):
        gateway.verify_webhook_signature(payload=payload, signature_header=stale_header)

    now = int(time.time())
    valid_header = _sign_stripe_payload(payload, secret, now)
    tampered_payload = payload.replace(b"in_1", b"in_9")
    with pytest.raises(ApplicationException, match="mismatch"):
        gateway.verify_webhook_signature(payload=tampered_payload, signature_header=valid_header)


def test_safe_stripe_failure_redacts_arbitrary_body() -> None:
    resp = httpx.Response(
        402,
        json={"error": {"code": "card_declined", "message": "sk_test_leak_never_shown"}},
    )
    msg = safe_stripe_failure("payment", resp)
    assert msg == "Stripe payment failed with HTTP 402 (card_declined)"
    assert "sk_test" not in msg
    assert SimpleNamespace(msg=msg).msg == msg


@pytest.mark.asyncio
async def test_gateway_edge_case_stripe_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = StripePaymentGateway(
        Settings(stripe_secret_key="sk_test_fake", stripe_api_base_url="https://api.stripe.com/v1")
    )
    calls: list[tuple[str, str, dict[str, object] | None]] = []

    async def fake_request(
        method: str,
        path: str,
        *,
        operation: str,
        data: dict[str, object] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, object]:
        calls.append((method, path, data))
        if path == "/subscriptions/sub_123" and method == "GET":
            return {"id": "sub_123", "status": "active", "items": {"data": [{"id": "si_abc"}]}}
        if path == "/subscriptions/sub_123" and method == "POST":
            return {"id": "sub_123", "status": "active", "cancel_at_period_end": False}
        if path == "/invoices/in_999":
            return {"id": "in_999", "hosted_invoice_url": "https://invoice.stripe.com/i/999"}
        if path == "/checkout/sessions/cs_1":
            return {"id": "cs_1", "payment_status": "paid", "status": "complete"}
        return {"id": "ok"}

    monkeypatch.setattr(gateway, "_request", fake_request)

    await gateway.expire_checkout_session(session_id="cs_1")
    session_payload = await gateway.retrieve_checkout_session(session_id="cs_1")
    resumed = await gateway.resume_subscription(stripe_subscription_id="sub_123")
    changed = await gateway.update_subscription_price(
        stripe_subscription_id="sub_123", new_price_id="price_gold"
    )
    invoice = await gateway.retrieve_invoice(invoice_id="in_999")

    assert session_payload["payment_status"] == "paid"
    assert resumed.cancel_at_period_end is False
    assert changed["id"] == "sub_123"
    assert invoice["hosted_invoice_url"] == "https://invoice.stripe.com/i/999"
    assert ("POST", "/checkout/sessions/cs_1/expire", None) in calls
    assert (
        "POST",
        "/subscriptions/sub_123",
        {
            "items": [{"id": "si_abc", "price": "price_gold"}],
            "proration_behavior": "create_prorations",
            "cancel_at_period_end": False,
        },
    ) in calls


@pytest.mark.asyncio
async def test_one_time_checkout_omits_deprecated_payment_method_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = StripePaymentGateway(
        Settings(stripe_secret_key="sk_test_fake", stripe_api_base_url="https://api.stripe.com/v1")
    )
    captured: dict[str, object] = {}

    async def fake_request(
        method: str,
        path: str,
        *,
        operation: str,
        data: dict[str, object] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, object]:
        captured["data"] = data or {}
        return {"id": "cs_test_real", "url": "https://checkout.stripe.com/c/pay/cs_test_real"}

    monkeypatch.setattr(gateway, "_request", fake_request)
    res = await gateway.create_one_time_checkout_session(
        customer_id="cus_123",
        amount=Decimal("1500.00"),
        currency="INR",
        item_name="Rental",
        item_description="Booking",
        success_url="http://localhost:3000/success",
        cancel_url="http://localhost:3000/cancel",
        client_reference_id="bk_1",
        metadata={"booking_id": "bk_1"},
    )
    assert res.session_id == "cs_test_real"
    sent_data = captured["data"]
    assert isinstance(sent_data, dict)
    assert "payment_method_types" not in sent_data
