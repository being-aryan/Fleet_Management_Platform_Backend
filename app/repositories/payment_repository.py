from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking_model import Booking
from app.models.identity_model import User
from app.models.inspection_model import InspectionType, VehicleInspection
from app.models.payment_model import (
    CustomerSubscription,
    PaymentTransaction,
    PaymentTransactionStatus,
    PaymentType,
    SubscriptionPlan,
    SubscriptionStatus,
)


class PaymentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_active_subscription_with_plan(
        self, customer_id: UUID
    ) -> tuple[CustomerSubscription, SubscriptionPlan] | None:
        now = datetime.now(UTC)
        row = (
            await self.session.execute(
                select(CustomerSubscription, SubscriptionPlan)
                .join(SubscriptionPlan, SubscriptionPlan.id == CustomerSubscription.plan_id)
                .where(
                    CustomerSubscription.user_id == customer_id,
                    CustomerSubscription.status == SubscriptionStatus.ACTIVE,
                    SubscriptionPlan.is_active.is_(True),
                    or_(
                        CustomerSubscription.current_period_end.is_(None),
                        CustomerSubscription.current_period_end > now,
                    ),
                )
                .limit(1)
            )
        ).first()
        if row is None:
            return None
        return row[0], row[1]

    async def get_transaction_by_id(
        self, transaction_id: UUID, *, user_id: UUID | None = None, lock: bool = False
    ) -> PaymentTransaction | None:
        conditions: list[ColumnElement[bool]] = [PaymentTransaction.id == transaction_id]
        if user_id is not None:
            conditions.append(PaymentTransaction.user_id == user_id)
        stmt = select(PaymentTransaction).where(*conditions)
        if lock:
            stmt = stmt.with_for_update()
        return await self.session.scalar(stmt)

    async def get_transaction_by_idempotency(
        self, *, user_id: UUID, idempotency_key: str
    ) -> PaymentTransaction | None:
        return await self.session.scalar(
            select(PaymentTransaction).where(
                PaymentTransaction.user_id == user_id,
                PaymentTransaction.idempotency_key == idempotency_key,
            )
        )

    async def get_transaction_by_checkout_session(
        self, session_id: str, *, lock: bool = False
    ) -> PaymentTransaction | None:
        stmt = select(PaymentTransaction).where(
            PaymentTransaction.stripe_checkout_session_id == session_id
        )
        if lock:
            stmt = stmt.with_for_update()
        return await self.session.scalar(stmt)

    async def get_transaction_by_payment_intent(
        self, payment_intent_id: str, *, lock: bool = False
    ) -> PaymentTransaction | None:
        stmt = (
            select(PaymentTransaction)
            .where(PaymentTransaction.stripe_payment_intent_id == payment_intent_id)
            .order_by(PaymentTransaction.created_at.desc())
            .limit(1)
        )
        if lock:
            stmt = stmt.with_for_update()
        return await self.session.scalar(stmt)

    async def get_net_settled_for_booking(self, booking_id: UUID) -> Decimal:
        settled_statuses = (
            PaymentTransactionStatus.SUCCEEDED,
            PaymentTransactionStatus.PARTIALLY_REFUNDED,
            PaymentTransactionStatus.REFUNDED,
        )
        row = (
            await self.session.execute(
                select(
                    func.coalesce(func.sum(PaymentTransaction.amount), 0),
                    func.coalesce(func.sum(PaymentTransaction.refunded_amount), 0),
                ).where(
                    PaymentTransaction.booking_id == booking_id,
                    PaymentTransaction.status.in_(settled_statuses),
                )
            )
        ).one()
        paid_total = Decimal(str(row[0] or 0))
        refunded_total = Decimal(str(row[1] or 0))
        return paid_total - refunded_total

    async def list_refundable_for_booking(self, booking_id: UUID) -> list[PaymentTransaction]:
        rows = await self.session.scalars(
            select(PaymentTransaction)
            .where(
                PaymentTransaction.booking_id == booking_id,
                PaymentTransaction.status.in_(
                    (
                        PaymentTransactionStatus.SUCCEEDED,
                        PaymentTransactionStatus.PARTIALLY_REFUNDED,
                    )
                ),
            )
            .order_by(PaymentTransaction.created_at)
            .with_for_update()
        )
        return list(rows.all())

    async def list_open_pending_for_booking(
        self, booking_id: UUID, *, lock: bool = False
    ) -> list[PaymentTransaction]:
        stmt = (
            select(PaymentTransaction)
            .where(
                PaymentTransaction.booking_id == booking_id,
                PaymentTransaction.status == PaymentTransactionStatus.PENDING,
            )
            .order_by(PaymentTransaction.created_at.desc())
        )
        if lock:
            stmt = stmt.with_for_update()
        return list((await self.session.scalars(stmt)).all())

    async def get_post_return_damage_fee(self, booking_id: UUID) -> Decimal:
        fee = await self.session.scalar(
            select(VehicleInspection.damage_fee).where(
                VehicleInspection.booking_id == booking_id,
                VehicleInspection.inspection_type == InspectionType.POST_RETURN,
            )
        )
        return Decimal(str(fee or Decimal("0.00")))

    async def list_anomalies(
        self, *, include_resolved: bool = False, offset: int, limit: int
    ) -> tuple[list[PaymentTransaction], int]:
        conditions: list[ColumnElement[bool]] = []
        if not include_resolved:
            conditions.append(PaymentTransaction.is_anomaly.is_(True))
        else:
            conditions.append(
                or_(
                    PaymentTransaction.is_anomaly.is_(True),
                    PaymentTransaction.anomaly_reason.is_not(None),
                )
            )
        rows = list(
            (
                await self.session.scalars(
                    select(PaymentTransaction)
                    .where(*conditions)
                    .order_by(PaymentTransaction.created_at.desc(), PaymentTransaction.id)
                    .offset(offset)
                    .limit(limit)
                )
            ).all()
        )
        total = int(
            await self.session.scalar(
                select(func.count(PaymentTransaction.id))
                .select_from(PaymentTransaction)
                .where(*conditions)
            )
            or 0
        )
        return rows, total

    async def list_transactions(
        self,
        *,
        user_id: UUID | None,
        search: str | None,
        status: PaymentTransactionStatus | None,
        payment_type: PaymentType | None,
        offset: int,
        limit: int,
    ) -> tuple[list[PaymentTransaction], int]:
        conditions: list[ColumnElement[bool]] = []
        if user_id is not None:
            conditions.append(PaymentTransaction.user_id == user_id)
        if status is not None:
            conditions.append(PaymentTransaction.status == status)
        if payment_type is not None:
            conditions.append(PaymentTransaction.payment_type == payment_type)
        stmt = select(PaymentTransaction)
        count_stmt = select(func.count(PaymentTransaction.id)).select_from(PaymentTransaction)
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            stmt = stmt.outerjoin(Booking, Booking.id == PaymentTransaction.booking_id).join(
                User, User.id == PaymentTransaction.user_id
            )
            count_stmt = count_stmt.outerjoin(
                Booking, Booking.id == PaymentTransaction.booking_id
            ).join(User, User.id == PaymentTransaction.user_id)
            conditions.append(
                or_(
                    PaymentTransaction.stripe_checkout_session_id.ilike(pattern),
                    PaymentTransaction.stripe_payment_intent_id.ilike(pattern),
                    PaymentTransaction.stripe_invoice_id.ilike(pattern),
                    Booking.booking_reference.ilike(pattern),
                    User.email.ilike(pattern),
                )
            )
        rows = list(
            (
                await self.session.scalars(
                    stmt.where(*conditions)
                    .order_by(PaymentTransaction.created_at.desc(), PaymentTransaction.id)
                    .offset(offset)
                    .limit(limit)
                )
            ).all()
        )
        total = int(await self.session.scalar(count_stmt.where(*conditions)) or 0)
        return rows, total

    async def list_plans(self, *, active_only: bool, search: str | None) -> list[SubscriptionPlan]:
        conditions: list[ColumnElement[bool]] = []
        if active_only:
            conditions.append(SubscriptionPlan.is_active.is_(True))
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    SubscriptionPlan.code.ilike(pattern),
                    SubscriptionPlan.name.ilike(pattern),
                    SubscriptionPlan.description.ilike(pattern),
                )
            )
        rows = await self.session.scalars(
            select(SubscriptionPlan)
            .where(*conditions)
            .order_by(SubscriptionPlan.price_amount, SubscriptionPlan.code)
        )
        return list(rows.all())

    async def list_subscriptions(
        self,
        *,
        user_id: UUID | None,
        status: SubscriptionStatus | None,
        search: str | None,
        offset: int,
        limit: int,
    ) -> tuple[list[CustomerSubscription], int]:
        conditions: list[ColumnElement[bool]] = []
        if user_id is not None:
            conditions.append(CustomerSubscription.user_id == user_id)
        if status is not None:
            conditions.append(CustomerSubscription.status == status)
        stmt = select(CustomerSubscription)
        count_stmt = select(func.count(CustomerSubscription.id)).select_from(CustomerSubscription)
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            stmt = stmt.join(User, User.id == CustomerSubscription.user_id).join(
                SubscriptionPlan, SubscriptionPlan.id == CustomerSubscription.plan_id
            )
            count_stmt = count_stmt.join(User, User.id == CustomerSubscription.user_id).join(
                SubscriptionPlan, SubscriptionPlan.id == CustomerSubscription.plan_id
            )
            conditions.append(
                or_(
                    User.email.ilike(pattern),
                    User.first_name.ilike(pattern),
                    User.last_name.ilike(pattern),
                    SubscriptionPlan.code.ilike(pattern),
                    SubscriptionPlan.name.ilike(pattern),
                    CustomerSubscription.stripe_subscription_id.ilike(pattern),
                )
            )
        rows = list(
            (
                await self.session.scalars(
                    stmt.where(*conditions)
                    .order_by(CustomerSubscription.created_at.desc(), CustomerSubscription.id)
                    .offset(offset)
                    .limit(limit)
                )
            ).all()
        )
        total = int(await self.session.scalar(count_stmt.where(*conditions)) or 0)
        return rows, total
