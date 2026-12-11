from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.audit import set_audit_actor
from app.core.exceptions import ConflictException, ResourceNotFoundException
from app.integrations.payments import PaymentGateway, StripePaymentGateway, minor_units_to_amount
from app.managers.payment_manager import (
    STRIPE_SUBSCRIPTION_STATUS_MAP,
    PaymentManager,
    _extract_period_bounds,
    ensure_stripe_customer,
)
from app.models.notification_model import OutboxEvent
from app.models.payment_model import (
    CustomerSubscription,
    PaymentTransaction,
    PaymentTransactionStatus,
    PaymentType,
    SubscriptionPlan,
    SubscriptionStatus,
)
from app.repositories.payment_repository import PaymentRepository
from app.schemas.payment_schema import (
    AdminSubscriptionCancelRequest,
    BillingPortalRequest,
    BillingPortalResponse,
    SubscriptionChangePlanRequest,
    SubscriptionCheckoutRequest,
    SubscriptionCheckoutResponse,
    SubscriptionPlanCreate,
    SubscriptionPlanUpdate,
    SubscriptionRetryPaymentResponse,
)

LIVE_SUBSCRIPTION_STATUSES = (
    SubscriptionStatus.INCOMPLETE,
    SubscriptionStatus.TRIALING,
    SubscriptionStatus.ACTIVE,
    SubscriptionStatus.PAST_DUE,
)


