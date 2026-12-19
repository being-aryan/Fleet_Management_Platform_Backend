import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from app.common.utils.pricing import calculate_booking_price, calculate_cancellation_refund
from app.core.authorization import AuthenticatedPrincipal, get_current_principal
from app.core.exceptions import (
    ConflictException,
    ExternalServiceException,
    InvalidRequestException,
)
from app.database.session import get_db
from app.integrations.payments.base import (
    StripeCheckoutSessionResult,
    StripePortalSessionResult,
    StripeProductPriceResult,
    StripeRefundResult,
    StripeSubscriptionCancelResult,
)
from app.integrations.payments.stripe import StripePaymentGateway
from app.main import app
from app.managers.payment_manager import (
    PaymentManager,
    _extract_invoice_subscription_id,
    _extract_period_bounds,
)
from app.managers.subscription_manager import SubscriptionManager
from app.models.booking_model import (
    BookingStatus,
    BookingStatusHistory,
    PaymentStatus,
    RentalType,
    VehicleBlockType,
)
from app.models.fleet_model import Vehicle, VehicleOperationalStatus
from app.models.notification_model import OutboxEvent
from app.models.payment_model import (
    CustomerSubscription,
    PaymentTransactionStatus,
    PaymentType,
    SubscriptionInterval,
    SubscriptionPlan,
    SubscriptionStatus,
)
from app.schemas.payment_schema import (
    AdminSubscriptionCancelRequest,
    AnomalyResolveRequest,
    BillingPortalRequest,
    BookingCheckoutRequest,
    DepositSettlementRequest,
    OfflinePaymentRequest,
    OfflineRefundRequest,
    RefundRequest,
    SubscriptionChangePlanRequest,
    SubscriptionCheckoutRequest,
    SubscriptionPlanCreate,
    SubscriptionPlanUpdate,
)


class AsyncTransaction:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> bool:
        return False


def make_session(
    *,
    scalar_results: list[object] | None = None,
    execute_results: list[object] | None = None,
    flush_side_effect: Exception | None = None,
) -> Mock:
    session = Mock()
    session.sync_session = SimpleNamespace(info={})
    session.begin.return_value = AsyncTransaction()
    session.scalar = AsyncMock(side_effect=scalar_results or [])
    default_scalars = Mock()
    default_scalars.all.return_value = []
    session.scalars = AsyncMock(return_value=default_scalars)
    session.execute = AsyncMock(side_effect=execute_results or [])
    session.add = Mock()
    session.flush = AsyncMock(side_effect=flush_side_effect)
    session.refresh = AsyncMock()
    return session


class FakeGateway(StripePaymentGateway):
    def __init__(self, webhook_secret: str = "whsec_test_123456") -> None:
        super().__init__(
            settings=SimpleNamespace(  # type: ignore[arg-type]
                stripe_secret_key="sk_test_fake",
                stripe_webhook_secret=webhook_secret,
                stripe_webhook_tolerance_seconds=300,
                stripe_api_base_url="https://api.stripe.com/v1",
            )
        )
        self.created_customers: list[str] = []
        self.one_time_checkouts: list[dict[str, object]] = []
        self.sub_checkouts: list[dict[str, object]] = []
        self.refunds: list[dict[str, object]] = []
        self.expired_sessions: list[str] = []
        self.retrieved_sessions: dict[str, dict[str, object]] = {}
        self.resumed_subscriptions: list[str] = []
        self.plan_changes: list[dict[str, object]] = []
        self.created_prices: list[dict[str, object]] = []
        self.fail_refund: bool = False

    async def create_customer(self, *, email: str, name: str, metadata: dict[str, str]) -> str:
        cid = f"cus_fake_{len(self.created_customers) + 1}"
        self.created_customers.append(cid)
        return cid

    async def create_one_time_checkout_session(
        self, **kwargs: object
    ) -> StripeCheckoutSessionResult:
        self.one_time_checkouts.append(kwargs)
        idx = len(self.one_time_checkouts)
        return StripeCheckoutSessionResult(
            session_id=f"cs_test_pay_{idx}",
            url=f"https://checkout.stripe.com/c/pay/cs_test_pay_{idx}",
            payment_intent_id=f"pi_test_{idx}",
        )

    async def create_subscription_product_and_price(
        self, **kwargs: object
    ) -> StripeProductPriceResult:
        return StripeProductPriceResult(product_id="prod_test_1", price_id="price_test_1")

    async def create_subscription_price(self, **kwargs: object) -> str:
        self.created_prices.append(kwargs)
        return f"price_updated_{len(self.created_prices)}"

    async def create_subscription_checkout_session(
        self, **kwargs: object
    ) -> StripeCheckoutSessionResult:
        self.sub_checkouts.append(kwargs)
        idx = len(self.sub_checkouts)
        return StripeCheckoutSessionResult(
            session_id=f"cs_test_sub_{idx}",
            url=f"https://checkout.stripe.com/c/pay/cs_test_sub_{idx}",
        )

    async def cancel_subscription(
        self, *, stripe_subscription_id: str, immediate: bool = False
    ) -> StripeSubscriptionCancelResult:
        return StripeSubscriptionCancelResult(
            subscription_id=stripe_subscription_id,
            status="canceled" if immediate else "active",
            cancel_at_period_end=not immediate,
        )

    async def create_billing_portal_session(
        self, *, customer_id: str, return_url: str
    ) -> StripePortalSessionResult:
        return StripePortalSessionResult(
            session_id="bps_test_1",
            url="https://billing.stripe.com/p/session/bps_test_1",
        )

    async def create_refund(self, **kwargs: object) -> StripeRefundResult:
        if self.fail_refund:
            raise ExternalServiceException("Simulated Stripe refund failure")
        self.refunds.append(kwargs)
        return StripeRefundResult(
            refund_id=f"re_test_{len(self.refunds)}",
            status="succeeded",
            amount_minor=10000,
        )

    async def expire_checkout_session(self, *, session_id: str) -> None:
        self.expired_sessions.append(session_id)

    async def retrieve_checkout_session(self, *, session_id: str) -> dict[str, object]:
        return self.retrieved_sessions.get(
            session_id,
            {
                "id": session_id,
                "mode": "payment",
                "status": "complete",
                "payment_status": "paid",
                "payment_intent": "pi_sync_1",
            },
        )

    async def resume_subscription(
        self, *, stripe_subscription_id: str
    ) -> StripeSubscriptionCancelResult:
        self.resumed_subscriptions.append(stripe_subscription_id)
        return StripeSubscriptionCancelResult(
            subscription_id=stripe_subscription_id,
            status="active",
            cancel_at_period_end=False,
        )

    async def update_subscription_price(
        self,
        *,
        stripe_subscription_id: str,
        new_price_id: str,
        proration_behavior: str = "create_prorations",
    ) -> dict[str, object]:
        self.plan_changes.append(
            {
                "subscription_id": stripe_subscription_id,
                "new_price_id": new_price_id,
                "proration_behavior": proration_behavior,
            }
        )
        return {
            "id": stripe_subscription_id,
            "status": "active",
            "cancel_at_period_end": False,
        }

    async def retrieve_subscription(self, *, stripe_subscription_id: str) -> dict[str, object]:
        return {
            "id": stripe_subscription_id,
            "status": "past_due",
            "cancel_at_period_end": False,
            "latest_invoice": "in_retry_1",
        }

    async def retrieve_invoice(self, *, invoice_id: str) -> dict[str, object]:
        return {
            "id": invoice_id,
            "hosted_invoice_url": "https://invoice.stripe.com/i/retry_1",
            "amount_due": 99900,
            "currency": "inr",
        }


