import hashlib
import hmac
import json
import re
import time
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.core.exceptions import ApplicationException, ExternalServiceException
from app.integrations.payments.base import (
    StripeCheckoutSessionResult,
    StripePortalSessionResult,
    StripeProductPriceResult,
    StripeRefundResult,
    StripeSubscriptionCancelResult,
    VerifiedStripeEvent,
)

MINOR_UNIT_MULTIPLIER = Decimal("100")


def amount_to_minor_units(amount: Decimal) -> int:
    return int((amount * MINOR_UNIT_MULTIPLIER).to_integral_value(rounding=ROUND_HALF_UP))


def minor_units_to_amount(minor_units: int) -> Decimal:
    return (Decimal(minor_units) / MINOR_UNIT_MULTIPLIER).quantize(Decimal("0.01"))


def flatten_form_params(payload: dict[str, Any], prefix: str = "") -> list[tuple[str, str]]:
    """Convert nested dicts/lists into Stripe's bracket-encoded form pairs."""
    pairs: list[tuple[str, str]] = []
    for key, value in payload.items():
        if value is None:
            continue
        field = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, dict):
            pairs.extend(flatten_form_params(value, field))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                item_field = f"{field}[{index}]"
                if isinstance(item, dict):
                    pairs.extend(flatten_form_params(item, item_field))
                elif item is not None:
                    pairs.append((item_field, _encode_scalar(item)))
        else:
            pairs.append((field, _encode_scalar(value)))
    return pairs


def _encode_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def safe_stripe_failure(operation: str, response: httpx.Response) -> str:
    reason = ""
    param = ""
    try:
        error = response.json().get("error", {})
        if isinstance(error, dict):
            reason = str(error.get("code") or error.get("type") or "")
            param = str(error.get("param") or "")
    except (ValueError, AttributeError):
        reason = ""
        param = ""
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "", reason)[:60]
    cleaned_param = re.sub(r"[^A-Za-z0-9_]+", "", param)[:40]
    if cleaned and cleaned_param:
        suffix = f" ({cleaned}: {cleaned_param})"
    elif cleaned:
        suffix = f" ({cleaned})"
    else:
        suffix = ""
    return f"Stripe {operation} failed with HTTP {response.status_code}{suffix}"


