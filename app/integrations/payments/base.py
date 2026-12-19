from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol


@dataclass(frozen=True)
class StripeCheckoutSessionResult:
    session_id: str
    url: str
    payment_intent_id: str | None = None


@dataclass(frozen=True)
class StripeProductPriceResult:
    product_id: str
    price_id: str


@dataclass(frozen=True)
class StripeRefundResult:
    refund_id: str
    status: str
    amount_minor: int


@dataclass(frozen=True)
class StripePortalSessionResult:
    session_id: str
    url: str


@dataclass(frozen=True)
class StripeSubscriptionCancelResult:
    subscription_id: str
    status: str
    cancel_at_period_end: bool


@dataclass(frozen=True)
class VerifiedStripeEvent:
    event_id: str
    event_type: str
    created: int
    data_object: dict[str, Any]


class PaymentGateway(Protocol):
    async def create_customer(self, *, email: str, name: str, metadata: dict[str, str]) -> str: ...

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
    ) -> StripeCheckoutSessionResult: ...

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
    ) -> StripeProductPriceResult: ...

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
    ) -> str: ...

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
    ) -> StripeCheckoutSessionResult: ...

    async def cancel_subscription(
        self, *, stripe_subscription_id: str, immediate: bool = False
    ) -> StripeSubscriptionCancelResult: ...

    async def resume_subscription(
        self, *, stripe_subscription_id: str
    ) -> StripeSubscriptionCancelResult: ...

    async def retrieve_subscription(self, *, stripe_subscription_id: str) -> dict[str, Any]: ...

    async def update_subscription_price(
        self,
        *,
        stripe_subscription_id: str,
        new_price_id: str,
        proration_behavior: str = "create_prorations",
    ) -> dict[str, Any]: ...

    async def retrieve_invoice(self, *, invoice_id: str) -> dict[str, Any]: ...

    async def expire_checkout_session(self, *, session_id: str) -> None: ...

    async def retrieve_checkout_session(self, *, session_id: str) -> dict[str, Any]: ...

    async def retrieve_payment_intent(self, *, payment_intent_id: str) -> dict[str, Any]: ...

    async def create_billing_portal_session(
        self, *, customer_id: str, return_url: str
    ) -> StripePortalSessionResult: ...

    async def create_refund(
        self,
        *,
        payment_intent_id: str,
        amount: Decimal | None = None,
        reason: str = "requested_by_customer",
        metadata: dict[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> StripeRefundResult: ...

    def verify_webhook_signature(
        self, *, payload: bytes, signature_header: str
    ) -> VerifiedStripeEvent: ...