def _make_signed_event(
    *,
    event_id: str,
    event_type: str,
    data_object: dict[str, object],
    secret: str = "whsec_test_123456",
) -> tuple[bytes, str]:
    now = int(time.time())
    payload = json.dumps(
        {"id": event_id, "type": event_type, "created": now, "data": {"object": data_object}}
    ).encode()
    digest = hmac.new(
        secret.encode(), f"{now}.{payload.decode()}".encode(), hashlib.sha256
    ).hexdigest()
    return payload, f"t={now},v1={digest}"


def _sample_vehicle() -> Vehicle:
    return Vehicle(
        id=uuid4(),
        branch_id=uuid4(),
        category_id=uuid4(),
        registration_number="MH12QA0001",
        brand="Toyota",
        model="Innova",
        manufacturing_year=2025,
        fuel_type="Hybrid",
        transmission="Automatic",
        seating_capacity=7,
        price_per_hour=Decimal("500.00"),
        price_per_day=Decimal("4000.00"),
        security_deposit=Decimal("2000.00"),
        operational_status=VehicleOperationalStatus.AVAILABLE,
        odometer_reading=100,
    )


def test_calculate_booking_price_applies_subscription_discount_and_deposit_waiver() -> None:
    start = datetime.now(UTC) + timedelta(days=1)
    breakdown = calculate_booking_price(
        vehicle=_sample_vehicle(),
        rental_type=RentalType.SELF_DRIVE,
        start_datetime=start,
        end_datetime=start + timedelta(hours=4),
        tax_rate=Decimal("0.10"),
        chauffeur_fee_per_hour=Decimal("0.00"),
        discount_percent=Decimal("25.00"),
        waive_security_deposit=True,
        subscription_plan_code="GOLD_MONTHLY",
    )
    assert breakdown.rental_amount == Decimal("2000.00")
    assert breakdown.discount_amount == Decimal("500.00")
    assert breakdown.tax_amount == Decimal("150.00")
    assert breakdown.security_deposit_amount == Decimal("0.00")
    assert breakdown.total_amount == Decimal("1650.00")
    assert breakdown.snapshot["subscription_plan_code"] == "GOLD_MONTHLY"