class StripePaymentGateway:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def _require_secret_key(self) -> str:
        if not self.settings.stripe_secret_key or not self.settings.stripe_secret_key.strip():
            raise ExternalServiceException("Stripe secret key is not configured")
        return self.settings.stripe_secret_key.strip()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        operation: str,
        data: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        secret_key = self._require_secret_key()
        base_url = self.settings.stripe_api_base_url.rstrip("/")
        headers = {"Authorization": f"Bearer {secret_key}"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        form_data = dict(flatten_form_params(data or {})) if data is not None else None
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.request(
                    method,
                    f"{base_url}{path}",
                    headers=headers,
                    data=form_data,
                )
        except httpx.HTTPError as error:
            raise ExternalServiceException(f"Stripe {operation} request failed") from error
        if response.status_code >= 400:
            raise ExternalServiceException(safe_stripe_failure(operation, response))
        try:
            parsed = response.json()
        except ValueError as error:
            raise ExternalServiceException(f"Stripe {operation} returned invalid JSON") from error
        if not isinstance(parsed, dict):
            raise ExternalServiceException(f"Stripe {operation} returned unexpected payload")
        return parsed

    async def create_customer(self, *, email: str, name: str, metadata: dict[str, str]) -> str:
        payload = await self._request(
            "POST",
            "/customers",
            operation="customer creation",
            data={"email": email, "name": name, "metadata": metadata},
        )
        customer_id = payload.get("id")
        if not customer_id:
            raise ExternalServiceException("Stripe did not return a customer id")
        return str(customer_id)

    async def create_one_time_checkout_session(
        self,
        *,
        customer_id: str,
        amount: Decimal,
        currency: str,
        item_name: str,
        item_description: str,
        success_url: str,
        cancel_url: str,
        client_reference_id: str,
        metadata: dict[str, str],
        idempotency_key: str | None = None,
    ) -> StripeCheckoutSessionResult:
        payload = await self._request(
            "POST",
            "/checkout/sessions",
            operation="checkout session creation",
            idempotency_key=idempotency_key,
            data={
                "mode": "payment",
                "customer": customer_id,
                "success_url": success_url,
                "cancel_url": cancel_url,
                "client_reference_id": client_reference_id,
                "line_items": [
                    {
                        "price_data": {
                            "currency": currency.casefold(),
                            "unit_amount": amount_to_minor_units(amount),
                            "product_data": {
                                "name": item_name,
                                "description": item_description,
                            },
                        },
                        "quantity": 1,
                    }
                ],
                "metadata": metadata,
                "payment_intent_data": {"metadata": metadata},
            },
        )
        session_id = payload.get("id")
        url = payload.get("url")
        if not session_id or not url:
            raise ExternalServiceException("Stripe did not return checkout session details")
        return StripeCheckoutSessionResult(
            session_id=str(session_id),
            url=str(url),
            payment_intent_id=(
                str(payload["payment_intent"]) if payload.get("payment_intent") else None
            ),
        )

    async def _create_price(
        self,
        *,
        product_id: str,
        amount: Decimal,
        currency: str,
        interval: str,
        interval_count: int,
        metadata: dict[str, str],
    ) -> str:
        price = await self._request(
            "POST",
            "/prices",
            operation="price creation",
            data={
                "product": product_id,
                "currency": currency.casefold(),
                "unit_amount": amount_to_minor_units(amount),
                "recurring": {
                    "interval": interval.casefold(),
                    "interval_count": interval_count,
                },
                "metadata": metadata,
            },
        )
        price_id = price.get("id")
        if not price_id:
            raise ExternalServiceException("Stripe did not return a price id")
        return str(price_id)

    async def create_subscription_product_and_price(
        self,
        *,
        name: str,
        description: str | None,
        amount: Decimal,
        currency: str,
        interval: str,
        interval_count: int,
        metadata: dict[str, str],
    ) -> StripeProductPriceResult:
        product = await self._request(
            "POST",
            "/products",
            operation="product creation",
            data={
                "name": name,
                "description": description or None,
                "metadata": metadata,
            },
        )
        product_id = product.get("id")
        if not product_id:
            raise ExternalServiceException("Stripe did not return a product id")
        price_id = await self._create_price(
            product_id=str(product_id),
            amount=amount,
            currency=currency,
            interval=interval,
            interval_count=interval_count,
            metadata=metadata,
        )
        return StripeProductPriceResult(product_id=str(product_id), price_id=price_id)

    async def create_subscription_price(
        self,
        *,
        product_id: str,
        amount: Decimal,
        currency: str,
        interval: str,
        interval_count: int,
        metadata: dict[str, str],
        deactivate_price_id: str | None = None,
    ) -> str:
        new_price_id = await self._create_price(
            product_id=product_id,
            amount=amount,
            currency=currency,
            interval=interval,
            interval_count=interval_count,
            metadata=metadata,
        )
        if deactivate_price_id and deactivate_price_id != new_price_id:
            await self._request(
                "POST",
                f"/prices/{deactivate_price_id}",
                operation="price deactivation",
                data={"active": False},
            )
        return new_price_id

    async def create_subscription_checkout_session(
        self,
        *,
        customer_id: str,
        price_id: str,
        success_url: str,
        cancel_url: str,
        client_reference_id: str,
        metadata: dict[str, str],
        idempotency_key: str | None = None,
    ) -> StripeCheckoutSessionResult:
        payload = await self._request(
            "POST",
            "/checkout/sessions",
            operation="subscription checkout creation",
            idempotency_key=idempotency_key,
            data={
                "mode": "subscription",
                "customer": customer_id,
                "success_url": success_url,
                "cancel_url": cancel_url,
                "client_reference_id": client_reference_id,
                "line_items": [{"price": price_id, "quantity": 1}],
                "metadata": metadata,
                "subscription_data": {"metadata": metadata},
            },
        )
        session_id = payload.get("id")
        url = payload.get("url")
        if not session_id or not url:
            raise ExternalServiceException(
                "Stripe did not return subscription checkout session details"
            )
        return StripeCheckoutSessionResult(session_id=str(session_id), url=str(url))

    @staticmethod
    def _to_subscription_cancel_result(
        payload: dict[str, Any], *, fallback_id: str, default_cancel_flag: bool
    ) -> StripeSubscriptionCancelResult:
        sub_id = str(payload.get("id") or fallback_id)
        return StripeSubscriptionCancelResult(
            subscription_id=sub_id,
            status=str(payload.get("status") or "active"),
            cancel_at_period_end=bool(payload.get("cancel_at_period_end", default_cancel_flag)),
        )

    async def cancel_subscription(
        self, *, stripe_subscription_id: str, immediate: bool = False
    ) -> StripeSubscriptionCancelResult:
        if immediate:
            payload = await self._request(
                "DELETE",
                f"/subscriptions/{stripe_subscription_id}",
                operation="subscription cancellation",
            )
        else:
            payload = await self._request(
                "POST",
                f"/subscriptions/{stripe_subscription_id}",
                operation="subscription cancellation",
                data={"cancel_at_period_end": True},
            )
        return self._to_subscription_cancel_result(
            payload, fallback_id=stripe_subscription_id, default_cancel_flag=not immediate
        )

    async def resume_subscription(
        self, *, stripe_subscription_id: str
    ) -> StripeSubscriptionCancelResult:
        payload = await self._request(
            "POST",
            f"/subscriptions/{stripe_subscription_id}",
            operation="subscription resumption",
            data={"cancel_at_period_end": False},
        )
        return self._to_subscription_cancel_result(
            payload, fallback_id=stripe_subscription_id, default_cancel_flag=False
        )

    async def retrieve_subscription(self, *, stripe_subscription_id: str) -> dict[str, Any]:
        return await self._request(
            "GET",
            f"/subscriptions/{stripe_subscription_id}",
            operation="subscription retrieval",
        )

    async def update_subscription_price(
        self,
        *,
        stripe_subscription_id: str,
        new_price_id: str,
        proration_behavior: str = "create_prorations",
    ) -> dict[str, Any]:
        current = await self.retrieve_subscription(stripe_subscription_id=stripe_subscription_id)
        items_data = (current.get("items") or {}).get("data") or []
        if not items_data or not isinstance(items_data[0], dict) or not items_data[0].get("id"):
            raise ExternalServiceException("Stripe subscription has no updatable item")
        item_id = str(items_data[0]["id"])
        return await self._request(
            "POST",
            f"/subscriptions/{stripe_subscription_id}",
            operation="subscription plan change",
            data={
                "items": [{"id": item_id, "price": new_price_id}],
                "proration_behavior": proration_behavior,
                "cancel_at_period_end": False,
            },
        )

    async def retrieve_invoice(self, *, invoice_id: str) -> dict[str, Any]:
        return await self._request(
            "GET",
            f"/invoices/{invoice_id}",
            operation="invoice retrieval",
        )

    async def expire_checkout_session(self, *, session_id: str) -> None:
        await self._request(
            "POST",
            f"/checkout/sessions/{session_id}/expire",
            operation="checkout session expiration",
        )

    async def retrieve_checkout_session(self, *, session_id: str) -> dict[str, Any]:
        return await self._request(
            "GET",
            f"/checkout/sessions/{session_id}",
            operation="checkout session retrieval",
        )

    async def retrieve_payment_intent(self, *, payment_intent_id: str) -> dict[str, Any]:
        return await self._request(
            "GET",
            f"/payment_intents/{payment_intent_id}",
            operation="payment intent retrieval",
        )

    async def create_billing_portal_session(
        self, *, customer_id: str, return_url: str
    ) -> StripePortalSessionResult:
        payload = await self._request(
            "POST",
            "/billing_portal/sessions",
            operation="billing portal session creation",
            data={"customer": customer_id, "return_url": return_url},
        )
        session_id = payload.get("id")
        url = payload.get("url")
        if not session_id or not url:
            raise ExternalServiceException("Stripe did not return billing portal URL")
        return StripePortalSessionResult(session_id=str(session_id), url=str(url))

    async def create_refund(
        self,
        *,
        payment_intent_id: str,
        amount: Decimal | None = None,
        reason: str = "requested_by_customer",
        metadata: dict[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> StripeRefundResult:
        request_data: dict[str, Any] = {
            "payment_intent": payment_intent_id,
            "reason": reason,
        }
        if amount is not None:
            request_data["amount"] = amount_to_minor_units(amount)
        if metadata:
            request_data["metadata"] = metadata
        payload = await self._request(
            "POST",
            "/refunds",
            operation="refund creation",
            data=request_data,
            idempotency_key=idempotency_key,
        )
        refund_id = payload.get("id")
        if not refund_id:
            raise ExternalServiceException("Stripe did not return a refund id")
        return StripeRefundResult(
            refund_id=str(refund_id),
            status=str(payload.get("status") or "pending"),
            amount_minor=int(payload.get("amount") or 0),
        )

    def verify_webhook_signature(
        self, *, payload: bytes, signature_header: str
    ) -> VerifiedStripeEvent:
        webhook_secret = self.settings.stripe_webhook_secret
        if not webhook_secret or not webhook_secret.strip():
            raise ExternalServiceException("Stripe webhook secret is not configured")
        if not signature_header:
            raise ApplicationException("Missing Stripe-Signature header")

        timestamp_raw: str | None = None
        v1_signatures: list[str] = []
        for part in signature_header.split(","):
            key, sep, value = part.strip().partition("=")
            if not sep:
                continue
            if key == "t":
                timestamp_raw = value
            elif key == "v1" and value:
                v1_signatures.append(value)

        if not timestamp_raw or not v1_signatures:
            raise ApplicationException("Invalid Stripe-Signature header format")
        try:
            timestamp = int(timestamp_raw)
        except ValueError as error:
            raise ApplicationException("Invalid Stripe-Signature timestamp") from error

        if abs(int(time.time()) - timestamp) > self.settings.stripe_webhook_tolerance_seconds:
            raise ApplicationException("Stripe webhook signature timestamp expired")

        try:
            payload_text = payload.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ApplicationException("Invalid UTF-8 Stripe webhook payload") from error

        signed_payload = f"{timestamp}.{payload_text}".encode()
        expected_sig = hmac.new(
            webhook_secret.strip().encode("utf-8"),
            signed_payload,
            hashlib.sha256,
        ).hexdigest()
        if not any(hmac.compare_digest(expected_sig, candidate) for candidate in v1_signatures):
            raise ApplicationException("Stripe webhook signature mismatch")

        try:
            event_json = json.loads(payload_text)
        except ValueError as error:
            raise ApplicationException("Malformed Stripe webhook JSON") from error
        if not isinstance(event_json, dict):
            raise ApplicationException("Unexpected Stripe webhook payload format")

        event_id = event_json.get("id")
        event_type = event_json.get("type")
        data_object = (event_json.get("data") or {}).get("object")
        if not event_id or not event_type or not isinstance(data_object, dict):
            raise ApplicationException("Incomplete Stripe webhook event structure")

        return VerifiedStripeEvent(
            event_id=str(event_id),
            event_type=str(event_type),
            created=int(event_json.get("created") or timestamp),
            data_object=data_object,
        )