class SubscriptionManager:
    def __init__(self, session: AsyncSession, gateway: PaymentGateway | None = None) -> None:
        self.session = session
        self.gateway = gateway or StripePaymentGateway()
        self.repository = PaymentRepository(session)
        self.settings = get_settings()

    async def list_plans(
        self, *, active_only: bool = True, search: str | None = None
    ) -> list[SubscriptionPlan]:
        return await self.repository.list_plans(active_only=active_only, search=search)

    async def create_plan(
        self, *, actor_id: UUID, data: SubscriptionPlanCreate
    ) -> SubscriptionPlan:
        async with self.session.begin():
            existing = await self.session.scalar(
                select(SubscriptionPlan.id).where(SubscriptionPlan.code == data.code)
            )
            if existing is not None:
                raise ConflictException("A subscription plan with this code already exists")

        stripe_ids = await self.gateway.create_subscription_product_and_price(
            name=data.name,
            description=data.description,
            amount=data.price_amount,
            currency=data.currency,
            interval=data.interval.value,
            interval_count=data.interval_count,
            metadata={"plan_code": data.code},
        )
        set_audit_actor(self.session, actor_id)
        plan = SubscriptionPlan(
            code=data.code,
            name=data.name,
            description=data.description,
            interval=data.interval,
            interval_count=data.interval_count,
            price_amount=data.price_amount,
            currency=data.currency,
            discount_percent=data.discount_percent,
            waive_security_deposit=data.waive_security_deposit,
            stripe_product_id=stripe_ids.product_id,
            stripe_price_id=stripe_ids.price_id,
            is_active=True,
        )
        try:
            async with self.session.begin():
                self.session.add(plan)
                await self.session.flush()
                await self.session.refresh(plan)
        except IntegrityError as error:
            raise ConflictException("A subscription plan with this code already exists") from error
        return plan

    async def update_plan(
        self, *, plan_id: UUID, actor_id: UUID, data: SubscriptionPlanUpdate
    ) -> SubscriptionPlan:
        set_audit_actor(self.session, actor_id)
        async with self.session.begin():
            plan = await self.session.scalar(
                select(SubscriptionPlan).where(SubscriptionPlan.id == plan_id).with_for_update()
            )
            if plan is None:
                raise ResourceNotFoundException("Subscription plan was not found")
            for field, value in data.model_dump(exclude_unset=True).items():
                setattr(plan, field, value)
            await self.session.flush()
            await self.session.refresh(plan)
        return plan

    async def create_checkout(
        self,
        *,
        user_id: UUID,
        data: SubscriptionCheckoutRequest,
        idempotency_key: str,
    ) -> SubscriptionCheckoutResponse:
        cleaned_key = idempotency_key.strip()
        if len(cleaned_key) < 8:
            raise ConflictException("Idempotency-Key must contain at least 8 non-space characters")

        async with self.session.begin():
            existing_tx = await self.repository.get_transaction_by_idempotency(
                user_id=user_id, idempotency_key=cleaned_key
            )
            if existing_tx is not None:
                if existing_tx.subscription_id is None or not existing_tx.checkout_url:
                    raise ConflictException(
                        "This Idempotency-Key was already used for another payment"
                    )
                sub = await self.session.scalar(
                    select(CustomerSubscription).where(
                        CustomerSubscription.id == existing_tx.subscription_id
                    )
                )
                if sub is None or not existing_tx.stripe_checkout_session_id:
                    raise ConflictException("Existing subscription checkout is unavailable")
                return SubscriptionCheckoutResponse(
                    subscription_id=sub.id,
                    plan_id=sub.plan_id,
                    stripe_checkout_session_id=existing_tx.stripe_checkout_session_id,
                    checkout_url=existing_tx.checkout_url,
                    publishable_key=self.settings.stripe_publishable_key,
                )

            plan = await self.session.scalar(
                select(SubscriptionPlan).where(
                    SubscriptionPlan.id == data.plan_id, SubscriptionPlan.is_active.is_(True)
                )
            )
            if plan is None:
                raise ResourceNotFoundException("Active subscription plan was not found")
            if not plan.stripe_price_id:
                raise ConflictException("Subscription plan is not synced with Stripe pricing")

            live_sub = await self.session.scalar(
                select(CustomerSubscription)
                .where(
                    CustomerSubscription.user_id == user_id,
                    CustomerSubscription.status.in_(LIVE_SUBSCRIPTION_STATUSES),
                )
                .with_for_update()
            )
            if live_sub is not None and live_sub.status != SubscriptionStatus.INCOMPLETE:
                raise ConflictException("You already have an active membership subscription")
            stripe_price_id = plan.stripe_price_id
            plan_amount = plan.price_amount
            plan_currency = plan.currency
            reusable_sub_id = live_sub.id if live_sub is not None else None

        stripe_customer_id = await ensure_stripe_customer(
            self.session, self.gateway, user_id=user_id
        )

        async with self.session.begin():
            if reusable_sub_id is not None:
                sub_record = await self.session.scalar(
                    select(CustomerSubscription)
                    .where(CustomerSubscription.id == reusable_sub_id)
                    .with_for_update()
                )
                if sub_record is None:
                    raise ResourceNotFoundException("Subscription draft was not found")
                sub_record.plan_id = data.plan_id
                sub_record.stripe_customer_id = stripe_customer_id
            else:
                sub_record = CustomerSubscription(
                    user_id=user_id,
                    plan_id=data.plan_id,
                    status=SubscriptionStatus.INCOMPLETE,
                    stripe_customer_id=stripe_customer_id,
                )
                self.session.add(sub_record)
            await self.session.flush()
            sub_uuid = sub_record.id

        session_res = await self.gateway.create_subscription_checkout_session(
            customer_id=stripe_customer_id,
            price_id=stripe_price_id,
            success_url=data.success_url or self.settings.stripe_success_url,
            cancel_url=data.cancel_url or self.settings.stripe_cancel_url,
            client_reference_id=str(sub_uuid),
            metadata={
                "local_subscription_id": str(sub_uuid),
                "plan_id": str(data.plan_id),
                "user_id": str(user_id),
            },
            idempotency_key=f"sub-checkout-{user_id}-{cleaned_key}",
        )

        async with self.session.begin():
            locked_sub = await self.session.scalar(
                select(CustomerSubscription)
                .where(CustomerSubscription.id == sub_uuid)
                .with_for_update()
            )
            if locked_sub is not None:
                locked_sub.stripe_latest_checkout_session_id = session_res.session_id
            self.session.add(
                PaymentTransaction(
                    user_id=user_id,
                    subscription_id=sub_uuid,
                    payment_type=PaymentType.SUBSCRIPTION_INVOICE,
                    provider="STRIPE",
                    status=PaymentTransactionStatus.PENDING,
                    amount=plan_amount,
                    currency=plan_currency,
                    stripe_checkout_session_id=session_res.session_id,
                    checkout_url=session_res.url,
                    idempotency_key=cleaned_key,
                    extra_data={"plan_id": str(data.plan_id)},
                )
            )
            await self.session.flush()

        return SubscriptionCheckoutResponse(
            subscription_id=sub_uuid,
            plan_id=data.plan_id,
            stripe_checkout_session_id=session_res.session_id,
            checkout_url=session_res.url,
            publishable_key=self.settings.stripe_publishable_key,
        )

    async def cancel_my_subscription(
        self, *, user_id: UUID, immediate: bool = False
    ) -> CustomerSubscription:
        async with self.session.begin():
            sub = await self.session.scalar(
                select(CustomerSubscription)
                .where(
                    CustomerSubscription.user_id == user_id,
                    CustomerSubscription.status.in_(
                        (
                            SubscriptionStatus.ACTIVE,
                            SubscriptionStatus.TRIALING,
                            SubscriptionStatus.PAST_DUE,
                        )
                    ),
                )
                .with_for_update()
            )
            if sub is None:
                raise ResourceNotFoundException("No active membership subscription was found")
            if not sub.stripe_subscription_id:
                raise ConflictException("Subscription is missing its Stripe subscription ID")
            stripe_sub_id = sub.stripe_subscription_id
            sub_id = sub.id

        cancel_res = await self.gateway.cancel_subscription(
            stripe_subscription_id=stripe_sub_id, immediate=immediate
        )

        async with self.session.begin():
            sub = await self.session.scalar(
                select(CustomerSubscription)
                .where(CustomerSubscription.id == sub_id)
                .with_for_update()
            )
            if sub is None:
                raise ResourceNotFoundException("Subscription was not found")
            sub.cancel_at_period_end = cancel_res.cancel_at_period_end
            if immediate:
                sub.status = SubscriptionStatus.CANCELLED
                sub.cancelled_at = datetime.now(UTC)
            await self.session.flush()
            await self.session.refresh(sub)
            return sub

    async def create_billing_portal(
        self, *, user_id: UUID, data: BillingPortalRequest
    ) -> BillingPortalResponse:
        stripe_customer_id = await ensure_stripe_customer(
            self.session, self.gateway, user_id=user_id
        )
        portal = await self.gateway.create_billing_portal_session(
            customer_id=stripe_customer_id,
            return_url=data.return_url or self.settings.stripe_portal_return_url,
        )
        return BillingPortalResponse(url=portal.url)

    async def list_subscriptions(
        self,
        *,
        user_id: UUID | None,
        status: SubscriptionStatus | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[CustomerSubscription], int]:
        return await self.repository.list_subscriptions(
            user_id=user_id,
            status=status,
            search=search,
            offset=(page - 1) * page_size,
            limit=page_size,
        )

    async def change_my_plan(
        self, *, user_id: UUID, data: SubscriptionChangePlanRequest
    ) -> CustomerSubscription:
        async with self.session.begin():
            sub = await self.session.scalar(
                select(CustomerSubscription)
                .where(
                    CustomerSubscription.user_id == user_id,
                    CustomerSubscription.status.in_(
                        (SubscriptionStatus.ACTIVE, SubscriptionStatus.TRIALING)
                    ),
                )
                .with_for_update()
            )
            if sub is None:
                raise ResourceNotFoundException("No active membership subscription was found")
            if not sub.stripe_subscription_id:
                raise ConflictException("Subscription is missing its Stripe subscription ID")
            if sub.plan_id == data.new_plan_id:
                raise ConflictException("Subscription is already on this plan")
            new_plan = await self.session.scalar(
                select(SubscriptionPlan).where(
                    SubscriptionPlan.id == data.new_plan_id,
                    SubscriptionPlan.is_active.is_(True),
                )
            )
            if new_plan is None:
                raise ResourceNotFoundException("Target active subscription plan was not found")
            if not new_plan.stripe_price_id:
                raise ConflictException("Target subscription plan has no Stripe price configured")
            stripe_sub_id = sub.stripe_subscription_id
            new_price_id = new_plan.stripe_price_id
            sub_id = sub.id

        stripe_sub = await self.gateway.update_subscription_price(
            stripe_subscription_id=stripe_sub_id,
            new_price_id=new_price_id,
            proration_behavior=data.proration_behavior,
        )

        set_audit_actor(self.session, user_id)
        async with self.session.begin():
            sub = await self.session.scalar(
                select(CustomerSubscription)
                .where(CustomerSubscription.id == sub_id)
                .with_for_update()
            )
            if sub is None:
                raise ResourceNotFoundException("Subscription was not found")
            sub.plan_id = data.new_plan_id
            sub.cancel_at_period_end = bool(stripe_sub.get("cancel_at_period_end", False))
            raw_status = str(stripe_sub.get("status") or "").casefold()
            mapped = STRIPE_SUBSCRIPTION_STATUS_MAP.get(raw_status)
            if mapped is not None:
                sub.status = mapped
            period_start, period_end = _extract_period_bounds(stripe_sub)
            if period_start is not None:
                sub.current_period_start = period_start
            if period_end is not None:
                sub.current_period_end = period_end
            await self.session.flush()
            await self.session.refresh(sub)
            return sub

    async def resume_my_subscription(self, *, user_id: UUID) -> CustomerSubscription:
        async with self.session.begin():
            sub = await self.session.scalar(
                select(CustomerSubscription)
                .where(
                    CustomerSubscription.user_id == user_id,
                    CustomerSubscription.status.in_(
                        (SubscriptionStatus.ACTIVE, SubscriptionStatus.TRIALING)
                    ),
                )
                .with_for_update()
            )
            if sub is None:
                raise ResourceNotFoundException("No active membership subscription was found")
            if not sub.cancel_at_period_end:
                raise ConflictException("Subscription is not scheduled for cancellation")
            if not sub.stripe_subscription_id:
                raise ConflictException("Subscription is missing its Stripe subscription ID")
            stripe_sub_id = sub.stripe_subscription_id
            sub_id = sub.id

        resumed = await self.gateway.resume_subscription(stripe_subscription_id=stripe_sub_id)
        set_audit_actor(self.session, user_id)
        async with self.session.begin():
            sub = await self.session.scalar(
                select(CustomerSubscription)
                .where(CustomerSubscription.id == sub_id)
                .with_for_update()
            )
            if sub is None:
                raise ResourceNotFoundException("Subscription was not found")
            sub.cancel_at_period_end = resumed.cancel_at_period_end
            await self.session.flush()
            await self.session.refresh(sub)
            return sub

    async def retry_my_subscription_payment(
        self, *, user_id: UUID
    ) -> SubscriptionRetryPaymentResponse:
        async with self.session.begin():
            sub = await self.session.scalar(
                select(CustomerSubscription).where(
                    CustomerSubscription.user_id == user_id,
                    CustomerSubscription.status.in_(
                        (SubscriptionStatus.PAST_DUE, SubscriptionStatus.INCOMPLETE)
                    ),
                )
            )
            if sub is None:
                raise ResourceNotFoundException(
                    "No past-due or incomplete subscription was found to retry"
                )
            if not sub.stripe_subscription_id:
                raise ConflictException("Subscription does not yet have a Stripe subscription ID")
            stripe_sub_id = sub.stripe_subscription_id
            sub_id = sub.id
            sub_status = sub.status

        stripe_sub = await self.gateway.retrieve_subscription(stripe_subscription_id=stripe_sub_id)
        latest_invoice = stripe_sub.get("latest_invoice")
        invoice_obj: dict[str, object] | None = None
        invoice_id: str | None = None
        if isinstance(latest_invoice, dict):
            invoice_obj = latest_invoice
            invoice_id = str(latest_invoice.get("id") or "") or None
        elif isinstance(latest_invoice, str) and latest_invoice.strip():
            invoice_id = latest_invoice.strip()
            invoice_obj = await self.gateway.retrieve_invoice(invoice_id=invoice_id)

        hosted_url = (
            str(invoice_obj.get("hosted_invoice_url"))
            if invoice_obj and invoice_obj.get("hosted_invoice_url")
            else None
        )
        if not hosted_url:
            portal = await self.create_billing_portal(user_id=user_id, data=BillingPortalRequest())
            hosted_url = portal.url

        amount_due_raw = invoice_obj.get("amount_due") if invoice_obj else None
        amount_due = (
            minor_units_to_amount(int(amount_due_raw))
            if isinstance(amount_due_raw, int) and amount_due_raw > 0
            else None
        )
        currency = (
            str(invoice_obj.get("currency")).upper()
            if invoice_obj and invoice_obj.get("currency")
            else None
        )
        return SubscriptionRetryPaymentResponse(
            subscription_id=sub_id,
            status=sub_status,
            stripe_invoice_id=invoice_id,
            hosted_invoice_url=hosted_url,
            amount_due=amount_due,
            currency=currency,
        )

    async def sync_subscription(
        self, *, subscription_id: UUID, actor_id: UUID
    ) -> CustomerSubscription:
        async with self.session.begin():
            sub = await self.session.scalar(
                select(CustomerSubscription).where(CustomerSubscription.id == subscription_id)
            )
            if sub is None:
                raise ResourceNotFoundException("Subscription was not found")
            stripe_sub_id = sub.stripe_subscription_id
            checkout_session_id = sub.stripe_latest_checkout_session_id

        if stripe_sub_id:
            stripe_sub = await self.gateway.retrieve_subscription(
                stripe_subscription_id=stripe_sub_id
            )
            set_audit_actor(self.session, actor_id)
            async with self.session.begin():
                sub = await self.session.scalar(
                    select(CustomerSubscription)
                    .where(CustomerSubscription.id == subscription_id)
                    .with_for_update()
                )
                if sub is None:
                    raise ResourceNotFoundException("Subscription was not found")
                raw_status = str(stripe_sub.get("status") or "").casefold()
                mapped = STRIPE_SUBSCRIPTION_STATUS_MAP.get(raw_status)
                if mapped is not None:
                    sub.status = mapped
                sub.cancel_at_period_end = bool(stripe_sub.get("cancel_at_period_end", False))
                if sub.status == SubscriptionStatus.CANCELLED and sub.cancelled_at is None:
                    sub.cancelled_at = datetime.now(UTC)
                period_start, period_end = _extract_period_bounds(stripe_sub)
                if period_start is not None:
                    sub.current_period_start = period_start
                if period_end is not None:
                    sub.current_period_end = period_end
                await self.session.flush()
                await self.session.refresh(sub)
                return sub

        if checkout_session_id:
            await PaymentManager(self.session, gateway=self.gateway).sync_checkout_session(
                session_id=checkout_session_id, user_id=None
            )
            async with self.session.begin():
                refreshed = await self.session.scalar(
                    select(CustomerSubscription).where(CustomerSubscription.id == subscription_id)
                )
                if refreshed is None:
                    raise ResourceNotFoundException("Subscription was not found")
                return refreshed

        raise ConflictException("Subscription has no Stripe subscription or checkout ID to sync")

    async def admin_cancel_subscription(
        self,
        *,
        subscription_id: UUID,
        actor_id: UUID,
        data: AdminSubscriptionCancelRequest,
    ) -> CustomerSubscription:
        async with self.session.begin():
            sub = await self.session.scalar(
                select(CustomerSubscription)
                .where(
                    CustomerSubscription.id == subscription_id,
                    CustomerSubscription.status.in_(
                        (
                            SubscriptionStatus.INCOMPLETE,
                            SubscriptionStatus.TRIALING,
                            SubscriptionStatus.ACTIVE,
                            SubscriptionStatus.PAST_DUE,
                        )
                    ),
                )
                .with_for_update()
            )
            if sub is None:
                raise ResourceNotFoundException("Active or live subscription was not found")
            stripe_sub_id = sub.stripe_subscription_id
            sub_user_id = sub.user_id

        cancel_res = None
        if stripe_sub_id:
            cancel_res = await self.gateway.cancel_subscription(
                stripe_subscription_id=stripe_sub_id, immediate=data.immediate
            )

        set_audit_actor(self.session, actor_id)
        async with self.session.begin():
            sub = await self.session.scalar(
                select(CustomerSubscription)
                .where(CustomerSubscription.id == subscription_id)
                .with_for_update()
            )
            if sub is None:
                raise ResourceNotFoundException("Subscription was not found")
            if cancel_res is not None:
                sub.cancel_at_period_end = cancel_res.cancel_at_period_end
            else:
                sub.cancel_at_period_end = not data.immediate
            if data.immediate or stripe_sub_id is None:
                sub.status = SubscriptionStatus.CANCELLED
                sub.cancelled_at = datetime.now(UTC)
            self.session.add(
                OutboxEvent(
                    aggregate_type="subscription",
                    aggregate_id=sub.id,
                    event_type="subscription.cancelled_by_admin",
                    payload={
                        "user_ids": [str(sub_user_id)],
                        "notification_type": "SUBSCRIPTION_CANCELLED",
                        "title": "Membership subscription cancelled",
                        "message": (
                            data.reason
                            or "Your membership subscription was cancelled by an administrator."
                        ),
                        "reference_id": str(sub.id),
                        "admin_channels": ["admin:payments"],
                    },
                )
            )
            await self.session.flush()
            await self.session.refresh(sub)
            return sub