@pytest.mark.asyncio
async def test_create_booking_checkout_creates_stripe_session_and_replays_idempotency() -> None:
    user_id = uuid4()
    booking_id = uuid4()
    booking = SimpleNamespace(
        id=booking_id,
        booking_reference="VR-PAY001",
        customer_id=user_id,
        booking_status=BookingStatus.PENDING,
        payment_status=PaymentStatus.UNPAID,
        total_amount=Decimal("2500.00"),
        currency="INR",
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    user = SimpleNamespace(
        id=user_id,
        email="cust@example.com",
        first_name="Aryan",
        last_name="Tiwari",
        stripe_customer_id="cus_existing_1",
    )
    settled_row = Mock()
    settled_row.one.return_value = (Decimal("0.00"), Decimal("0.00"))
    session = make_session(
        scalar_results=[None, booking, user],
        execute_results=[settled_row],
    )
    gateway = FakeGateway()
    manager = PaymentManager(session, gateway=gateway)

    res = await manager.create_booking_checkout(
        booking_id=booking_id,
        customer_id=user_id,
        actor_id=user_id,
        data=BookingCheckoutRequest(),
        idempotency_key="checkout-key-0001",
    )

    assert res.booking_id == booking_id
    assert res.booking_reference == "VR-PAY001"
    assert res.payment_type == PaymentType.ONE_TIME_BOOKING
    assert res.status == PaymentTransactionStatus.PENDING
    assert res.booking_status == BookingStatus.PENDING
    assert res.booking_payment_status == PaymentStatus.UNPAID
    assert res.amount == Decimal("2500.00")
    assert res.stripe_checkout_session_id == "cs_test_pay_1"
    assert res.checkout_url.startswith("https://checkout.stripe.com/")
    assert len(gateway.one_time_checkouts) == 1

    # Replay same idempotency key returns saved Checkout Session without calling Stripe
    existing_tx = SimpleNamespace(
        id=res.transaction_id,
        booking_id=booking_id,
        payment_type=PaymentType.ONE_TIME_BOOKING,
        status=PaymentTransactionStatus.PENDING,
        amount=Decimal("2500.00"),
        currency="INR",
        stripe_checkout_session_id="cs_test_pay_1",
        checkout_url=res.checkout_url,
        extra_data={"booking_reference": "VR-PAY001"},
    )
    replay_session = make_session(scalar_results=[existing_tx])
    replay_mgr = PaymentManager(replay_session, gateway=gateway)
    replay_res = await replay_mgr.create_booking_checkout(
        booking_id=booking_id,
        customer_id=user_id,
        actor_id=user_id,
        data=BookingCheckoutRequest(),
        idempotency_key="checkout-key-0001",
    )
    assert replay_res.stripe_checkout_session_id == "cs_test_pay_1"
    assert len(gateway.one_time_checkouts) == 1

    # Reusing key on another booking raises 409
    mismatch_mgr = PaymentManager(make_session(scalar_results=[existing_tx]), gateway=gateway)
    with pytest.raises(ConflictException, match="another payment"):
        await mismatch_mgr.create_booking_checkout(
            booking_id=uuid4(),
            customer_id=user_id,
            actor_id=user_id,
            data=BookingCheckoutRequest(),
            idempotency_key="checkout-key-0001",
        )


@pytest.mark.asyncio
async def test_webhook_checkout_completed_confirms_booking_and_deduplicates_replay() -> None:
    booking_id = uuid4()
    customer_id = uuid4()
    tx = SimpleNamespace(
        id=uuid4(),
        booking_id=booking_id,
        user_id=customer_id,
        status=PaymentTransactionStatus.PENDING,
        amount=Decimal("2500.00"),
        stripe_payment_intent_id=None,
    )
    booking = SimpleNamespace(
        id=booking_id,
        customer_id=customer_id,
        booking_reference="VR-CONF01",
        booking_status=BookingStatus.PENDING,
        payment_status=PaymentStatus.UNPAID,
        total_amount=Decimal("2500.00"),
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    block = SimpleNamespace(block_type=VehicleBlockType.BOOKING_PENDING)
    settled_row = Mock()
    settled_row.one.return_value = (Decimal("2500.00"), Decimal("0.00"))

    session = make_session(
        scalar_results=[tx, booking, block],
        execute_results=[settled_row],
    )
    gateway = FakeGateway()
    manager = PaymentManager(session, gateway=gateway)
    payload, sig = _make_signed_event(
        event_id="evt_checkout_1",
        event_type="checkout.session.completed",
        data_object={
            "id": "cs_test_pay_1",
            "mode": "payment",
            "payment_status": "paid",
            "payment_intent": "pi_test_1",
        },
    )

    ack = await manager.handle_webhook(payload=payload, signature_header=sig)

    assert ack.status == "processed"
    assert tx.status == PaymentTransactionStatus.SUCCEEDED
    assert tx.stripe_payment_intent_id == "pi_test_1"
    assert booking.booking_status == BookingStatus.CONFIRMED
    assert booking.payment_status == PaymentStatus.PAID
    assert booking.expires_at is None
    assert block.block_type == VehicleBlockType.BOOKING_CONFIRMED
    added = [call.args[0] for call in session.add.call_args_list]
    assert any(
        isinstance(x, BookingStatusHistory) and x.new_status == BookingStatus.CONFIRMED
        for x in added
    )
    assert any(
        isinstance(x, OutboxEvent) and x.event_type == "booking.payment_succeeded" for x in added
    )

    # Replay same event id -> IntegrityError caught -> returns already_processed cleanly
    dup_session = make_session(
        flush_side_effect=IntegrityError("stmt", "params", Exception("duplicate key"))
    )
    dup_ack = await PaymentManager(dup_session, gateway=gateway).handle_webhook(
        payload=payload, signature_header=sig
    )
    assert dup_ack.status == "already_processed"


@pytest.mark.asyncio
async def test_refund_transaction_and_partial_refund_guard() -> None:
    tx_id = uuid4()
    booking_id = uuid4()
    tx = SimpleNamespace(
        id=tx_id,
        booking_id=booking_id,
        user_id=uuid4(),
        status=PaymentTransactionStatus.SUCCEEDED,
        amount=Decimal("1000.00"),
        refunded_amount=Decimal("0.00"),
        currency="INR",
        stripe_payment_intent_id="pi_test_refund",
        stripe_refund_id=None,
    )
    booking = SimpleNamespace(id=booking_id, payment_status=PaymentStatus.PAID)
    settled_row = Mock()
    settled_row.one.return_value = (Decimal("1000.00"), Decimal("400.00"))

    session = make_session(
        scalar_results=[tx, tx, booking],
        execute_results=[settled_row],
    )
    gateway = FakeGateway()
    manager = PaymentManager(session, gateway=gateway)

    # Exceeding amount rejected
    with pytest.raises(InvalidRequestException, match="exceeds remaining"):
        await PaymentManager(make_session(scalar_results=[tx]), gateway=gateway).refund_transaction(
            transaction_id=tx_id,
            actor_id=uuid4(),
            data=RefundRequest(amount=Decimal("1500.00")),
        )

    updated = await manager.refund_transaction(
        transaction_id=tx_id,
        actor_id=uuid4(),
        data=RefundRequest(amount=Decimal("400.00")),
    )
    assert updated.refunded_amount == Decimal("400.00")
    assert updated.status == PaymentTransactionStatus.PARTIALLY_REFUNDED
    assert booking.payment_status == PaymentStatus.PARTIALLY_REFUNDED
    assert len(gateway.refunds) == 1


@pytest.mark.asyncio
async def test_subscription_plan_checkout_activation_and_cancellation() -> None:
    admin_id = uuid4()
    user_id = uuid4()
    gateway = FakeGateway()

    # 1. Create Plan
    plan_session = make_session(scalar_results=[None])
    plan_mgr = SubscriptionManager(plan_session, gateway=gateway)
    plan = await plan_mgr.create_plan(
        actor_id=admin_id,
        data=SubscriptionPlanCreate(
            code="GOLD_MONTHLY",
            name="Gold Membership",
            description="20% off every rental",
            interval=SubscriptionInterval.MONTH,
            price_amount=Decimal("999.00"),
            discount_percent=Decimal("20.00"),
            waive_security_deposit=True,
        ),
    )
    assert plan.stripe_product_id == "prod_test_1"
    assert plan.stripe_price_id == "price_test_1"

    # 2. Checkout Subscription
    plan_obj = SimpleNamespace(
        id=uuid4(),
        stripe_price_id="price_test_1",
        price_amount=Decimal("999.00"),
        currency="INR",
        is_active=True,
    )
    user = SimpleNamespace(
        id=user_id,
        email="sub@example.com",
        first_name="Sub",
        last_name="User",
        stripe_customer_id="cus_sub_1",
    )
    draft_sub = SimpleNamespace(id=uuid4(), stripe_latest_checkout_session_id=None)

    def _capture_sub_id(obj: object) -> None:
        if isinstance(obj, CustomerSubscription) and obj.id is None:
            obj.id = draft_sub.id

    sub_session = make_session(scalar_results=[None, plan_obj, None, user, draft_sub])
    sub_session.add = Mock(side_effect=_capture_sub_id)
    sub_mgr = SubscriptionManager(sub_session, gateway=gateway)
    checkout_res = await sub_mgr.create_checkout(
        user_id=user_id,
        data=SubscriptionCheckoutRequest(plan_id=plan_obj.id),
        idempotency_key="sub-key-0001",
    )
    assert checkout_res.stripe_checkout_session_id == "cs_test_sub_1"
    assert len(gateway.sub_checkouts) == 1

    # 3. Webhook invoice.paid activates period & records invoice TX
    local_sub = SimpleNamespace(
        id=draft_sub.id,
        user_id=user_id,
        stripe_subscription_id="sub_stripe_1",
        stripe_latest_checkout_session_id="cs_test_sub_1",
        status=SubscriptionStatus.INCOMPLETE,
        current_period_start=None,
        current_period_end=None,
    )
    pending_tx = SimpleNamespace(
        status=PaymentTransactionStatus.PENDING,
        stripe_invoice_id=None,
        stripe_payment_intent_id=None,
        amount=Decimal("999.00"),
    )
    inv_session = make_session(scalar_results=[local_sub, None, pending_tx])
    now = int(time.time())
    inv_payload, inv_sig = _make_signed_event(
        event_id="evt_inv_paid_1",
        event_type="invoice.paid",
        data_object={
            "id": "in_test_1",
            "subscription": "sub_stripe_1",
            "amount_paid": 99900,
            "currency": "inr",
            "payment_intent": "pi_sub_1",
            "lines": {"data": [{"period": {"start": now, "end": now + 2592000}}]},
        },
    )
    inv_ack = await PaymentManager(inv_session, gateway=gateway).handle_webhook(
        payload=inv_payload, signature_header=inv_sig
    )
    assert inv_ack.status == "processed"
    assert local_sub.status == SubscriptionStatus.ACTIVE
    assert pending_tx.status == PaymentTransactionStatus.SUCCEEDED
    assert pending_tx.stripe_invoice_id == "in_test_1"

    # 4. Billing portal & cancel at period end
    portal_mgr = SubscriptionManager(make_session(scalar_results=[user]), gateway=gateway)
    portal = await portal_mgr.create_billing_portal(user_id=user_id, data=BillingPortalRequest())
    assert portal.url == "https://billing.stripe.com/p/session/bps_test_1"

    cancel_mgr = SubscriptionManager(
        make_session(scalar_results=[local_sub, local_sub]), gateway=gateway
    )
    cancelled = await cancel_mgr.cancel_my_subscription(user_id=user_id, immediate=False)
    assert cancelled.cancel_at_period_end is True


def test_router_permissions_and_webhook_signature_rejection() -> None:
    customer_id = uuid4()

    async def fake_db() -> object:
        yield make_session()

    app.dependency_overrides[get_db] = fake_db
    app.dependency_overrides[get_current_principal] = lambda: AuthenticatedPrincipal(
        user_id=customer_id,
        permissions=frozenset({"payments:create_own", "payments:read_own"}),
        roles=frozenset({"CUSTOMER"}),
    )
    try:
        client = TestClient(app)

        # Customer denied creating admin subscription plans
        r_forbidden = client.post(
            "/api/v1/subscriptions/plans",
            json={
                "code": "TEST_PLAN",
                "name": "Test Plan",
                "price_amount": "500.00",
            },
        )
        assert r_forbidden.status_code == 403

        # Stripe webhook without valid signature fails cleanly
        r_webhook = client.post(
            "/api/v1/webhooks/stripe",
            content=b"{}",
            headers={"Stripe-Signature": "t=1,v1=bad"},
        )
        assert r_webhook.status_code in {400, 503}
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_cancel_confirmed_booking_refunds_stripe_and_updates_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    booking_id = uuid4()
    customer_id = uuid4()
    tx_id = uuid4()
    booking = SimpleNamespace(
        id=booking_id,
        customer_id=customer_id,
        booking_status=BookingStatus.CONFIRMED,
        payment_status=PaymentStatus.PAID,
    )
    tx = SimpleNamespace(
        id=tx_id,
        booking_id=booking_id,
        amount=Decimal("2500.00"),
        refunded_amount=Decimal("0.00"),
        stripe_payment_intent_id="pi_cancel_1",
        stripe_refund_id=None,
        status=PaymentTransactionStatus.SUCCEEDED,
    )
    rows_result = Mock()
    rows_result.all.return_value = [tx]

    cancelled_booking = SimpleNamespace(
        id=booking_id,
        customer_id=customer_id,
        booking_status=BookingStatus.CANCELLED,
        payment_status=PaymentStatus.PAID,
    )

    session = make_session(scalar_results=[booking, tx, cancelled_booking, cancelled_booking])
    session.scalars = AsyncMock(return_value=rows_result)

    monkeypatch.setattr(
        "app.managers.payment_manager.BookingManager.cancel",
        AsyncMock(return_value=cancelled_booking),
    )

    gateway = FakeGateway()
    manager = PaymentManager(session, gateway=gateway)
    res = await manager.cancel_booking(
        booking_id=booking_id,
        customer_id=customer_id,
        actor_id=customer_id,
        reason="Change of plans",
    )

    assert len(gateway.refunds) == 1
    assert gateway.refunds[0]["payment_intent_id"] == "pi_cancel_1"
    assert tx.status == PaymentTransactionStatus.REFUNDED
    assert tx.refunded_amount == Decimal("2500.00")
    assert res.payment_status == PaymentStatus.REFUNDED


@pytest.mark.asyncio
async def test_get_checkout_status_returns_live_booking_and_transaction_state() -> None:
    user_id = uuid4()
    booking_id = uuid4()
    tx = SimpleNamespace(
        id=uuid4(),
        user_id=user_id,
        payment_type=PaymentType.ONE_TIME_BOOKING,
        status=PaymentTransactionStatus.SUCCEEDED,
        amount=Decimal("2500.00"),
        refunded_amount=Decimal("0.00"),
        currency="INR",
        booking_id=booking_id,
        subscription_id=None,
    )
    booking = SimpleNamespace(
        booking_reference="VR-STATUS01",
        booking_status=BookingStatus.CONFIRMED,
        payment_status=PaymentStatus.PAID,
    )
    session = make_session(scalar_results=[tx, booking])
    status_res = await PaymentManager(session, gateway=FakeGateway()).get_checkout_status(
        session_id="cs_live_1", user_id=user_id
    )
    assert status_res.transaction_status == PaymentTransactionStatus.SUCCEEDED
    assert status_res.booking_status == BookingStatus.CONFIRMED
    assert status_res.booking_payment_status == PaymentStatus.PAID
    assert status_res.booking_reference == "VR-STATUS01"


def test_swagger_merges_payment_methods_and_hides_internal_webhook() -> None:
    spec = app.openapi()
    paths = spec["paths"]
    assert "/api/v1/webhooks/stripe" not in paths
    pm_tags = paths["/api/v1/payment-methods"]["get"]["tags"]
    pay_tags = paths["/api/v1/payments/checkout-status/{session_id}"]["get"]["tags"]
    sub_tags = paths["/api/v1/subscriptions/plans"]["get"]["tags"]
    assert pm_tags == ["payments"]
    assert pay_tags == ["payments"]
    assert sub_tags == ["subscriptions"]
    for expected_path, method in (
        ("/api/v1/bookings/{booking_id}/refund-preview", "get"),
        ("/api/v1/payments/bookings/{booking_id}/retry", "post"),
        ("/api/v1/payments/bookings/{booking_id}/balance-checkout", "post"),
        ("/api/v1/payments/sessions/{session_id}", "delete"),
        ("/api/v1/payments/checkout-status/{session_id}/sync", "post"),
        ("/api/v1/payments/bookings/{booking_id}/offline", "post"),
        ("/api/v1/payments/bookings/{booking_id}/deposit-settlement", "post"),
        ("/api/v1/payments/anomalies", "get"),
        ("/api/v1/payments/{transaction_id}/offline-refund", "post"),
        ("/api/v1/payments/{transaction_id}/sync", "post"),
        ("/api/v1/payments/{transaction_id}/resolve-anomaly", "post"),
        ("/api/v1/subscriptions/my/change-plan", "post"),
        ("/api/v1/subscriptions/my/resume", "post"),
        ("/api/v1/subscriptions/my/retry-payment", "post"),
        ("/api/v1/subscriptions/{subscription_id}/sync", "post"),
        ("/api/v1/subscriptions/{subscription_id}/cancel", "post"),
    ):
        assert expected_path in paths and method in paths[expected_path]


@pytest.mark.asyncio
async def test_retry_and_abandon_checkout_session_prevent_duplicates() -> None:
    user_id = uuid4()
    booking_id = uuid4()
    stale_tx = SimpleNamespace(
        id=uuid4(),
        user_id=user_id,
        booking_id=booking_id,
        status=PaymentTransactionStatus.PENDING,
        stripe_checkout_session_id="cs_old_pending_1",
        failure_reason=None,
    )
    booking = SimpleNamespace(
        id=booking_id,
        booking_reference="VR-RETRY01",
        customer_id=user_id,
        booking_status=BookingStatus.PENDING,
        payment_status=PaymentStatus.UNPAID,
        total_amount=Decimal("2500.00"),
        currency="INR",
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    user = SimpleNamespace(
        id=user_id,
        email="retry@example.com",
        first_name="Retry",
        last_name="User",
        stripe_customer_id="cus_retry_1",
    )
    settled_row = Mock()
    settled_row.one.return_value = (Decimal("0.00"), Decimal("0.00"))
    pending_rows = Mock()
    pending_rows.all.return_value = [stale_tx]

    session = make_session(
        scalar_results=[None, booking, user],
        execute_results=[settled_row],
    )
    session.scalars = AsyncMock(return_value=pending_rows)
    gateway = FakeGateway()
    manager = PaymentManager(session, gateway=gateway)

    retried = await manager.retry_booking_checkout(
        booking_id=booking_id,
        customer_id=user_id,
        actor_id=user_id,
        data=BookingCheckoutRequest(),
    )
    assert stale_tx.status == PaymentTransactionStatus.EXPIRED
    assert gateway.expired_sessions == ["cs_old_pending_1"]
    assert retried.stripe_checkout_session_id == "cs_test_pay_1"

    abandon_tx = SimpleNamespace(
        id=uuid4(),
        user_id=user_id,
        payment_type=PaymentType.ONE_TIME_BOOKING,
        status=PaymentTransactionStatus.PENDING,
        amount=Decimal("2500.00"),
        refunded_amount=Decimal("0.00"),
        currency="INR",
        booking_id=booking_id,
        subscription_id=None,
        failure_reason=None,
    )
    abandon_session = make_session(scalar_results=[abandon_tx, abandon_tx, abandon_tx, booking])
    abandon_res = await PaymentManager(abandon_session, gateway=gateway).abandon_checkout_session(
        session_id="cs_test_pay_1",
        user_id=user_id,
        actor_id=user_id,
    )
    assert abandon_tx.status == PaymentTransactionStatus.EXPIRED
    assert abandon_res.transaction_status == PaymentTransactionStatus.EXPIRED
    assert "cs_test_pay_1" in gateway.expired_sessions


@pytest.mark.asyncio
async def test_sync_checkout_session_confirms_booking_before_webhook() -> None:
    user_id = uuid4()
    booking_id = uuid4()
    tx = SimpleNamespace(
        id=uuid4(),
        user_id=user_id,
        booking_id=booking_id,
        subscription_id=None,
        payment_type=PaymentType.ONE_TIME_BOOKING,
        status=PaymentTransactionStatus.PENDING,
        amount=Decimal("3000.00"),
        refunded_amount=Decimal("0.00"),
        currency="INR",
        stripe_payment_intent_id=None,
    )
    booking = SimpleNamespace(
        id=booking_id,
        customer_id=user_id,
        booking_reference="VR-SYNC01",
        booking_status=BookingStatus.PENDING,
        payment_status=PaymentStatus.UNPAID,
        total_amount=Decimal("3000.00"),
        security_deposit_amount=Decimal("1000.00"),
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    block = SimpleNamespace(block_type=VehicleBlockType.BOOKING_PENDING)
    settled_row = Mock()
    settled_row.one.return_value = (Decimal("3000.00"), Decimal("0.00"))
    session = make_session(
        scalar_results=[tx, tx, booking, block, tx, booking],
        execute_results=[settled_row],
    )
    gateway = FakeGateway()
    res = await PaymentManager(session, gateway=gateway).sync_checkout_session(
        session_id="cs_sync_live_1", user_id=user_id
    )
    assert res.transaction_status == PaymentTransactionStatus.SUCCEEDED
    assert res.booking_status == BookingStatus.CONFIRMED
    assert booking.payment_status == PaymentStatus.PAID


@pytest.mark.asyncio
async def test_late_webhook_race_auto_refunds_or_flags_anomaly_and_resolves() -> None:
    booking_id = uuid4()
    customer_id = uuid4()
    tx_id = uuid4()
    tx = SimpleNamespace(
        id=tx_id,
        booking_id=booking_id,
        user_id=customer_id,
        status=PaymentTransactionStatus.PENDING,
        amount=Decimal("2000.00"),
        refunded_amount=Decimal("0.00"),
        stripe_payment_intent_id=None,
        stripe_refund_id=None,
        is_anomaly=False,
        anomaly_reason=None,
    )
    booking = SimpleNamespace(
        id=booking_id,
        customer_id=customer_id,
        booking_reference="VR-LATE01",
        booking_status=BookingStatus.EXPIRED,
        payment_status=PaymentStatus.UNPAID,
        total_amount=Decimal("2000.00"),
    )
    payload, sig = _make_signed_event(
        event_id="evt_late_race_1",
        event_type="checkout.session.completed",
        data_object={
            "id": "cs_late_1",
            "mode": "payment",
            "payment_status": "paid",
            "payment_intent": "pi_late_1",
        },
    )

    # 1) Auto-refund succeeds cleanly
    gateway = FakeGateway()
    session_ok = make_session(scalar_results=[tx, booking, tx, booking])
    ack = await PaymentManager(session_ok, gateway=gateway).handle_webhook(
        payload=payload, signature_header=sig
    )
    assert ack.status == "late_payment_flagged"
    assert len(gateway.refunds) == 1
    assert tx.status == PaymentTransactionStatus.REFUNDED
    assert tx.is_anomaly is False
    assert booking.payment_status == PaymentStatus.REFUNDED

    # 2) Auto-refund fails -> stays flagged for Admin and resolve_anomaly handles it
    tx_fail = SimpleNamespace(
        id=tx_id,
        booking_id=booking_id,
        user_id=customer_id,
        status=PaymentTransactionStatus.PENDING,
        amount=Decimal("2000.00"),
        refunded_amount=Decimal("0.00"),
        stripe_payment_intent_id=None,
        stripe_refund_id=None,
        is_anomaly=False,
        anomaly_reason=None,
    )
    booking_fail = SimpleNamespace(
        id=booking_id,
        customer_id=customer_id,
        booking_reference="VR-LATE02",
        booking_status=BookingStatus.CANCELLED,
        payment_status=PaymentStatus.UNPAID,
        total_amount=Decimal("2000.00"),
    )
    gateway_fail = FakeGateway()
    gateway_fail.fail_refund = True
    ack_fail = await PaymentManager(
        make_session(scalar_results=[tx_fail, booking_fail]), gateway=gateway_fail
    ).handle_webhook(payload=payload, signature_header=sig)
    assert ack_fail.status == "late_payment_flagged"
    assert tx_fail.is_anomaly is True
    assert booking_fail.payment_status == PaymentStatus.REFUND_PENDING

    # Admin resolves anomaly via dismiss
    resolved = await PaymentManager(
        make_session(scalar_results=[tx_fail, tx_fail]), gateway=gateway_fail
    ).resolve_anomaly(
        transaction_id=tx_id,
        actor_id=uuid4(),
        data=AnomalyResolveRequest(action="DISMISS", reason="Handled via bank reversal"),
    )
    assert resolved.is_anomaly is False
    assert "Handled via bank reversal" in (resolved.anomaly_reason or "")


def test_cancellation_refund_preview_and_late_fee_policy() -> None:
    now = datetime.now(UTC)
    free_res = calculate_cancellation_refund(
        total_paid=Decimal("1500.00"),
        security_deposit_amount=Decimal("500.00"),
        booking_status=BookingStatus.CONFIRMED,
        start_datetime=now + timedelta(hours=36),
        now=now,
        is_admin=False,
        free_cancellation_hours=24,
        late_cancellation_fee_percent=Decimal("20.00"),
    )
    assert free_res.cancellation_fee_amount == Decimal("0.00")
    assert free_res.refundable_amount == Decimal("1500.00")

    # Late customer cancel: 20% applies ONLY to Rs 1000 rental, keeping Rs 500 deposit untouched
    late_res = calculate_cancellation_refund(
        total_paid=Decimal("1500.00"),
        security_deposit_amount=Decimal("500.00"),
        booking_status=BookingStatus.CONFIRMED,
        start_datetime=now + timedelta(hours=6),
        now=now,
        is_admin=False,
        free_cancellation_hours=24,
        late_cancellation_fee_percent=Decimal("20.00"),
    )
    assert late_res.cancellation_fee_amount == Decimal("200.00")
    assert late_res.refundable_amount == Decimal("1300.00")
    assert late_res.policy_applied == "LATE_CANCELLATION_FEE"

    # Admin cancel inside window: 0 penalty
    admin_res = calculate_cancellation_refund(
        total_paid=Decimal("1500.00"),
        security_deposit_amount=Decimal("500.00"),
        booking_status=BookingStatus.CONFIRMED,
        start_datetime=now + timedelta(hours=2),
        now=now,
        is_admin=True,
        free_cancellation_hours=24,
        late_cancellation_fee_percent=Decimal("20.00"),
    )
    assert admin_res.cancellation_fee_amount == Decimal("0.00")
    assert admin_res.refundable_amount == Decimal("1500.00")


@pytest.mark.asyncio
async def test_deposit_settlement_balance_checkout_and_offline_flows() -> None:
    booking_id = uuid4()
    customer_id = uuid4()
    admin_id = uuid4()
    booking = SimpleNamespace(
        id=booking_id,
        customer_id=customer_id,
        booking_reference="VR-DEP01",
        booking_status=BookingStatus.COMPLETED,
        payment_status=PaymentStatus.PARTIALLY_PAID,
        security_deposit_amount=Decimal("1000.00"),
        total_amount=Decimal("3200.00"),  # rental 2000 + deposit 1000 + late fee 200
        currency="INR",
        deposit_refunded_amount=Decimal("0.00"),
        deposit_settled_at=None,
    )
    tx = SimpleNamespace(
        id=uuid4(),
        booking_id=booking_id,
        user_id=customer_id,
        provider="STRIPE",
        status=PaymentTransactionStatus.SUCCEEDED,
        amount=Decimal("3000.00"),
        refunded_amount=Decimal("0.00"),
        stripe_payment_intent_id="pi_dep_1",
        stripe_refund_id=None,
        receipt_reference=None,
    )
    rows_res = Mock()
    rows_res.all.return_value = [tx]
    net_before = Mock()
    net_before.one.return_value = (Decimal("3000.00"), Decimal("0.00"))
    net_after = Mock()
    net_after.one.return_value = (Decimal("3000.00"), Decimal("500.00"))

    # Damage 300 + Late Fee 200 = 500 deducted from 1000 deposit => 500 refunded
    settle_session = make_session(
        scalar_results=[booking, Decimal("300.00"), booking, tx],
        execute_results=[net_before, net_after],
    )
    settle_session.scalars = AsyncMock(return_value=rows_res)
    gateway = FakeGateway()
    res = await PaymentManager(settle_session, gateway=gateway).settle_booking_deposit(
        booking_id=booking_id,
        actor_id=admin_id,
        data=DepositSettlementRequest(),
    )
    assert res.damage_fee_deducted == Decimal("300.00")
    assert res.late_fee_deducted == Decimal("200.00")
    assert res.deposit_refunded_amount == Decimal("500.00")
    assert res.remaining_balance_due == Decimal("0.00")
    assert res.payment_status == PaymentStatus.PARTIALLY_REFUNDED
    assert len(gateway.refunds) == 1

    # Duplicate settlement rejected
    with pytest.raises(ConflictException, match="already been settled"):
        await PaymentManager(
            make_session(scalar_results=[booking]), gateway=gateway
        ).settle_booking_deposit(
            booking_id=booking_id, actor_id=admin_id, data=DepositSettlementRequest()
        )

    # Offline payment + offline refund
    offline_booking = SimpleNamespace(
        id=uuid4(),
        customer_id=customer_id,
        booking_reference="VR-CASH01",
        booking_status=BookingStatus.PENDING,
        payment_status=PaymentStatus.UNPAID,
        total_amount=Decimal("1800.00"),
        security_deposit_amount=Decimal("500.00"),
        currency="INR",
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    offline_net_zero = Mock()
    offline_net_zero.one.return_value = (Decimal("0.00"), Decimal("0.00"))
    offline_net_paid = Mock()
    offline_net_paid.one.return_value = (Decimal("1800.00"), Decimal("0.00"))
    offline_session = make_session(
        scalar_results=[offline_booking, None],
        execute_results=[offline_net_zero, offline_net_paid],
    )
    cash_tx = await PaymentManager(offline_session, gateway=gateway).record_offline_payment(
        booking_id=offline_booking.id,
        actor_id=admin_id,
        data=OfflinePaymentRequest(payment_mode="CASH", receipt_reference="RCPT-1001"),
    )
    assert cash_tx.provider == "OFFLINE"
    assert cash_tx.status == PaymentTransactionStatus.SUCCEEDED
    assert cash_tx.receipt_reference == "RCPT-1001"
    assert offline_booking.booking_status == BookingStatus.CONFIRMED
    assert offline_booking.payment_status == PaymentStatus.PAID

    offline_refund_net = Mock()
    offline_refund_net.one.return_value = (Decimal("1800.00"), Decimal("1800.00"))
    refunded_cash = await PaymentManager(
        make_session(
            scalar_results=[cash_tx, offline_booking], execute_results=[offline_refund_net]
        ),
        gateway=gateway,
    ).record_offline_refund(
        transaction_id=cash_tx.id,
        actor_id=admin_id,
        data=OfflineRefundRequest(receipt_reference="CASH-REF-01"),
    )
    assert refunded_cash.status == PaymentTransactionStatus.REFUNDED
    assert offline_booking.payment_status == PaymentStatus.REFUNDED


@pytest.mark.asyncio
async def test_subscription_change_plan_resume_retry_and_admin_actions() -> None:
    user_id = uuid4()
    old_plan_id = uuid4()
    new_plan_id = uuid4()
    sub = SimpleNamespace(
        id=uuid4(),
        user_id=user_id,
        plan_id=old_plan_id,
        status=SubscriptionStatus.ACTIVE,
        stripe_subscription_id="sub_live_1",
        stripe_latest_checkout_session_id=None,
        cancel_at_period_end=True,
        cancelled_at=None,
        current_period_start=None,
        current_period_end=None,
    )
    new_plan = SimpleNamespace(id=new_plan_id, is_active=True, stripe_price_id="price_plat_1")
    gateway = FakeGateway()

    # Resume cancelled-at-period-end subscription
    resumed = await SubscriptionManager(
        make_session(scalar_results=[sub, sub]), gateway=gateway
    ).resume_my_subscription(user_id=user_id)
    assert resumed.cancel_at_period_end is False
    assert gateway.resumed_subscriptions == ["sub_live_1"]

    # Change plan
    changed = await SubscriptionManager(
        make_session(scalar_results=[sub, new_plan, sub]), gateway=gateway
    ).change_my_plan(user_id=user_id, data=SubscriptionChangePlanRequest(new_plan_id=new_plan_id))
    assert changed.plan_id == new_plan_id
    assert gateway.plan_changes[0]["new_price_id"] == "price_plat_1"

    # Retry payment on PAST_DUE subscription
    sub.status = SubscriptionStatus.PAST_DUE
    retry = await SubscriptionManager(
        make_session(scalar_results=[sub]), gateway=gateway
    ).retry_my_subscription_payment(user_id=user_id)
    assert retry.hosted_invoice_url == "https://invoice.stripe.com/i/retry_1"
    assert retry.amount_due == Decimal("999.00")

    # Admin sync + cancel
    synced = await SubscriptionManager(
        make_session(scalar_results=[sub, sub]), gateway=gateway
    ).sync_subscription(subscription_id=sub.id, actor_id=uuid4())
    assert synced.status == SubscriptionStatus.PAST_DUE

    cancelled = await SubscriptionManager(
        make_session(scalar_results=[sub, sub]), gateway=gateway
    ).admin_cancel_subscription(
        subscription_id=sub.id,
        actor_id=uuid4(),
        data=AdminSubscriptionCancelRequest(immediate=True, reason="Policy violation"),
    )
    assert cancelled.status == SubscriptionStatus.CANCELLED
    assert cancelled.cancelled_at is not None


def test_edge_case_routes_rbac_and_static_path_order() -> None:
    app.dependency_overrides[get_current_principal] = lambda: AuthenticatedPrincipal(
        user_id=uuid4(),
        roles=frozenset({"CUSTOMER"}),
        permissions=frozenset({"payments:create_own", "payments:read_own", "bookings:read_own"}),
    )
    app.dependency_overrides[get_db] = lambda: make_session()
    try:
        client = TestClient(app)
        assert client.get("/api/v1/payments/anomalies").status_code == 403
        assert client.post(f"/api/v1/payments/bookings/{uuid4()}/offline").status_code == 403
        assert client.post(f"/api/v1/subscriptions/{uuid4()}/sync").status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_stripe_2026_nested_invoice_and_subscription_period_parsing() -> None:
    assert (
        _extract_invoice_subscription_id(
            {"parent": {"subscription_details": {"subscription": "sub_nested_1"}}}
        )
        == "sub_nested_1"
    )
    start, end = _extract_period_bounds(
        {
            "items": {
                "data": [{"current_period_start": 1760000000, "current_period_end": 1762592000}]
            }
        }
    )
    assert start is not None and end is not None
    assert end > start


def test_subscription_plan_update_schema_rejects_null_price_and_policy_only() -> None:
    with pytest.raises(ValidationError, match="At least one field"):
        SubscriptionPlanUpdate(existing_subscribers_policy="GRANDFATHER")
    with pytest.raises(ValidationError, match="price_amount cannot be null"):
        SubscriptionPlanUpdate(price_amount=None)


@pytest.mark.asyncio
async def test_plan_price_update_grandfathering_and_notice() -> None:
    plan_id = uuid4()
    plan = SubscriptionPlan(
        id=plan_id,
        code="PRO_MONTHLY",
        name="Pro Monthly",
        description="Monthly fleet pass",
        interval=SubscriptionInterval.MONTH,
        interval_count=1,
        price_amount=Decimal("999.00"),
        currency="INR",
        discount_percent=Decimal("10.00"),
        waive_security_deposit=False,
        stripe_product_id="prod_pro_1",
        stripe_price_id="price_old_1",
        is_active=True,
    )
    active_sub = CustomerSubscription(
        id=uuid4(),
        user_id=uuid4(),
        plan_id=plan_id,
        status=SubscriptionStatus.ACTIVE,
        stripe_customer_id="cus_1",
        stripe_subscription_id="sub_stripe_1",
        locked_price_amount=None,
        locked_stripe_price_id=None,
        is_grandfathered=False,
    )

    session = make_session(scalar_results=[plan, plan])
    scalars_mock = Mock()
    scalars_mock.all.return_value = [active_sub]
    session.scalars = AsyncMock(return_value=scalars_mock)
    gateway = FakeGateway()

    updated = await SubscriptionManager(session, gateway=gateway).update_plan(
        plan_id=plan_id,
        actor_id=uuid4(),
        data=SubscriptionPlanUpdate(
            price_amount=Decimal("1299.00"),
            existing_subscribers_policy="GRANDFATHER",
            notify_existing_subscribers=True,
        ),
    )

    assert updated.price_amount == Decimal("1299.00")
    assert updated.stripe_price_id == "price_updated_1"
    assert len(gateway.created_prices) == 1
    assert gateway.created_prices[0]["deactivate_price_id"] == "price_old_1"
    assert gateway.plan_changes == []
    assert active_sub.is_grandfathered is True
    assert active_sub.locked_price_amount == Decimal("999.00")
    assert active_sub.locked_stripe_price_id == "price_old_1"
    assert active_sub.pending_price_amount is None
    assert active_sub.price_change_notified_at is not None

    outbox_events = [
        call.args[0] for call in session.add.call_args_list if isinstance(call.args[0], OutboxEvent)
    ]
    assert len(outbox_events) == 1
    assert outbox_events[0].payload["notification_type"] == "SUBSCRIPTION_RATE_GRANDFATHERED"


@pytest.mark.asyncio
async def test_plan_price_update_migrate_next_cycle_and_webhook_promotion() -> None:
    plan_id = uuid4()
    renewal_end = datetime.now(UTC) + timedelta(days=20)
    plan = SubscriptionPlan(
        id=plan_id,
        code="GOLD_MONTHLY",
        name="Gold Monthly",
        description="Gold membership",
        interval=SubscriptionInterval.MONTH,
        interval_count=1,
        price_amount=Decimal("1499.00"),
        currency="INR",
        discount_percent=Decimal("15.00"),
        waive_security_deposit=True,
        stripe_product_id="prod_gold_1",
        stripe_price_id="price_gold_old",
        is_active=True,
    )
    active_sub = CustomerSubscription(
        id=uuid4(),
        user_id=uuid4(),
        plan_id=plan_id,
        status=SubscriptionStatus.ACTIVE,
        stripe_customer_id="cus_2",
        stripe_subscription_id="sub_stripe_2",
        locked_price_amount=Decimal("1499.00"),
        locked_stripe_price_id="price_gold_old",
        current_period_end=renewal_end,
        is_grandfathered=False,
    )

    session = make_session(scalar_results=[plan, plan])
    first_scalars = Mock()
    first_scalars.all.return_value = [active_sub]
    second_scalars = Mock()
    second_scalars.all.return_value = [active_sub]
    session.scalars = AsyncMock(side_effect=[first_scalars, second_scalars])
    gateway = FakeGateway()

    await SubscriptionManager(session, gateway=gateway).update_plan(
        plan_id=plan_id,
        actor_id=uuid4(),
        data=SubscriptionPlanUpdate(
            price_amount=Decimal("1799.00"),
            existing_subscribers_policy="MIGRATE_NEXT_CYCLE",
        ),
    )

    assert len(gateway.plan_changes) == 1
    assert gateway.plan_changes[0]["subscription_id"] == "sub_stripe_2"
    assert gateway.plan_changes[0]["new_price_id"] == "price_updated_1"
    assert gateway.plan_changes[0]["proration_behavior"] == "none"
    assert active_sub.is_grandfathered is False
    assert active_sub.locked_price_amount == Decimal("1499.00")
    assert active_sub.pending_price_amount == Decimal("1799.00")
    assert active_sub.pending_stripe_price_id == "price_updated_1"
    assert active_sub.price_change_effective_at == renewal_end

    outbox_events = [
        call.args[0] for call in session.add.call_args_list if isinstance(call.args[0], OutboxEvent)
    ]
    assert len(outbox_events) == 1
    assert outbox_events[0].payload["notification_type"] == "SUBSCRIPTION_PRICE_CHANGE_NOTICE"

    webhook_session = make_session(scalar_results=[active_sub, None])
    await PaymentManager(webhook_session, gateway=gateway)._on_invoice_paid(
        {
            "id": "in_renew_1799",
            "subscription": "sub_stripe_2",
            "amount_paid": 179900,
            "currency": "inr",
            "payment_intent": "pi_renew_1",
        }
    )
    assert active_sub.locked_price_amount == Decimal("1799.00")
    assert active_sub.locked_stripe_price_id == "price_updated_1"
    assert active_sub.pending_price_amount is None
    assert active_sub.pending_stripe_price_id is None
    assert active_sub.price_change_effective_at is None
