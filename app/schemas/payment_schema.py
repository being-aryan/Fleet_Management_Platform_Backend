import re
from datetime import datetime
from decimal import Decimal
from typing import Literal, Self
from urllib.parse import urlparse
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import get_settings
from app.models.booking_model import BookingStatus, PaymentStatus
from app.models.payment_model import (
    PaymentTransactionStatus,
    PaymentType,
    SubscriptionInterval,
    SubscriptionStatus,
)

PLAN_CODE_PATTERN = re.compile(r"^[A-Z0-9_]{2,40}$")
CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")


def _allowed_redirect_hosts() -> set[str]:
    settings = get_settings()
    candidates = [
        *settings.cors_origins,
        settings.stripe_success_url,
        settings.stripe_cancel_url,
        settings.stripe_portal_return_url,
    ]
    hosts: set[str] = set()
    for url in candidates:
        parsed = urlparse(url)
        if parsed.netloc:
            hosts.add(parsed.netloc.lower())
    return hosts


def _validate_redirect_url(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if len(stripped) > 2048:
        raise ValueError("Redirect URL must be at most 2048 characters")
    parsed = urlparse(stripped)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Redirect URL must start with http:// or https://")
    if parsed.username or parsed.password:
        raise ValueError("Redirect URL must not contain credentials")
    if get_settings().environment == "production" and parsed.scheme != "https":
        raise ValueError("Production redirect URLs must use https://")
    if parsed.netloc.lower() not in _allowed_redirect_hosts():
        raise ValueError("Redirect URL host is not in the allowed origins list")
    return stripped


class BookingCheckoutRequest(BaseModel):
    success_url: str | None = None
    cancel_url: str | None = None

    @field_validator("success_url", "cancel_url")
    @classmethod
    def validate_urls(cls, value: str | None) -> str | None:
        return _validate_redirect_url(value)


class CheckoutSessionResponse(BaseModel):
    transaction_id: UUID
    booking_id: UUID
    booking_reference: str | None = None
    payment_type: PaymentType
    status: PaymentTransactionStatus
    booking_status: BookingStatus | None = None
    booking_payment_status: PaymentStatus | None = None
    expires_at: datetime | None = None
    amount: Decimal
    currency: str
    stripe_checkout_session_id: str
    checkout_url: str
    publishable_key: str | None = None


class CheckoutStatusResponse(BaseModel):
    transaction_id: UUID
    payment_type: PaymentType
    transaction_status: PaymentTransactionStatus
    amount: Decimal
    refunded_amount: Decimal
    currency: str
    stripe_checkout_session_id: str
    booking_id: UUID | None = None
    booking_reference: str | None = None
    booking_status: BookingStatus | None = None
    booking_payment_status: PaymentStatus | None = None
    subscription_id: UUID | None = None
    subscription_status: SubscriptionStatus | None = None


class PaymentTransactionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    booking_id: UUID | None
    subscription_id: UUID | None
    payment_type: PaymentType
    provider: str
    status: PaymentTransactionStatus
    amount: Decimal
    refunded_amount: Decimal
    currency: str
    stripe_checkout_session_id: str | None
    stripe_payment_intent_id: str | None
    stripe_charge_id: str | None
    stripe_refund_id: str | None
    stripe_invoice_id: str | None
    checkout_url: str | None
    receipt_reference: str | None = None
    is_anomaly: bool = False
    anomaly_reason: str | None = None
    failure_reason: str | None
    created_at: datetime
    updated_at: datetime


class PaymentTransactionPage(BaseModel):
    items: list[PaymentTransactionResponse]
    total: int
    page: int
    page_size: int


class RefundRequest(BaseModel):
    amount: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    reason: str | None = Field(default=None, max_length=255)


class SubscriptionPlanCreate(BaseModel):
    code: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    interval: SubscriptionInterval = SubscriptionInterval.MONTH
    interval_count: int = Field(default=1, ge=1, le=12)
    price_amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    discount_percent: Decimal = Field(default=Decimal("0.00"), ge=0, le=100)
    waive_security_deposit: bool = False

    @field_validator("code")
    @classmethod
    def normalize_code(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not PLAN_CODE_PATTERN.fullmatch(normalized):
            raise ValueError("Plan code must contain only A-Z, 0-9, or underscores")
        return normalized

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Plan name cannot be blank")
        return normalized

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not CURRENCY_PATTERN.fullmatch(normalized):
            raise ValueError("Currency must be a 3-letter ISO code")
        return normalized


class SubscriptionPlanUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    price_amount: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    discount_percent: Decimal | None = Field(default=None, ge=0, le=100)
    waive_security_deposit: bool | None = None
    is_active: bool | None = None
    existing_subscribers_policy: Literal["GRANDFATHER", "MIGRATE_NEXT_CYCLE"] = "GRANDFATHER"
    notify_existing_subscribers: bool = True

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Plan name cannot be blank")
        return normalized

    @model_validator(mode="after")
    def validate_non_empty(self) -> Self:
        updatable_fields = {
            "name",
            "description",
            "price_amount",
            "discount_percent",
            "waive_security_deposit",
            "is_active",
        }
        if not (self.model_fields_set & updatable_fields):
            raise ValueError("At least one field must be updated")
        for field in (
            "name",
            "price_amount",
            "discount_percent",
            "waive_security_deposit",
            "is_active",
        ):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class SubscriptionPlanResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    code: str
    name: str
    description: str | None
    interval: SubscriptionInterval
    interval_count: int
    price_amount: Decimal
    currency: str
    discount_percent: Decimal
    waive_security_deposit: bool
    stripe_product_id: str | None
    stripe_price_id: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class SubscriptionCheckoutRequest(BaseModel):
    plan_id: UUID
    success_url: str | None = None
    cancel_url: str | None = None

    @field_validator("success_url", "cancel_url")
    @classmethod
    def validate_urls(cls, value: str | None) -> str | None:
        return _validate_redirect_url(value)


class SubscriptionCheckoutResponse(BaseModel):
    subscription_id: UUID
    plan_id: UUID
    stripe_checkout_session_id: str
    checkout_url: str
    publishable_key: str | None = None


class SubscriptionCancelRequest(BaseModel):
    immediate: bool = False


class BillingPortalRequest(BaseModel):
    return_url: str | None = None

    @field_validator("return_url")
    @classmethod
    def validate_return_url(cls, value: str | None) -> str | None:
        return _validate_redirect_url(value)


class BillingPortalResponse(BaseModel):
    url: str


class CustomerSubscriptionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    plan_id: UUID
    status: SubscriptionStatus
    stripe_customer_id: str | None
    stripe_subscription_id: str | None
    locked_price_amount: Decimal | None = None
    locked_stripe_price_id: str | None = None
    is_grandfathered: bool = False
    pending_price_amount: Decimal | None = None
    price_change_effective_at: datetime | None = None
    price_change_notified_at: datetime | None = None
    current_period_start: datetime | None
    current_period_end: datetime | None
    cancel_at_period_end: bool
    cancelled_at: datetime | None
    created_at: datetime
    updated_at: datetime


class CustomerSubscriptionPage(BaseModel):
    items: list[CustomerSubscriptionResponse]
    total: int
    page: int
    page_size: int


class StripeWebhookAck(BaseModel):
    received: bool = True
    event_id: str
    event_type: str
    status: str


class RefundPreviewResponse(BaseModel):
    booking_id: UUID
    booking_reference: str
    booking_status: BookingStatus
    payment_status: PaymentStatus
    total_paid: Decimal
    security_deposit_amount: Decimal
    cancellation_fee_amount: Decimal
    refundable_amount: Decimal
    policy_applied: str
    hours_until_pickup: float
    free_cancellation_hours: int
    late_cancellation_fee_percent: Decimal


class OfflinePaymentRequest(BaseModel):
    amount: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    payment_mode: str = Field(default="CASH", min_length=2, max_length=32)
    receipt_reference: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=500)

    @field_validator("payment_mode")
    @classmethod
    def normalize_mode(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not normalized:
            raise ValueError("payment_mode cannot be blank")
        return normalized


class OfflineRefundRequest(BaseModel):
    amount: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    receipt_reference: str | None = Field(default=None, max_length=128)
    reason: str | None = Field(default=None, max_length=255)


class DepositSettlementRequest(BaseModel):
    deduct_damage_fee: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    receipt_reference: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=500)


class DepositSettlementResponse(BaseModel):
    booking_id: UUID
    booking_reference: str
    security_deposit_amount: Decimal
    damage_fee_deducted: Decimal
    late_fee_deducted: Decimal
    deposit_refunded_amount: Decimal
    remaining_balance_due: Decimal
    payment_status: PaymentStatus
    refund_transaction_id: UUID | None = None
    refund_provider: str | None = None
    settled_at: datetime


class AnomalyResolveRequest(BaseModel):
    action: Literal["REFUND", "DISMISS"] = "REFUND"
    reason: str | None = Field(default=None, max_length=255)


class SubscriptionChangePlanRequest(BaseModel):
    new_plan_id: UUID
    proration_behavior: Literal["create_prorations", "none", "always_invoice"] = "create_prorations"


class SubscriptionRetryPaymentResponse(BaseModel):
    subscription_id: UUID
    status: SubscriptionStatus
    stripe_invoice_id: str | None = None
    hosted_invoice_url: str | None = None
    amount_due: Decimal | None = None
    currency: str | None = None


class AdminSubscriptionCancelRequest(BaseModel):
    immediate: bool = True
    reason: str | None = Field(default=None, max_length=255)
