from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.utils.pricing import calculate_cancellation_refund, money
from app.config import get_settings
from app.core.audit import set_audit_actor
from app.core.exceptions import (
    ConflictException,
    ExternalServiceException,
    InvalidRequestException,
    ResourceNotFoundException,
)
from app.integrations.payments import (
    PaymentGateway,
    StripePaymentGateway,
    minor_units_to_amount,
)
from app.managers.booking_manager import BookingManager
from app.models.booking_model import (
    Booking,
    BookingStatus,
    BookingStatusHistory,
    PaymentStatus,
    VehicleBlockType,
    VehicleTimeBlock,
)
from app.models.identity_model import User
from app.models.notification_model import OutboxEvent
from app.models.payment_model import (
    CustomerSubscription,
    PaymentTransaction,
    PaymentTransactionStatus,
    PaymentType,
    StripeWebhookEvent,
    SubscriptionStatus,
)
from app.repositories.payment_repository import PaymentRepository
from app.schemas.payment_schema import (
    AnomalyResolveRequest,
    BookingCheckoutRequest,
    CheckoutSessionResponse,
    CheckoutStatusResponse,
    DepositSettlementRequest,
    DepositSettlementResponse,
    OfflinePaymentRequest,
    OfflineRefundRequest,
    RefundPreviewResponse,
    RefundRequest,
    StripeWebhookAck,
)

STRIPE_SUBSCRIPTION_STATUS_MAP: dict[str, SubscriptionStatus] = {
    "incomplete": SubscriptionStatus.INCOMPLETE,
    "trialing": SubscriptionStatus.TRIALING,
    "active": SubscriptionStatus.ACTIVE,
    "past_due": SubscriptionStatus.PAST_DUE,
    "canceled": SubscriptionStatus.CANCELLED,
    "cancelled": SubscriptionStatus.CANCELLED,
    "unpaid": SubscriptionStatus.PAST_DUE,
    "incomplete_expired": SubscriptionStatus.EXPIRED,
}


def _ts_to_datetime(value: Any) -> datetime | None:
    if isinstance(value, int | float) and value > 0:
        return datetime.fromtimestamp(int(value), tz=UTC)
    return None


def _extract_period_bounds(obj: dict[str, Any]) -> tuple[datetime | None, datetime | None]:
    start = _ts_to_datetime(obj.get("current_period_start"))
    end = _ts_to_datetime(obj.get("current_period_end"))
    if start is not None and end is not None:
        return start, end
    items = (obj.get("items") or {}).get("data")
    if isinstance(items, list) and items and isinstance(items[0], dict):
        item_start = _ts_to_datetime(items[0].get("current_period_start"))
        item_end = _ts_to_datetime(items[0].get("current_period_end"))
        if item_start is not None and item_end is not None:
            return item_start, item_end
    lines = (obj.get("lines") or {}).get("data")
    if isinstance(lines, list) and lines and isinstance(lines[0], dict):
        period = lines[0].get("period")
        if isinstance(period, dict):
            return _ts_to_datetime(period.get("start")), _ts_to_datetime(period.get("end"))
    return start, end


def _extract_invoice_subscription_id(invoice_obj: dict[str, Any]) -> str:
    direct = invoice_obj.get("subscription")
    if direct:
        return str(direct)
    parent = invoice_obj.get("parent")
    if isinstance(parent, dict):
        sub_details = parent.get("subscription_details")
        if isinstance(sub_details, dict) and sub_details.get("subscription"):
            return str(sub_details["subscription"])
    return ""


def _extract_invoice_sub_metadata(invoice_obj: dict[str, Any]) -> dict[str, Any]:
    parent = invoice_obj.get("parent")
    if isinstance(parent, dict):
        sub_details = parent.get("subscription_details")
        if isinstance(sub_details, dict) and isinstance(sub_details.get("metadata"), dict):
            return dict(sub_details["metadata"])
    sub_details = invoice_obj.get("subscription_details")
    if isinstance(sub_details, dict) and isinstance(sub_details.get("metadata"), dict):
        return dict(sub_details["metadata"])
    return {}


async def ensure_stripe_customer(
    session: AsyncSession, gateway: PaymentGateway, *, user_id: UUID
) -> str:
    async with session.begin():
        user = await session.scalar(
            select(User).where(User.id == user_id, User.deleted_at.is_(None))
        )
        if user is None:
            raise ResourceNotFoundException("User account was not found")
        if user.stripe_customer_id:
            return user.stripe_customer_id
        email = user.email
        full_name = f"{user.first_name} {user.last_name}".strip()

    stripe_customer_id = await gateway.create_customer(
        email=email,
        name=full_name or email,
        metadata={"user_id": str(user_id)},
    )
    async with session.begin():
        user = await session.scalar(
            select(User).where(User.id == user_id, User.deleted_at.is_(None)).with_for_update()
        )
        if user is None:
            raise ResourceNotFoundException("User account was not found")
        if user.stripe_customer_id:
            return user.stripe_customer_id
        user.stripe_customer_id = stripe_customer_id
    return stripe_customer_id


class _DuplicateWebhookEvent(Exception):
    """Sentinel raised inside a transaction when a Stripe event ID was already recorded."""


class PaymentManager:
    def __init__(self, session: AsyncSession, gateway: PaymentGateway | None = None) -> None:
        self.session = session
        self.gateway = gateway or StripePaymentGateway()
        self.repository = PaymentRepository(session)
        self.settings = get_settings()

    def _build_checkout_response(
        self,
        *,
        tx: PaymentTransaction,
        booking_id: UUID,
        booking_reference: str | None,
        booking_status: BookingStatus | None = None,
        booking_payment_status: PaymentStatus | None = None,
        expires_at: datetime | None = None,
        stripe_checkout_session_id: str,
        checkout_url: str,
    ) -> CheckoutSessionResponse:
        return CheckoutSessionResponse(
            transaction_id=tx.id,
            booking_id=booking_id,
            booking_reference=booking_reference,
            payment_type=tx.payment_type,
            status=tx.status,
            booking_status=booking_status,
            booking_payment_status=booking_payment_status,
            expires_at=expires_at,
            amount=tx.amount,
            currency=tx.currency,
            stripe_checkout_session_id=stripe_checkout_session_id,
            checkout_url=checkout_url,
            publishable_key=self.settings.stripe_publishable_key,
        )

    async def _expire_pending_sessions(self, session_ids: list[str]) -> None:
        for stale_session_id in session_ids:
            try:
                await self.gateway.expire_checkout_session(session_id=stale_session_id)
            except ExternalServiceException:
                # Session may already be expired or finalized on Stripe.
                continue

    async def _compute_booking_balance_due(self, booking: Booking) -> Decimal:
        net_settled = await self.repository.get_net_settled_for_booking(booking.id)
        if booking.booking_status == BookingStatus.COMPLETED:
            damage_fee = await self.repository.get_post_return_damage_fee(booking.id)
            if getattr(booking, "deposit_settled_at", None) is not None:
                gross_obligation = (
                    booking.total_amount - booking.security_deposit_amount
                ) + damage_fee
            else:
                gross_obligation = booking.total_amount + damage_fee
        else:
            gross_obligation = booking.total_amount
        return max(Decimal("0.00"), money(gross_obligation - net_settled))

    async def create_booking_checkout(
        self,
        *,
        booking_id: UUID,
        customer_id: UUID | None,
        actor_id: UUID,
        data: BookingCheckoutRequest,
        idempotency_key: str,
        allow_completed_balance: bool = False,
    ) -> CheckoutSessionResponse:
        cleaned_key = idempotency_key.strip()
        if len(cleaned_key) < 8:
            raise ConflictException("Idempotency-Key must contain at least 8 non-space characters")

        stale_stripe_sessions: list[str] = []
        async with self.session.begin():
            existing = await self.repository.get_transaction_by_idempotency(
                user_id=actor_id, idempotency_key=cleaned_key
            )
            if existing is not None:
                if existing.booking_id != booking_id:
                    raise ConflictException(
                        "This Idempotency-Key was already used for another payment"
                    )
                if not existing.stripe_checkout_session_id or not existing.checkout_url:
                    raise ConflictException("Existing payment session is incomplete")
                return self._build_checkout_response(
                    tx=existing,
                    booking_id=booking_id,
                    booking_reference=(
                        str(existing.extra_data["booking_reference"])
                        if isinstance(existing.extra_data, dict)
                        and existing.extra_data.get("booking_reference")
                        else None
                    ),
                    stripe_checkout_session_id=existing.stripe_checkout_session_id,
                    checkout_url=existing.checkout_url,
                )

            booking = await self.session.scalar(
                select(Booking).where(Booking.id == booking_id).with_for_update()
            )
            if booking is None or (customer_id is not None and booking.customer_id != customer_id):
                raise ResourceNotFoundException("Booking was not found")
            if booking.customer_id != actor_id:
                existing_for_owner = await self.repository.get_transaction_by_idempotency(
                    user_id=booking.customer_id, idempotency_key=cleaned_key
                )
                if existing_for_owner is not None:
                    if existing_for_owner.booking_id != booking_id:
                        raise ConflictException(
                            "This Idempotency-Key was already used for another payment"
                        )
                    if (
                        not existing_for_owner.stripe_checkout_session_id
                        or not existing_for_owner.checkout_url
                    ):
                        raise ConflictException("Existing payment session is incomplete")
                    return self._build_checkout_response(
                        tx=existing_for_owner,
                        booking_id=booking_id,
                        booking_reference=booking.booking_reference,
                        stripe_checkout_session_id=existing_for_owner.stripe_checkout_session_id,
                        checkout_url=existing_for_owner.checkout_url,
                    )
            if booking.booking_status in {BookingStatus.CANCELLED, BookingStatus.EXPIRED}:
                raise ConflictException("This booking can no longer accept payments")
            if booking.booking_status == BookingStatus.COMPLETED and not allow_completed_balance:
                raise ConflictException("This booking can no longer accept payments")
            if (
                booking.booking_status == BookingStatus.PENDING
                and booking.expires_at is not None
                and booking.expires_at <= datetime.now(UTC)
            ):
                raise ConflictException("Pending reservation has expired")

            amount_due = await self._compute_booking_balance_due(booking)
            if amount_due <= Decimal("0.00"):
                raise ConflictException("This booking is already paid in full")

            open_pending = await self.repository.list_open_pending_for_booking(
                booking.id, lock=True
            )
            for pending_tx in open_pending:
                if pending_tx.stripe_checkout_session_id:
                    stale_stripe_sessions.append(pending_tx.stripe_checkout_session_id)

            payment_type = (
                PaymentType.ONE_TIME_BOOKING
                if booking.booking_status == BookingStatus.PENDING
                else PaymentType.BOOKING_EXTENSION
            )
            charge_scope = (
                "POST_RETURN_BALANCE"
                if booking.booking_status == BookingStatus.COMPLETED
                else payment_type.value
            )
            booking_owner_id = booking.customer_id
            booking_ref = booking.booking_reference
            booking_status = booking.booking_status
            booking_payment_status = booking.payment_status
            expires_at = booking.expires_at
            currency = booking.currency

        stripe_customer_id = await ensure_stripe_customer(
            self.session, self.gateway, user_id=booking_owner_id
        )
        session_result = await self.gateway.create_one_time_checkout_session(
            customer_id=stripe_customer_id,
            amount=amount_due,
            currency=currency,
            item_name=f"Fleet Rental {booking_ref}",
            item_description=(
                "Booking payment"
                if payment_type == PaymentType.ONE_TIME_BOOKING
                else (
                    "Post-return balance charges"
                    if charge_scope == "POST_RETURN_BALANCE"
                    else "Booking extension balance"
                )
            ),
            success_url=data.success_url or self.settings.stripe_success_url,
            cancel_url=data.cancel_url or self.settings.stripe_cancel_url,
            client_reference_id=str(booking_id),
            metadata={
                "booking_id": str(booking_id),
                "booking_reference": booking_ref,
                "user_id": str(booking_owner_id),
                "payment_type": payment_type.value,
                "charge_scope": charge_scope,
            },
            idempotency_key=f"checkout-{actor_id}-{cleaned_key}",
        )

        set_audit_actor(self.session, actor_id)
        tx = PaymentTransaction(
            id=uuid4(),
            user_id=booking_owner_id,
            booking_id=booking_id,
            payment_type=payment_type,
            provider="STRIPE",
            status=PaymentTransactionStatus.PENDING,
            amount=amount_due,
            refunded_amount=Decimal("0.00"),
            currency=currency,
            stripe_checkout_session_id=session_result.session_id,
            stripe_payment_intent_id=session_result.payment_intent_id,
            checkout_url=session_result.url,
            idempotency_key=cleaned_key,
            extra_data={"booking_reference": booking_ref, "charge_scope": charge_scope},
        )
        try:
            async with self.session.begin():
                for pending_tx in await self.repository.list_open_pending_for_booking(
                    booking_id, lock=True
                ):
                    pending_tx.status = PaymentTransactionStatus.EXPIRED
                    pending_tx.failure_reason = "Superseded by a newer checkout attempt"
                self.session.add(tx)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException("Payment checkout session already exists") from error

        if stale_stripe_sessions:
            await self._expire_pending_sessions(stale_stripe_sessions)

        return self._build_checkout_response(
            tx=tx,
            booking_id=booking_id,
            booking_reference=booking_ref,
            booking_status=booking_status,
            booking_payment_status=booking_payment_status,
            expires_at=expires_at,
            stripe_checkout_session_id=session_result.session_id,
            checkout_url=session_result.url,
        )

    async def retry_booking_checkout(
        self,
        *,
        booking_id: UUID,
        customer_id: UUID | None,
        actor_id: UUID,
        data: BookingCheckoutRequest,
        idempotency_key: str | None = None,
    ) -> CheckoutSessionResponse:
        key = (
            idempotency_key.strip()
            if idempotency_key and len(idempotency_key.strip()) >= 8
            else f"retry-{booking_id}-{uuid4().hex[:12]}"
        )
        return await self.create_booking_checkout(
            booking_id=booking_id,
            customer_id=customer_id,
            actor_id=actor_id,
            data=data,
            idempotency_key=key,
        )

    async def create_balance_checkout(
        self,
        *,
        booking_id: UUID,
        customer_id: UUID | None,
        actor_id: UUID,
        data: BookingCheckoutRequest,
        idempotency_key: str,
    ) -> CheckoutSessionResponse:
        async with self.session.begin():
            booking = await self.session.scalar(select(Booking).where(Booking.id == booking_id))
            if booking is None or (customer_id is not None and booking.customer_id != customer_id):
                raise ResourceNotFoundException("Booking was not found")
            if booking.booking_status != BookingStatus.COMPLETED:
                raise ConflictException(
                    "Balance checkout is only applicable after vehicle return is completed"
                )
        return await self.create_booking_checkout(
            booking_id=booking_id,
            customer_id=customer_id,
            actor_id=actor_id,
            data=data,
            idempotency_key=idempotency_key,
            allow_completed_balance=True,
        )

    async def abandon_checkout_session(
        self, *, session_id: str, user_id: UUID | None, actor_id: UUID
    ) -> CheckoutStatusResponse:
        async with self.session.begin():
            tx = await self.repository.get_transaction_by_checkout_session(session_id, lock=True)
            if tx is None or (user_id is not None and tx.user_id != user_id):
                raise ResourceNotFoundException("Checkout session was not found")
            if tx.status == PaymentTransactionStatus.SUCCEEDED:
                raise ConflictException("Completed checkout session cannot be abandoned")
            should_expire = tx.status == PaymentTransactionStatus.PENDING

        if should_expire:
            await self._expire_pending_sessions([session_id])
            set_audit_actor(self.session, actor_id)
            async with self.session.begin():
                tx = await self.repository.get_transaction_by_checkout_session(
                    session_id, lock=True
                )
                if tx is not None and tx.status == PaymentTransactionStatus.PENDING:
                    tx.status = PaymentTransactionStatus.EXPIRED
                    tx.failure_reason = "Checkout cancelled by user"

        return await self.get_checkout_status(session_id=session_id, user_id=user_id)

    async def sync_checkout_session(
        self, *, session_id: str, user_id: UUID | None
    ) -> CheckoutStatusResponse:
        async with self.session.begin():
            tx = await self.repository.get_transaction_by_checkout_session(session_id)
            if tx is None or (user_id is not None and tx.user_id != user_id):
                raise ResourceNotFoundException("Checkout session was not found")
            current_status = tx.status
            payment_type = tx.payment_type

        if current_status == PaymentTransactionStatus.SUCCEEDED:
            return await self.get_checkout_status(session_id=session_id, user_id=user_id)

        stripe_session = await self.gateway.retrieve_checkout_session(session_id=session_id)
        stripe_status = str(stripe_session.get("status") or "").casefold()
        stripe_payment_status = str(stripe_session.get("payment_status") or "").casefold()

        late_race: tuple[UUID, str | None, Decimal] | None = None
        if stripe_payment_status == "paid" or stripe_status == "complete":
            async with self.session.begin():
                if payment_type == PaymentType.SUBSCRIPTION_INVOICE:
                    await self._activate_subscription_checkout(stripe_session, session_id)
                else:
                    late_race = await self._on_checkout_completed(stripe_session)
            if late_race is not None:
                await self._handle_late_webhook_race(*late_race)
        elif stripe_status == "expired":
            async with self.session.begin():
                await self._on_checkout_expired(stripe_session)

        return await self.get_checkout_status(session_id=session_id, user_id=user_id)

    async def get_checkout_status(
        self, *, session_id: str, user_id: UUID | None
    ) -> CheckoutStatusResponse:
        async with self.session.begin():
            tx = await self.repository.get_transaction_by_checkout_session(session_id)
            if tx is None or (user_id is not None and tx.user_id != user_id):
                raise ResourceNotFoundException("Checkout session was not found")
            booking_ref: str | None = None
            booking_status: BookingStatus | None = None
            booking_payment_status: PaymentStatus | None = None
            if tx.booking_id is not None:
                booking = await self.session.scalar(
                    select(Booking).where(Booking.id == tx.booking_id)
                )
                if booking is not None:
                    booking_ref = booking.booking_reference
                    booking_status = booking.booking_status
                    booking_payment_status = booking.payment_status
            sub_status: SubscriptionStatus | None = None
            if tx.subscription_id is not None:
                sub = await self.session.scalar(
                    select(CustomerSubscription).where(
                        CustomerSubscription.id == tx.subscription_id
                    )
                )
                if sub is not None:
                    sub_status = sub.status
            return CheckoutStatusResponse(
                transaction_id=tx.id,
                payment_type=tx.payment_type,
                transaction_status=tx.status,
                amount=tx.amount,
                refunded_amount=tx.refunded_amount,
                currency=tx.currency,
                stripe_checkout_session_id=session_id,
                booking_id=tx.booking_id,
                booking_reference=booking_ref,
                booking_status=booking_status,
                booking_payment_status=booking_payment_status,
                subscription_id=tx.subscription_id,
                subscription_status=sub_status,
            )

    async def list_transactions(
        self,
        *,
        user_id: UUID | None,
        search: str | None = None,
        status: PaymentTransactionStatus | None = None,
        payment_type: PaymentType | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[PaymentTransaction], int]:
        return await self.repository.list_transactions(
            user_id=user_id,
            search=search,
            status=status,
            payment_type=payment_type,
            offset=(page - 1) * page_size,
            limit=page_size,
        )

    async def get_transaction(
        self, transaction_id: UUID, *, user_id: UUID | None
    ) -> PaymentTransaction:
        tx = await self.repository.get_transaction_by_id(transaction_id, user_id=user_id)
        if tx is None:
            raise ResourceNotFoundException("Payment transaction was not found")
        return tx

    async def refund_transaction(
        self,
        *,
        transaction_id: UUID,
        actor_id: UUID,
        data: RefundRequest,
        idempotency_key: str | None = None,
    ) -> PaymentTransaction:
        async with self.session.begin():
            tx = await self.repository.get_transaction_by_id(transaction_id, lock=True)
            if tx is None:
                raise ResourceNotFoundException("Payment transaction was not found")
            if tx.status not in {
                PaymentTransactionStatus.SUCCEEDED,
                PaymentTransactionStatus.PARTIALLY_REFUNDED,
            }:
                raise ConflictException("Only succeeded payment transactions can be refunded")
            if not tx.stripe_payment_intent_id:
                raise ConflictException(
                    "Transaction does not have a Stripe PaymentIntent reference"
                )
            remaining = (tx.amount - tx.refunded_amount).quantize(Decimal("0.01"))
            if remaining <= Decimal("0.00"):
                raise ConflictException("This transaction is already fully refunded")
            refund_amount = data.amount if data.amount is not None else remaining
            if refund_amount > remaining:
                raise InvalidRequestException(
                    f"Refund amount exceeds remaining refundable balance ({remaining})"
                )
            pi_id = tx.stripe_payment_intent_id
            booking_id = tx.booking_id
            tx_user_id = tx.user_id

        refund_res = await self.gateway.create_refund(
            payment_intent_id=pi_id,
            amount=refund_amount,
            metadata={"transaction_id": str(transaction_id)},
            idempotency_key=f"refund-{transaction_id}-{idempotency_key or refund_amount}",
        )

        set_audit_actor(self.session, actor_id)
        async with self.session.begin():
            tx = await self.repository.get_transaction_by_id(transaction_id, lock=True)
            if tx is None:
                raise ResourceNotFoundException("Payment transaction was not found")
            tx.refunded_amount = min(tx.amount, tx.refunded_amount + refund_amount)
            tx.stripe_refund_id = refund_res.refund_id
            tx.status = (
                PaymentTransactionStatus.REFUNDED
                if tx.refunded_amount >= tx.amount
                else PaymentTransactionStatus.PARTIALLY_REFUNDED
            )
            if booking_id is not None:
                booking = await self.session.scalar(
                    select(Booking).where(Booking.id == booking_id).with_for_update()
                )
                if booking is not None:
                    await self.session.flush()
                    net_settled = await self.repository.get_net_settled_for_booking(booking.id)
                    booking.payment_status = (
                        PaymentStatus.REFUNDED
                        if net_settled <= Decimal("0.00")
                        else PaymentStatus.PARTIALLY_REFUNDED
                    )
            self.session.add(
                OutboxEvent(
                    aggregate_type="payment",
                    aggregate_id=tx.id,
                    event_type="payment.refunded",
                    payload={
                        "user_ids": [str(tx_user_id)],
                        "notification_type": "PAYMENT_REFUNDED",
                        "title": "Refund processed",
                        "message": f"A refund of {refund_amount} {tx.currency} was initiated.",
                        "reference_id": str(tx.id),
                        "admin_channels": ["admin:payments"],
                    },
                )
            )
            await self.session.flush()
            await self.session.refresh(tx)
            return tx

    async def get_refund_preview(
        self,
        *,
        booking_id: UUID,
        customer_id: UUID | None,
        is_admin: bool,
    ) -> RefundPreviewResponse:
        async with self.session.begin():
            conditions = [Booking.id == booking_id]
            if customer_id is not None:
                conditions.append(Booking.customer_id == customer_id)
            booking = await self.session.scalar(select(Booking).where(*conditions))
            if booking is None:
                raise ResourceNotFoundException("Booking was not found")
            if booking.booking_status not in {
                BookingStatus.PENDING,
                BookingStatus.CONFIRMED,
                BookingStatus.READY_FOR_PICKUP,
            }:
                raise ConflictException(
                    "Only pending, confirmed, or ready-for-pickup bookings "
                    "before pickup can be previewed for refund"
                )
            net_settled = await self.repository.get_net_settled_for_booking(booking.id)
            breakdown = calculate_cancellation_refund(
                total_paid=net_settled,
                security_deposit_amount=booking.security_deposit_amount,
                booking_status=booking.booking_status,
                start_datetime=booking.start_datetime,
                now=datetime.now(UTC),
                is_admin=is_admin,
                free_cancellation_hours=self.settings.free_cancellation_hours,
                late_cancellation_fee_percent=self.settings.late_cancellation_fee_percent,
            )
            return RefundPreviewResponse(
                booking_id=booking.id,
                booking_reference=booking.booking_reference,
                booking_status=booking.booking_status,
                payment_status=booking.payment_status,
                total_paid=breakdown.total_paid,
                security_deposit_amount=booking.security_deposit_amount,
                cancellation_fee_amount=breakdown.cancellation_fee_amount,
                refundable_amount=breakdown.refundable_amount,
                policy_applied=breakdown.policy_applied,
                hours_until_pickup=breakdown.hours_until_pickup,
                free_cancellation_hours=self.settings.free_cancellation_hours,
                late_cancellation_fee_percent=self.settings.late_cancellation_fee_percent,
            )

    async def cancel_booking(
        self,
        *,
        booking_id: UUID,
        customer_id: UUID | None,
        actor_id: UUID,
        reason: str | None,
    ) -> Booking:
        is_admin = customer_id is None
        async with self.session.begin():
            conditions = [Booking.id == booking_id]
            if customer_id is not None:
                conditions.append(Booking.customer_id == customer_id)
            booking = await self.session.scalar(
                select(Booking).where(*conditions).with_for_update()
            )
            if booking is None:
                raise ResourceNotFoundException("Booking was not found")
            status = booking.booking_status
            if status == BookingStatus.PENDING:
                is_pending = True
                refund_targets: list[tuple[UUID, str, Decimal]] = []
                has_offline_refundable = False
                refundable_target = Decimal("0.00")
            elif status in {BookingStatus.CONFIRMED, BookingStatus.READY_FOR_PICKUP}:
                is_pending = False
                txs = await self.repository.list_refundable_for_booking(booking.id)
                total_settled = sum(
                    ((tx.amount - tx.refunded_amount) for tx in txs),
                    Decimal("0.00"),
                )
                now = datetime.now(UTC)
                start_dt = getattr(booking, "start_datetime", None) or (now + timedelta(days=7))
                breakdown = calculate_cancellation_refund(
                    total_paid=total_settled,
                    security_deposit_amount=getattr(
                        booking, "security_deposit_amount", Decimal("0.00")
                    ),
                    booking_status=status,
                    start_datetime=start_dt,
                    now=now,
                    is_admin=is_admin,
                    free_cancellation_hours=self.settings.free_cancellation_hours,
                    late_cancellation_fee_percent=self.settings.late_cancellation_fee_percent,
                )
                refundable_target = breakdown.refundable_amount
                refund_targets = [
                    (tx.id, tx.stripe_payment_intent_id, tx.amount - tx.refunded_amount)
                    for tx in txs
                    if tx.stripe_payment_intent_id and (tx.amount - tx.refunded_amount) > 0
                ]
                has_offline_refundable = any(
                    not tx.stripe_payment_intent_id and (tx.amount - tx.refunded_amount) > 0
                    for tx in txs
                )
            else:
                raise ConflictException(
                    "Only pending or confirmed bookings before pickup can be cancelled"
                )

        if is_pending:
            return await BookingManager(self.session).cancel(
                booking_id=booking_id,
                customer_id=customer_id,
                actor_id=actor_id,
                reason=reason,
            )

        refund_left = refundable_target
        refunded_updates: list[tuple[UUID, str, Decimal]] = []
        for tx_id, pi_id, remaining in refund_targets:
            if refund_left <= Decimal("0.00"):
                break
            alloc = min(remaining, refund_left)
            refund_res = await self.gateway.create_refund(
                payment_intent_id=pi_id,
                amount=alloc,
                metadata={"booking_id": str(booking_id), "transaction_id": str(tx_id)},
                idempotency_key=f"cancel-booking-{booking_id}-{tx_id}",
            )
            refunded_updates.append((tx_id, refund_res.refund_id, alloc))
            refund_left = money(refund_left - alloc)

        cancelled_booking = await BookingManager(self.session).cancel(
            booking_id=booking_id,
            customer_id=customer_id,
            actor_id=actor_id,
            reason=reason,
            allow_confirmed_cancellation=True,
        )

        if refunded_updates or (has_offline_refundable and refundable_target > 0):
            async with self.session.begin():
                for tx_id, refund_id, refunded_amt in refunded_updates:
                    tx = await self.repository.get_transaction_by_id(tx_id, lock=True)
                    if tx is not None:
                        tx.refunded_amount = min(tx.amount, tx.refunded_amount + refunded_amt)
                        tx.stripe_refund_id = refund_id
                        tx.status = (
                            PaymentTransactionStatus.REFUNDED
                            if tx.refunded_amount >= tx.amount
                            else PaymentTransactionStatus.PARTIALLY_REFUNDED
                        )
                locked_booking = await self.session.scalar(
                    select(Booking).where(Booking.id == booking_id).with_for_update()
                )
                if locked_booking is not None:
                    await self.session.flush()
                    if has_offline_refundable and refund_left > Decimal("0.00"):
                        locked_booking.payment_status = PaymentStatus.REFUND_PENDING
                    elif breakdown.cancellation_fee_amount > Decimal(
                        "0.00"
                    ) or refund_left > Decimal("0.00"):
                        locked_booking.payment_status = PaymentStatus.PARTIALLY_REFUNDED
                    else:
                        locked_booking.payment_status = PaymentStatus.REFUNDED
                await self.session.flush()
            async with self.session.begin():
                refreshed = await self.session.scalar(
                    select(Booking).where(Booking.id == booking_id)
                )
                if refreshed is not None:
                    return refreshed
        return cancelled_booking

    async def record_offline_payment(
        self,
        *,
        booking_id: UUID,
        actor_id: UUID,
        data: OfflinePaymentRequest,
    ) -> PaymentTransaction:
        set_audit_actor(self.session, actor_id)
        async with self.session.begin():
            booking = await self.session.scalar(
                select(Booking).where(Booking.id == booking_id).with_for_update()
            )
            if booking is None:
                raise ResourceNotFoundException("Booking was not found")
            if booking.booking_status in {BookingStatus.CANCELLED, BookingStatus.EXPIRED}:
                raise ConflictException("Offline payment cannot be recorded on this booking")
            balance_due = await self._compute_booking_balance_due(booking)
            if balance_due <= Decimal("0.00"):
                raise ConflictException("This booking has no remaining balance due")
            paid_amount = data.amount if data.amount is not None else balance_due
            if paid_amount > balance_due:
                raise InvalidRequestException(
                    f"Payment amount exceeds remaining balance due ({balance_due})"
                )

            open_pending = await self.repository.list_open_pending_for_booking(
                booking.id, lock=True
            )
            for pending_tx in open_pending:
                pending_tx.status = PaymentTransactionStatus.EXPIRED
                pending_tx.failure_reason = "Superseded by offline payment settlement"

            payment_type = (
                PaymentType.ONE_TIME_BOOKING
                if booking.booking_status == BookingStatus.PENDING
                else PaymentType.BOOKING_EXTENSION
            )
            tx = PaymentTransaction(
                id=uuid4(),
                user_id=booking.customer_id,
                booking_id=booking.id,
                payment_type=payment_type,
                provider="OFFLINE",
                status=PaymentTransactionStatus.SUCCEEDED,
                amount=paid_amount,
                refunded_amount=Decimal("0.00"),
                currency=booking.currency,
                receipt_reference=data.receipt_reference,
                extra_data={
                    "booking_reference": booking.booking_reference,
                    "payment_mode": data.payment_mode,
                    "notes": data.notes,
                    "recorded_by": str(actor_id),
                },
            )
            self.session.add(tx)
            await self.session.flush()

            await self._apply_booking_settled_state(
                booking=booking,
                actor_id=actor_id,
                confirmation_reason=f"Offline {data.payment_mode} payment recorded",
            )
            await self.session.flush()
            await self.session.refresh(tx)
            return tx

    async def record_offline_refund(
        self,
        *,
        transaction_id: UUID,
        actor_id: UUID,
        data: OfflineRefundRequest,
    ) -> PaymentTransaction:
        set_audit_actor(self.session, actor_id)
        async with self.session.begin():
            tx = await self.repository.get_transaction_by_id(transaction_id, lock=True)
            if tx is None:
                raise ResourceNotFoundException("Payment transaction was not found")
            if tx.status not in {
                PaymentTransactionStatus.SUCCEEDED,
                PaymentTransactionStatus.PARTIALLY_REFUNDED,
            }:
                raise ConflictException("Only succeeded payment transactions can be refunded")
            already_refunded = tx.refunded_amount or Decimal("0.00")
            remaining = (tx.amount - already_refunded).quantize(Decimal("0.01"))
            if remaining <= Decimal("0.00"):
                raise ConflictException("This transaction is already fully refunded")
            refund_amount = data.amount if data.amount is not None else remaining
            if refund_amount > remaining:
                raise InvalidRequestException(
                    f"Refund amount exceeds remaining refundable balance ({remaining})"
                )

            tx.refunded_amount = min(tx.amount, already_refunded + refund_amount)
            tx.status = (
                PaymentTransactionStatus.REFUNDED
                if tx.refunded_amount >= tx.amount
                else PaymentTransactionStatus.PARTIALLY_REFUNDED
            )
            if data.receipt_reference:
                tx.receipt_reference = data.receipt_reference
            if tx.is_anomaly and tx.refunded_amount >= tx.amount:
                tx.is_anomaly = False
                tx.anomaly_reason = (
                    f"{tx.anomaly_reason or 'Anomaly'} (resolved via offline refund)"[:500]
                )
            if tx.booking_id is not None:
                booking = await self.session.scalar(
                    select(Booking).where(Booking.id == tx.booking_id).with_for_update()
                )
                if booking is not None:
                    await self.session.flush()
                    net_settled = await self.repository.get_net_settled_for_booking(booking.id)
                    booking.payment_status = (
                        PaymentStatus.REFUNDED
                        if net_settled <= Decimal("0.00")
                        else PaymentStatus.PARTIALLY_REFUNDED
                    )
            self.session.add(
                OutboxEvent(
                    aggregate_type="payment",
                    aggregate_id=tx.id,
                    event_type="payment.refunded",
                    payload={
                        "user_ids": [str(tx.user_id)],
                        "notification_type": "PAYMENT_REFUNDED",
                        "title": "Offline refund recorded",
                        "message": (
                            f"An offline refund of {refund_amount} {tx.currency} was recorded."
                        ),
                        "reference_id": str(tx.id),
                        "admin_channels": ["admin:payments"],
                    },
                )
            )
            await self.session.flush()
            await self.session.refresh(tx)
            return tx

    async def settle_booking_deposit(
        self,
        *,
        booking_id: UUID,
        actor_id: UUID,
        data: DepositSettlementRequest,
    ) -> DepositSettlementResponse:
        async with self.session.begin():
            booking = await self.session.scalar(
                select(Booking).where(Booking.id == booking_id).with_for_update()
            )
            if booking is None:
                raise ResourceNotFoundException("Booking was not found")
            if booking.booking_status != BookingStatus.COMPLETED:
                raise ConflictException(
                    "Security deposit can only be settled after vehicle return is completed"
                )
            if booking.deposit_settled_at is not None:
                raise ConflictException(
                    "Security deposit has already been settled for this booking"
                )

            deposit = money(booking.security_deposit_amount)
            inspection_damage = await self.repository.get_post_return_damage_fee(booking.id)
            damage_fee = money(
                data.deduct_damage_fee if data.deduct_damage_fee is not None else inspection_damage
            )
            net_settled = await self.repository.get_net_settled_for_booking(booking.id)
            non_deposit_charges = max(
                Decimal("0.00"), money((booking.total_amount - deposit) + damage_fee)
            )
            refundable_deposit = max(
                Decimal("0.00"),
                min(deposit, money(net_settled - non_deposit_charges)),
            )
            remaining_balance_due = max(Decimal("0.00"), money(non_deposit_charges - net_settled))
            total_retained_from_deposit = max(
                Decimal("0.00"), money(min(deposit, net_settled) - refundable_deposit)
            )
            damage_deducted = min(damage_fee, total_retained_from_deposit)
            late_fee_deducted = max(
                Decimal("0.00"), money(total_retained_from_deposit - damage_deducted)
            )

            refund_targets: list[tuple[UUID, str | None, str, Decimal]] = []
            if refundable_deposit > Decimal("0.00"):
                txs = await self.repository.list_refundable_for_booking(booking.id)
                needed = refundable_deposit
                for candidate in txs:
                    if needed <= Decimal("0.00"):
                        break
                    available = money(candidate.amount - candidate.refunded_amount)
                    if available <= Decimal("0.00"):
                        continue
                    alloc = min(available, needed)
                    refund_targets.append(
                        (
                            candidate.id,
                            candidate.stripe_payment_intent_id,
                            candidate.provider,
                            alloc,
                        )
                    )
                    needed = money(needed - alloc)
                if needed > Decimal("0.00"):
                    raise ConflictException(
                        "Settled booking transactions cannot cover the deposit refund"
                    )
            booking_ref = booking.booking_reference
            booking_user_id = booking.customer_id
            currency = booking.currency

        refund_updates: list[tuple[UUID, str | None, Decimal]] = []
        multi_target = len(refund_targets) > 1
        for target_tx_id, target_pi_id, _provider, alloc in refund_targets:
            refund_id_str: str | None = None
            if target_pi_id:
                refund_res = await self.gateway.create_refund(
                    payment_intent_id=target_pi_id,
                    amount=alloc,
                    reason="requested_by_customer",
                    metadata={
                        "booking_id": str(booking_id),
                        "settlement": "security_deposit",
                    },
                    idempotency_key=(
                        f"deposit-settle-{booking_id}-{target_tx_id}"
                        if multi_target
                        else f"deposit-settle-{booking_id}"
                    ),
                )
                refund_id_str = refund_res.refund_id
            refund_updates.append((target_tx_id, refund_id_str, alloc))

        now = datetime.now(UTC)
        set_audit_actor(self.session, actor_id)
        async with self.session.begin():
            booking = await self.session.scalar(
                select(Booking).where(Booking.id == booking_id).with_for_update()
            )
            if booking is None:
                raise ResourceNotFoundException("Booking was not found")
            if booking.deposit_settled_at is not None:
                raise ConflictException(
                    "Security deposit has already been settled for this booking"
                )

            for target_tx_id, target_refund_id, refunded_amt in refund_updates:
                tx = await self.repository.get_transaction_by_id(target_tx_id, lock=True)
                if tx is not None:
                    tx.refunded_amount = min(tx.amount, tx.refunded_amount + refunded_amt)
                    if target_refund_id:
                        tx.stripe_refund_id = target_refund_id
                    if data.receipt_reference:
                        tx.receipt_reference = data.receipt_reference
                    tx.status = (
                        PaymentTransactionStatus.REFUNDED
                        if tx.refunded_amount >= tx.amount
                        else PaymentTransactionStatus.PARTIALLY_REFUNDED
                    )

            booking.deposit_refunded_amount = refundable_deposit
            booking.deposit_settled_at = now
            await self.session.flush()
            updated_net = await self.repository.get_net_settled_for_booking(booking.id)
            if remaining_balance_due > Decimal("0.00"):
                booking.payment_status = PaymentStatus.PARTIALLY_PAID
            elif refundable_deposit > Decimal("0.00"):
                booking.payment_status = PaymentStatus.PARTIALLY_REFUNDED
            elif updated_net >= non_deposit_charges and non_deposit_charges > Decimal("0.00"):
                booking.payment_status = PaymentStatus.PAID

            self.session.add(
                OutboxEvent(
                    aggregate_type="booking",
                    aggregate_id=booking.id,
                    event_type="booking.deposit_settled",
                    payload={
                        "user_ids": [str(booking_user_id)],
                        "notification_type": "DEPOSIT_SETTLED",
                        "title": "Security deposit settled",
                        "message": (
                            f"Deposit settlement completed for {booking_ref}: "
                            f"{refundable_deposit} {currency} refunded."
                        ),
                        "reference_id": str(booking.id),
                        "admin_channels": ["admin:payments"],
                    },
                )
            )
            await self.session.flush()
            return DepositSettlementResponse(
                booking_id=booking.id,
                booking_reference=booking_ref,
                security_deposit_amount=deposit,
                damage_fee_deducted=damage_deducted,
                late_fee_deducted=late_fee_deducted,
                deposit_refunded_amount=refundable_deposit,
                remaining_balance_due=remaining_balance_due,
                payment_status=booking.payment_status,
                refund_transaction_id=refund_targets[0][0] if refund_targets else None,
                refund_provider=refund_targets[0][2] if refund_targets else None,
                settled_at=now,
            )

    async def sync_transaction(self, *, transaction_id: UUID, actor_id: UUID) -> PaymentTransaction:
        async with self.session.begin():
            tx = await self.repository.get_transaction_by_id(transaction_id)
            if tx is None:
                raise ResourceNotFoundException("Payment transaction was not found")
            if tx.provider != "STRIPE":
                raise ConflictException("Only Stripe transactions can be synchronized")
            session_id = tx.stripe_checkout_session_id
            pi_id = tx.stripe_payment_intent_id

        if session_id:
            await self.sync_checkout_session(session_id=session_id, user_id=None)
        elif pi_id:
            pi_obj = await self.gateway.retrieve_payment_intent(payment_intent_id=pi_id)
            pi_status = str(pi_obj.get("status") or "").casefold()
            late_race: tuple[UUID, str | None, Decimal] | None = None
            async with self.session.begin():
                tx = await self.repository.get_transaction_by_id(transaction_id, lock=True)
                if tx is None:
                    raise ResourceNotFoundException("Payment transaction was not found")
                if pi_status == "succeeded" and tx.status in {
                    PaymentTransactionStatus.PENDING,
                    PaymentTransactionStatus.EXPIRED,
                }:
                    tx.status = PaymentTransactionStatus.SUCCEEDED
                    if tx.booking_id is not None:
                        booking = await self.session.scalar(
                            select(Booking).where(Booking.id == tx.booking_id).with_for_update()
                        )
                        if booking is not None:
                            if booking.booking_status in {
                                BookingStatus.EXPIRED,
                                BookingStatus.CANCELLED,
                            }:
                                late_race = self._flag_late_payment_race(
                                    tx=tx,
                                    booking=booking,
                                    payment_intent_id=pi_id,
                                )
                            else:
                                await self._apply_booking_settled_state(
                                    booking=booking,
                                    actor_id=actor_id,
                                    confirmation_reason="Stripe payment synchronized",
                                )
                elif (
                    pi_status in {"requires_payment_method", "canceled"}
                    and tx.status == PaymentTransactionStatus.PENDING
                ):
                    last_err = (pi_obj.get("last_payment_error") or {}).get("message")
                    tx.status = PaymentTransactionStatus.FAILED
                    if last_err:
                        tx.failure_reason = str(last_err)[:500]
            if late_race is not None:
                await self._handle_late_webhook_race(*late_race)
        else:
            raise ConflictException("Transaction has no Stripe session or PaymentIntent ID to sync")

        return await self.get_transaction(transaction_id, user_id=None)

    async def list_anomalies(
        self, *, include_resolved: bool = False, page: int = 1, page_size: int = 20
    ) -> tuple[list[PaymentTransaction], int]:
        return await self.repository.list_anomalies(
            include_resolved=include_resolved,
            offset=(page - 1) * page_size,
            limit=page_size,
        )

    async def resolve_anomaly(
        self, *, transaction_id: UUID, actor_id: UUID, data: AnomalyResolveRequest
    ) -> PaymentTransaction:
        async with self.session.begin():
            tx = await self.repository.get_transaction_by_id(transaction_id, lock=True)
            if tx is None:
                raise ResourceNotFoundException("Payment transaction was not found")
            if not tx.is_anomaly:
                raise ConflictException("Transaction is not flagged as an anomaly")
            remaining = (tx.amount - tx.refunded_amount).quantize(Decimal("0.01"))
            pi_id = tx.stripe_payment_intent_id

        if data.action == "REFUND" and remaining > Decimal("0.00"):
            if pi_id:
                updated = await self.refund_transaction(
                    transaction_id=transaction_id,
                    actor_id=actor_id,
                    data=RefundRequest(amount=remaining, reason=data.reason),
                    idempotency_key=f"anomaly-{transaction_id}",
                )
            else:
                updated = await self.record_offline_refund(
                    transaction_id=transaction_id,
                    actor_id=actor_id,
                    data=OfflineRefundRequest(amount=remaining, reason=data.reason),
                )
            async with self.session.begin():
                locked = await self.repository.get_transaction_by_id(updated.id, lock=True)
                if locked is not None:
                    locked.is_anomaly = False
                    locked.anomaly_reason = (
                        f"{locked.anomaly_reason or 'Anomaly'} | "
                        f"Resolved: {data.reason or 'Refunded'}"
                    )[:500]
                    await self.session.flush()
                    await self.session.refresh(locked)
                    return locked
            return updated

        set_audit_actor(self.session, actor_id)
        async with self.session.begin():
            tx = await self.repository.get_transaction_by_id(transaction_id, lock=True)
            if tx is None:
                raise ResourceNotFoundException("Payment transaction was not found")
            tx.is_anomaly = False
            tx.anomaly_reason = (
                f"{tx.anomaly_reason or 'Anomaly'} | Dismissed: {data.reason or 'Manual clearance'}"
            )[:500]
            await self.session.flush()
            await self.session.refresh(tx)
            return tx

    async def handle_webhook(self, *, payload: bytes, signature_header: str) -> StripeWebhookAck:
        event = self.gateway.verify_webhook_signature(
            payload=payload, signature_header=signature_header
        )
        payload_hash = sha256(payload).hexdigest()
        late_race: tuple[UUID, str | None, Decimal] | None = None

        try:
            async with self.session.begin():
                try:
                    self.session.add(
                        StripeWebhookEvent(
                            stripe_event_id=event.event_id,
                            event_type=event.event_type,
                            payload_hash=payload_hash,
                            status="PROCESSED",
                        )
                    )
                    await self.session.flush()
                except IntegrityError as error:
                    raise _DuplicateWebhookEvent() from error
                outcome, late_race = await self._dispatch_webhook_event(
                    event.event_type, event.data_object
                )
        except _DuplicateWebhookEvent:
            return StripeWebhookAck(
                received=True,
                event_id=event.event_id,
                event_type=event.event_type,
                status="already_processed",
            )

        if late_race is not None:
            await self._handle_late_webhook_race(*late_race)

        return StripeWebhookAck(
            received=True,
            event_id=event.event_id,
            event_type=event.event_type,
            status=outcome,
        )

    async def _dispatch_webhook_event(
        self, event_type: str, data_object: dict[str, Any]
    ) -> tuple[str, tuple[UUID, str | None, Decimal] | None]:
        if event_type == "checkout.session.completed":
            late_race = await self._on_checkout_completed(data_object)
            return ("late_payment_flagged" if late_race else "processed"), late_race
        if event_type == "checkout.session.expired":
            await self._on_checkout_expired(data_object)
            return "processed", None
        if event_type == "payment_intent.payment_failed":
            await self._on_payment_failed(data_object)
            return "processed", None
        if event_type == "invoice.paid":
            await self._on_invoice_paid(data_object)
            return "processed", None
        if event_type == "invoice.payment_failed":
            await self._on_invoice_failed(data_object)
            return "processed", None
        if event_type in {"customer.subscription.updated", "customer.subscription.deleted"}:
            await self._on_subscription_changed(data_object, deleted=event_type.endswith("deleted"))
            return "processed", None
        if event_type == "charge.refunded":
            await self._on_charge_refunded(data_object)
            return "processed", None
        return "ignored", None

    async def _handle_late_webhook_race(
        self, tx_id: UUID, payment_intent_id: str | None, refund_amount: Decimal
    ) -> None:
        if not payment_intent_id or refund_amount <= Decimal("0.00"):
            return
        try:
            refund_res = await self.gateway.create_refund(
                payment_intent_id=payment_intent_id,
                amount=refund_amount,
                reason="requested_by_customer",
                metadata={"anomaly": "late_webhook_race", "transaction_id": str(tx_id)},
                idempotency_key=f"late-race-refund-{tx_id}",
            )
        except ExternalServiceException:
            return

        async with self.session.begin():
            tx = await self.repository.get_transaction_by_id(tx_id, lock=True)
            if tx is None:
                return
            tx.refunded_amount = min(tx.amount, tx.refunded_amount + refund_amount)
            tx.stripe_refund_id = refund_res.refund_id
            tx.status = PaymentTransactionStatus.REFUNDED
            tx.is_anomaly = False
            tx.anomaly_reason = f"{tx.anomaly_reason or 'Late payment'} (auto-refunded)"[:500]
            if tx.booking_id is not None:
                booking = await self.session.scalar(
                    select(Booking).where(Booking.id == tx.booking_id).with_for_update()
                )
                if booking is not None and booking.payment_status in {
                    PaymentStatus.UNPAID,
                    PaymentStatus.REFUND_PENDING,
                }:
                    booking.payment_status = PaymentStatus.REFUNDED

    async def _apply_booking_settled_state(
        self, *, booking: Booking, actor_id: UUID, confirmation_reason: str
    ) -> None:
        await self.session.flush()
        net_settled = await self.repository.get_net_settled_for_booking(booking.id)
        if booking.booking_status == BookingStatus.COMPLETED:
            damage_fee = await self.repository.get_post_return_damage_fee(booking.id)
            if getattr(booking, "deposit_settled_at", None) is not None:
                obligation = (booking.total_amount - booking.security_deposit_amount) + damage_fee
            else:
                obligation = booking.total_amount + damage_fee
        else:
            obligation = booking.total_amount
        booking.payment_status = (
            PaymentStatus.PAID if net_settled >= obligation else PaymentStatus.PARTIALLY_PAID
        )
        previous_status = booking.booking_status
        if previous_status == BookingStatus.PENDING:
            booking.booking_status = BookingStatus.CONFIRMED
            booking.expires_at = None
            block = await self.session.scalar(
                select(VehicleTimeBlock)
                .where(
                    VehicleTimeBlock.booking_id == booking.id,
                    VehicleTimeBlock.is_active.is_(True),
                )
                .with_for_update()
            )
            if block is not None:
                block.block_type = VehicleBlockType.BOOKING_CONFIRMED
            self.session.add(
                BookingStatusHistory(
                    booking_id=booking.id,
                    old_status=previous_status,
                    new_status=BookingStatus.CONFIRMED,
                    changed_by=actor_id,
                    reason=confirmation_reason,
                )
            )
        self.session.add(
            OutboxEvent(
                aggregate_type="booking",
                aggregate_id=booking.id,
                event_type="booking.payment_succeeded",
                payload={
                    "user_ids": [str(booking.customer_id)],
                    "notification_type": "PAYMENT_SUCCEEDED",
                    "title": "Booking payment confirmed",
                    "message": f"Payment received for reservation {booking.booking_reference}.",
                    "reference_id": str(booking.id),
                    "admin_channels": ["admin:bookings", "admin:payments"],
                },
            )
        )

    async def _on_checkout_completed(
        self, session_obj: dict[str, Any]
    ) -> tuple[UUID, str | None, Decimal] | None:
        session_id = str(session_obj.get("id") or "")
        mode = str(session_obj.get("mode") or "")
        payment_intent_id = (
            str(session_obj["payment_intent"]) if session_obj.get("payment_intent") else None
        )
        if session_obj.get("payment_status") == "unpaid":
            return None
        if mode == "subscription":
            await self._activate_subscription_checkout(session_obj, session_id)
            return None

        tx = await self.repository.get_transaction_by_checkout_session(session_id, lock=True)
        if tx is None:
            return None
        if tx.status in {
            PaymentTransactionStatus.SUCCEEDED,
            PaymentTransactionStatus.REFUNDED,
            PaymentTransactionStatus.PARTIALLY_REFUNDED,
        }:
            return None

        tx.status = PaymentTransactionStatus.SUCCEEDED
        if payment_intent_id:
            tx.stripe_payment_intent_id = payment_intent_id
        if tx.booking_id is None:
            return None

        booking = await self.session.scalar(
            select(Booking).where(Booking.id == tx.booking_id).with_for_update()
        )
        if booking is None:
            return None

        if booking.booking_status in {BookingStatus.EXPIRED, BookingStatus.CANCELLED} or (
            booking.payment_status == PaymentStatus.PAID
            and tx.payment_type == PaymentType.ONE_TIME_BOOKING
        ):
            return self._flag_late_payment_race(
                tx=tx, booking=booking, payment_intent_id=payment_intent_id
            )

        await self._apply_booking_settled_state(
            booking=booking,
            actor_id=booking.customer_id,
            confirmation_reason="Stripe payment completed",
        )
        return None

    def _flag_late_payment_race(
        self,
        *,
        tx: PaymentTransaction,
        booking: Booking,
        payment_intent_id: str | None,
    ) -> tuple[UUID, str | None, Decimal]:
        tx.is_anomaly = True
        tx.anomaly_reason = (
            f"Late webhook payment received while booking was {booking.booking_status.value}"
        )[:500]
        if booking.payment_status in {PaymentStatus.UNPAID, PaymentStatus.PARTIALLY_PAID}:
            booking.payment_status = PaymentStatus.REFUND_PENDING
        elif booking.payment_status != PaymentStatus.PAID:
            booking.payment_status = PaymentStatus.REFUND_PENDING
        self.session.add(
            OutboxEvent(
                aggregate_type="payment",
                aggregate_id=tx.id,
                event_type="payment.late_race_detected",
                payload={
                    "user_ids": [str(booking.customer_id)],
                    "notification_type": "PAYMENT_ANOMALY",
                    "title": "Late booking payment flagged for refund",
                    "message": (
                        f"Payment completed after reservation {booking.booking_reference} "
                        f"became {booking.booking_status.value.lower()}."
                    ),
                    "reference_id": str(tx.id),
                    "admin_channels": ["admin:payments", "admin:bookings"],
                },
            )
        )
        return tx.id, payment_intent_id, tx.amount

    async def _activate_subscription_checkout(
        self, session_obj: dict[str, Any], session_id: str
    ) -> None:
        sub_id_str = str(session_obj.get("subscription") or "")
        local_sub = await self.session.scalar(
            select(CustomerSubscription)
            .where(CustomerSubscription.stripe_latest_checkout_session_id == session_id)
            .with_for_update()
        )
        if local_sub is not None:
            if sub_id_str:
                local_sub.stripe_subscription_id = sub_id_str
            local_sub.status = SubscriptionStatus.ACTIVE
            local_sub.cancel_at_period_end = False
            local_sub.cancelled_at = None
            self.session.add(
                OutboxEvent(
                    aggregate_type="subscription",
                    aggregate_id=local_sub.id,
                    event_type="subscription.activated",
                    payload={
                        "user_ids": [str(local_sub.user_id)],
                        "notification_type": "SUBSCRIPTION_ACTIVATED",
                        "title": "Membership subscription active",
                        "message": "Your fleet membership subscription is now active.",
                        "reference_id": str(local_sub.id),
                        "admin_channels": ["admin:payments"],
                    },
                )
            )
        tx = await self.repository.get_transaction_by_checkout_session(session_id, lock=True)
        if tx is not None and tx.status == PaymentTransactionStatus.PENDING:
            tx.status = PaymentTransactionStatus.SUCCEEDED
            invoice_id = session_obj.get("invoice")
            if invoice_id:
                tx.stripe_invoice_id = str(invoice_id)

    async def _on_checkout_expired(self, session_obj: dict[str, Any]) -> None:
        session_id = str(session_obj.get("id") or "")
        tx = await self.repository.get_transaction_by_checkout_session(session_id, lock=True)
        if tx is not None and tx.status == PaymentTransactionStatus.PENDING:
            tx.status = PaymentTransactionStatus.EXPIRED

    async def _on_payment_failed(self, pi_obj: dict[str, Any]) -> None:
        pi_id = str(pi_obj.get("id") or "")
        last_error = pi_obj.get("last_payment_error") or {}
        message = str(last_error.get("message") or "Stripe payment failed")[:500]
        tx = await self.repository.get_transaction_by_payment_intent(pi_id, lock=True)
        if tx is None:
            tx_id_meta = (pi_obj.get("metadata") or {}).get("transaction_id")
            if tx_id_meta:
                try:
                    tx = await self.repository.get_transaction_by_id(
                        UUID(str(tx_id_meta)), lock=True
                    )
                except ValueError:
                    tx = None
        if tx is None or tx.status == PaymentTransactionStatus.SUCCEEDED:
            return
        tx.status = PaymentTransactionStatus.FAILED
        tx.failure_reason = message
        if tx.booking_id is not None:
            booking = await self.session.scalar(
                select(Booking).where(Booking.id == tx.booking_id).with_for_update()
            )
            if booking is not None and booking.booking_status == BookingStatus.PENDING:
                booking.payment_status = PaymentStatus.FAILED

    async def _on_invoice_paid(self, invoice_obj: dict[str, Any]) -> None:
        stripe_sub_id = _extract_invoice_subscription_id(invoice_obj)
        invoice_id = str(invoice_obj.get("id") or "")
        if not stripe_sub_id:
            return
        local_sub = await self.session.scalar(
            select(CustomerSubscription)
            .where(CustomerSubscription.stripe_subscription_id == stripe_sub_id)
            .with_for_update()
        )
        if local_sub is None:
            meta_sub_id = _extract_invoice_sub_metadata(invoice_obj).get("local_subscription_id")
            if meta_sub_id:
                try:
                    local_sub = await self.session.scalar(
                        select(CustomerSubscription)
                        .where(CustomerSubscription.id == UUID(str(meta_sub_id)))
                        .with_for_update()
                    )
                except ValueError:
                    local_sub = None
        if local_sub is None:
            return
        local_sub.stripe_subscription_id = stripe_sub_id
        local_sub.status = SubscriptionStatus.ACTIVE
        period_start, period_end = _extract_period_bounds(invoice_obj)
        if period_start is not None:
            local_sub.current_period_start = period_start
        if period_end is not None:
            local_sub.current_period_end = period_end

        amount_minor = int(invoice_obj.get("amount_paid") or 0)
        pending_price_id = getattr(local_sub, "pending_stripe_price_id", None)
        if pending_price_id is not None:
            paid_amount = minor_units_to_amount(amount_minor) if amount_minor > 0 else None
            pending_price_amount = getattr(local_sub, "pending_price_amount", None)
            effective_at = getattr(local_sub, "price_change_effective_at", None)
            effective_reached = (
                effective_at is None
                or datetime.now(UTC) >= effective_at
                or (
                    paid_amount is not None
                    and pending_price_amount is not None
                    and paid_amount == pending_price_amount
                )
            )
            if effective_reached:
                if pending_price_amount is not None:
                    local_sub.locked_price_amount = pending_price_amount
                local_sub.locked_stripe_price_id = pending_price_id
                local_sub.pending_price_amount = None
                local_sub.pending_stripe_price_id = None
                local_sub.price_change_effective_at = None
                local_sub.is_grandfathered = False

        if invoice_id:
            existing_tx = await self.session.scalar(
                select(PaymentTransaction).where(PaymentTransaction.stripe_invoice_id == invoice_id)
            )
            if existing_tx is None:
                pending_tx = None
                if local_sub.stripe_latest_checkout_session_id:
                    pending_tx = await self.session.scalar(
                        select(PaymentTransaction)
                        .where(
                            PaymentTransaction.subscription_id == local_sub.id,
                            PaymentTransaction.stripe_checkout_session_id
                            == local_sub.stripe_latest_checkout_session_id,
                            PaymentTransaction.stripe_invoice_id.is_(None),
                        )
                        .with_for_update()
                    )
                currency = str(invoice_obj.get("currency") or "inr").upper()
                pi_id = (
                    str(invoice_obj["payment_intent"])
                    if invoice_obj.get("payment_intent")
                    else None
                )
                if pending_tx is not None:
                    pending_tx.status = PaymentTransactionStatus.SUCCEEDED
                    pending_tx.stripe_invoice_id = invoice_id
                    pending_tx.stripe_payment_intent_id = pi_id
                    if amount_minor > 0:
                        pending_tx.amount = minor_units_to_amount(amount_minor)
                else:
                    self.session.add(
                        PaymentTransaction(
                            user_id=local_sub.user_id,
                            subscription_id=local_sub.id,
                            payment_type=PaymentType.SUBSCRIPTION_INVOICE,
                            provider="STRIPE",
                            status=PaymentTransactionStatus.SUCCEEDED,
                            amount=minor_units_to_amount(amount_minor),
                            currency=currency,
                            stripe_invoice_id=invoice_id,
                            stripe_payment_intent_id=pi_id,
                        )
                    )

    async def _on_invoice_failed(self, invoice_obj: dict[str, Any]) -> None:
        stripe_sub_id = _extract_invoice_subscription_id(invoice_obj)
        if not stripe_sub_id:
            return
        local_sub = await self.session.scalar(
            select(CustomerSubscription)
            .where(CustomerSubscription.stripe_subscription_id == stripe_sub_id)
            .with_for_update()
        )
        if local_sub is None:
            return
        local_sub.status = SubscriptionStatus.PAST_DUE
        self.session.add(
            OutboxEvent(
                aggregate_type="subscription",
                aggregate_id=local_sub.id,
                event_type="subscription.payment_failed",
                payload={
                    "user_ids": [str(local_sub.user_id)],
                    "notification_type": "SUBSCRIPTION_PAYMENT_FAILED",
                    "title": "Subscription payment failed",
                    "message": "Your membership renewal payment failed. Please update your card.",
                    "reference_id": str(local_sub.id),
                    "admin_channels": ["admin:payments"],
                },
            )
        )

    async def _on_subscription_changed(self, sub_obj: dict[str, Any], *, deleted: bool) -> None:
        stripe_sub_id = str(sub_obj.get("id") or "")
        if not stripe_sub_id:
            return
        local_sub = await self.session.scalar(
            select(CustomerSubscription)
            .where(CustomerSubscription.stripe_subscription_id == stripe_sub_id)
            .with_for_update()
        )
        if local_sub is None:
            return
        if deleted:
            local_sub.status = SubscriptionStatus.CANCELLED
            local_sub.cancelled_at = local_sub.cancelled_at or datetime.now(UTC)
            return
        raw_status = str(sub_obj.get("status") or "").casefold()
        mapped = STRIPE_SUBSCRIPTION_STATUS_MAP.get(raw_status)
        if mapped is not None:
            local_sub.status = mapped
        local_sub.cancel_at_period_end = bool(sub_obj.get("cancel_at_period_end", False))
        if mapped == SubscriptionStatus.CANCELLED and local_sub.cancelled_at is None:
            local_sub.cancelled_at = datetime.now(UTC)
        period_start, period_end = _extract_period_bounds(sub_obj)
        if period_start is not None:
            local_sub.current_period_start = period_start
        if period_end is not None:
            local_sub.current_period_end = period_end

    async def _on_charge_refunded(self, charge_obj: dict[str, Any]) -> None:
        pi_id = str(charge_obj.get("payment_intent") or "")
        charge_id = str(charge_obj.get("id") or "")
        if not pi_id:
            return
        tx = await self.repository.get_transaction_by_payment_intent(pi_id, lock=True)
        if tx is None:
            return
        amount_refunded_minor = int(charge_obj.get("amount_refunded") or 0)
        refunded_dec = min(tx.amount, minor_units_to_amount(amount_refunded_minor))
        tx.refunded_amount = refunded_dec
        if charge_id:
            tx.stripe_charge_id = charge_id
        tx.status = (
            PaymentTransactionStatus.REFUNDED
            if refunded_dec >= tx.amount
            else PaymentTransactionStatus.PARTIALLY_REFUNDED
        )
        if tx.booking_id is not None:
            booking = await self.session.scalar(
                select(Booking).where(Booking.id == tx.booking_id).with_for_update()
            )
            if booking is not None:
                await self.session.flush()
                net_settled = await self.repository.get_net_settled_for_booking(booking.id)
                booking.payment_status = (
                    PaymentStatus.REFUNDED
                    if net_settled <= Decimal("0.00")
                    else PaymentStatus.PARTIALLY_REFUNDED
                )
