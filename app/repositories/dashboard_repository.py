from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Date as SADate
from sqlalchemy import case, cast, distinct, exists, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.models.booking_model import (
    Booking,
    BookingStatus,
    PaymentStatus,
    VehicleTimeBlock,
)
from app.models.fleet_model import Branch, Vehicle, VehicleCategory, VehicleOperationalStatus
from app.models.identity_model import Role, User, UserRole
from app.models.maintenance_model import MaintenanceRecord, MaintenanceStatus


def end_of_day_exclusive(day: date) -> datetime:
    """Return an exclusive UTC upper bound covering ``day``, clamping ``date.max``."""
    if day >= date.max:
        return datetime.combine(date.max, time.max, tzinfo=UTC)
    return datetime.combine(day + timedelta(days=1), time.min, tzinfo=UTC)


class DashboardRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def overview(self, *, window_start: datetime, window_end: datetime) -> dict[str, Any]:
        blocked = exists(
            select(literal(1)).where(
                VehicleTimeBlock.vehicle_id == Vehicle.id,
                VehicleTimeBlock.is_active.is_(True),
                VehicleTimeBlock.start_datetime < window_end,
                VehicleTimeBlock.end_datetime > window_start,
            )
        )
        vehicle_counts = (
            await self.session.execute(
                select(
                    func.count(Vehicle.id).label("total"),
                    func.count(Vehicle.id)
                    .filter(
                        Vehicle.operational_status == VehicleOperationalStatus.AVAILABLE,
                        ~blocked,
                    )
                    .label("available"),
                ).where(Vehicle.deleted_at.is_(None))
            )
        ).one()
        active_customer_ids = (
            select(User.id)
            .join(UserRole, UserRole.user_id == User.id)
            .join(Role, Role.id == UserRole.role_id)
            .where(
                Role.name == "CUSTOMER",
                User.deleted_at.is_(None),
                User.is_active.is_(True),
                User.is_blocked.is_(False),
                User.is_email_verified.is_(True),
            )
        )
        active_customers = await self.session.scalar(
            select(func.count()).select_from(active_customer_ids.subquery())
        )
        booking_counts = (
            await self.session.execute(
                select(
                    func.count(Booking.id).label("total"),
                    func.count(Booking.id)
                    .filter(Booking.booking_status == BookingStatus.CANCELLED)
                    .label("cancelled"),
                    func.count(Booking.id)
                    .filter(
                        Booking.payment_status.in_(
                            [PaymentStatus.UNPAID, PaymentStatus.PARTIALLY_PAID]
                        ),
                        Booking.booking_status.notin_(
                            [BookingStatus.CANCELLED, BookingStatus.EXPIRED]
                        ),
                    )
                    .label("pending_payments"),
                    func.count(distinct(Booking.customer_id))
                    .filter(Booking.customer_id.in_(active_customer_ids))
                    .label("customers_with_booking"),
                )
            )
        ).one()
        rented = await self.session.scalar(
            select(func.count(distinct(Booking.vehicle_id))).where(
                Booking.booking_status == BookingStatus.ACTIVE
            )
        )
        customer_count = int(active_customers or 0)
        conversion = (
            Decimal(int(booking_counts.customers_with_booking) * 100) / Decimal(customer_count)
            if customer_count
            else Decimal("0.00")
        )
        return {
            "total_vehicles": int(vehicle_counts.total),
            "available_vehicles": int(vehicle_counts.available),
            "currently_rented_vehicles": int(rented or 0),
            "total_active_customers": customer_count,
            "total_bookings": int(booking_counts.total),
            "cancelled_bookings": int(booking_counts.cancelled),
            "pending_payments": int(booking_counts.pending_payments),
            "customer_booking_conversion_percent": conversion,
            "availability_window_start": window_start,
            "availability_window_end": window_end,
        }

    async def booking_status_breakdown(self) -> list[dict[str, Any]]:
        rows = await self.session.execute(
            select(Booking.booking_status, func.count(Booking.id))
            .group_by(Booking.booking_status)
            .order_by(Booking.booking_status)
        )
        return [{"status": status.value, "count": count} for status, count in rows]

    async def booking_trend(
        self,
        *,
        start_date: date,
        end_date: date,
        end_datetime: datetime | None = None,
    ) -> list[dict[str, Any]]:
        upper_bound = end_datetime or datetime.combine(end_date, time.min, tzinfo=UTC)
        rows = await self.session.execute(
            select(
                cast(func.timezone("UTC", Booking.created_at), SADate).label("day"),
                func.count(Booking.id),
            )
            .where(
                Booking.created_at >= datetime.combine(start_date, time.min, tzinfo=UTC),
                Booking.created_at < upper_bound,
            )
            .group_by("day")
            .order_by("day")
        )
        return [{"date": day, "bookings": count} for day, count in rows]

    async def vehicles(self) -> dict[str, Any]:
        total = await self.session.scalar(
            select(func.count(Vehicle.id)).where(Vehicle.deleted_at.is_(None))
        )
        status_rows = await self.session.execute(
            select(Vehicle.operational_status, func.count(Vehicle.id))
            .where(Vehicle.deleted_at.is_(None))
            .group_by(Vehicle.operational_status)
            .order_by(Vehicle.operational_status)
        )
        category_rows = await self.session.execute(
            select(VehicleCategory.id, VehicleCategory.name, func.count(Vehicle.id))
            .join(Vehicle, Vehicle.category_id == VehicleCategory.id)
            .where(Vehicle.deleted_at.is_(None))
            .group_by(VehicleCategory.id, VehicleCategory.name)
            .order_by(VehicleCategory.name)
        )
        return {
            "total_vehicles": int(total or 0),
            "status_breakdown": [
                {"status": status.value, "count": count} for status, count in status_rows
            ],
            "category_breakdown": [
                {"category_id": category_id, "category_name": name, "count": count}
                for category_id, name, count in category_rows
            ],
        }

    async def most_rented(
        self,
        *,
        page: int,
        page_size: int,
        start_date: date | None,
        end_date: date | None,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions: list[ColumnElement[bool]] = [
            Vehicle.deleted_at.is_(None),
            Booking.booking_status.notin_([BookingStatus.CANCELLED, BookingStatus.EXPIRED]),
        ]
        if start_date is not None:
            conditions.append(
                Booking.created_at >= datetime.combine(start_date, time.min, tzinfo=UTC)
            )
        if end_date is not None:
            conditions.append(Booking.created_at < end_of_day_exclusive(end_date))
        aggregate = (
            select(
                Vehicle.id.label("vehicle_id"),
                Vehicle.registration_number,
                Vehicle.brand,
                Vehicle.model,
                func.count(Booking.id).label("booking_count"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                Booking.payment_status.in_(
                                    [PaymentStatus.PAID, PaymentStatus.PARTIALLY_REFUNDED]
                                ),
                                Booking.total_amount - Booking.security_deposit_amount,
                            ),
                            else_=Decimal("0.00"),
                        )
                    ),
                    Decimal("0.00"),
                ).label("paid_booking_value_before_refunds"),
                Booking.currency,
            )
            .join(Booking, Booking.vehicle_id == Vehicle.id)
            .where(*conditions)
            .group_by(
                Vehicle.id,
                Vehicle.registration_number,
                Vehicle.brand,
                Vehicle.model,
                Booking.currency,
            )
        ).subquery()
        total = await self.session.scalar(select(func.count()).select_from(aggregate))
        rows = await self.session.execute(
            select(aggregate)
            .order_by(
                aggregate.c.booking_count.desc(),
                aggregate.c.paid_booking_value_before_refunds.desc(),
                aggregate.c.vehicle_id,
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return [dict(row._mapping) for row in rows], int(total or 0)

    async def revenue(
        self, *, start_date: date, end_date: date
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Decimal]:
        start_at = datetime.combine(start_date, time.min, tzinfo=UTC)
        end_at = end_of_day_exclusive(end_date)
        booking_conditions: list[ColumnElement[bool]] = [
            Booking.payment_status.in_([PaymentStatus.PAID, PaymentStatus.PARTIALLY_REFUNDED]),
            Booking.booking_status.notin_([BookingStatus.CANCELLED, BookingStatus.EXPIRED]),
            Booking.created_at >= start_at,
            Booking.created_at < end_at,
        ]
        booking_value = Booking.total_amount - Booking.security_deposit_amount
        summaries = await self.session.execute(
            select(
                Booking.currency,
                func.sum(booking_value).label("paid_booking_value_before_refunds"),
                func.avg(booking_value).label("average_paid_booking_value"),
            )
            .where(*booking_conditions)
            .group_by(Booking.currency)
            .order_by(Booking.currency)
        )
        monthly_rows = await self.session.execute(
            select(
                func.date_trunc("month", func.timezone("UTC", Booking.created_at)).label("month"),
                Booking.currency,
                func.sum(booking_value).label("paid_booking_value_before_refunds"),
            )
            .where(*booking_conditions)
            .group_by("month", Booking.currency)
            .order_by("month", Booking.currency)
        )
        expenses = await self.session.scalar(
            select(func.coalesce(func.sum(MaintenanceRecord.cost), Decimal("0.00"))).where(
                MaintenanceRecord.status == MaintenanceStatus.COMPLETED,
                MaintenanceRecord.completed_at >= start_at,
                MaintenanceRecord.completed_at < end_at,
                MaintenanceRecord.cost.is_not(None),
            )
        )
        return (
            [dict(row._mapping) for row in summaries],
            [dict(row._mapping) for row in monthly_rows],
            Decimal(expenses or 0),
        )

    async def city_distribution(
        self, *, start_date: date | None, end_date: date | None
    ) -> list[dict[str, Any]]:
        booking_conditions: list[ColumnElement[bool]] = [
            Booking.booking_status.notin_([BookingStatus.CANCELLED, BookingStatus.EXPIRED])
        ]
        if start_date is not None:
            booking_conditions.append(
                Booking.created_at >= datetime.combine(start_date, time.min, tzinfo=UTC)
            )
        if end_date is not None:
            booking_conditions.append(Booking.created_at < end_of_day_exclusive(end_date))
        vehicle_counts = (
            select(Branch.city, func.count(Vehicle.id).label("vehicle_count"))
            .join(Vehicle, Vehicle.branch_id == Branch.id)
            .where(Vehicle.deleted_at.is_(None))
            .group_by(Branch.city)
        ).subquery()
        booking_counts = (
            select(Branch.city, func.count(Booking.id).label("booking_count"))
            .join(Booking, Booking.pickup_branch_id == Branch.id)
            .where(*booking_conditions)
            .group_by(Branch.city)
        ).subquery()
        cities = select(Branch.city).distinct().subquery()
        rows = await self.session.execute(
            select(
                cities.c.city,
                func.coalesce(vehicle_counts.c.vehicle_count, 0),
                func.coalesce(booking_counts.c.booking_count, 0),
            )
            .outerjoin(vehicle_counts, vehicle_counts.c.city == cities.c.city)
            .outerjoin(booking_counts, booking_counts.c.city == cities.c.city)
            .order_by(cities.c.city)
        )
        return [
            {"city": city, "vehicle_count": vehicles, "booking_count": bookings}
            for city, vehicles, bookings in rows
        ]

    async def utilization(
        self, *, start_datetime: datetime, end_datetime: datetime
    ) -> list[dict[str, Any]]:
        duration_hours = Decimal(str((end_datetime - start_datetime).total_seconds())) / Decimal(
            "3600"
        )
        overlap_start = func.greatest(Booking.start_datetime, start_datetime)
        overlap_end = func.least(Booking.end_datetime, end_datetime)
        booking_hours = (
            select(
                Booking.vehicle_id,
                func.sum(func.extract("epoch", overlap_end - overlap_start) / 3600).label(
                    "booked_hours"
                ),
            )
            .where(
                Booking.booking_status.notin_([BookingStatus.CANCELLED, BookingStatus.EXPIRED]),
                Booking.start_datetime < end_datetime,
                Booking.end_datetime > start_datetime,
            )
            .group_by(Booking.vehicle_id)
        ).subquery()
        blocked_start = func.greatest(VehicleTimeBlock.start_datetime, start_datetime)
        blocked_end = func.least(VehicleTimeBlock.end_datetime, end_datetime)
        unavailable_hours = (
            select(
                VehicleTimeBlock.vehicle_id,
                func.sum(func.extract("epoch", blocked_end - blocked_start) / 3600).label(
                    "blocked_hours"
                ),
            )
            .where(
                VehicleTimeBlock.is_active.is_(True),
                VehicleTimeBlock.start_datetime < end_datetime,
                VehicleTimeBlock.end_datetime > start_datetime,
            )
            .group_by(VehicleTimeBlock.vehicle_id)
        ).subquery()
        rows = await self.session.execute(
            select(
                Branch.id.label("branch_id"),
                Branch.name.label("branch_name"),
                VehicleCategory.id.label("category_id"),
                VehicleCategory.name.label("category_name"),
                func.count(distinct(Vehicle.id)).label("vehicle_count"),
                func.coalesce(func.sum(booking_hours.c.booked_hours), 0).label("booked_hours"),
                func.count(distinct(Vehicle.id)) * duration_hours
                - func.coalesce(func.sum(unavailable_hours.c.blocked_hours), 0),
            )
            .join(Vehicle, Vehicle.branch_id == Branch.id)
            .join(VehicleCategory, VehicleCategory.id == Vehicle.category_id)
            .outerjoin(booking_hours, booking_hours.c.vehicle_id == Vehicle.id)
            .outerjoin(unavailable_hours, unavailable_hours.c.vehicle_id == Vehicle.id)
            .where(
                Vehicle.deleted_at.is_(None),
                Vehicle.operational_status == VehicleOperationalStatus.AVAILABLE,
            )
            .group_by(Branch.id, Branch.name, VehicleCategory.id, VehicleCategory.name)
            .order_by(Branch.name, VehicleCategory.name)
        )
        results: list[dict[str, Any]] = []
        for branch_id, branch_name, category_id, category_name, count, hours, available in rows:
            booked = Decimal(str(hours or 0))
            available_hours_value = max(Decimal("0"), Decimal(str(available or 0)))
            total_capacity = Decimal(str(count or 0)) * duration_hours
            utilization_percent = (
                booked * Decimal("100") / total_capacity if total_capacity else Decimal("0.00")
            )
            results.append(
                {
                    "branch_id": branch_id,
                    "branch_name": branch_name,
                    "category_id": category_id,
                    "category_name": category_name,
                    "vehicle_count": count,
                    "booked_hours": booked.quantize(Decimal("0.01")),
                    "available_fleet_hours": available_hours_value.quantize(Decimal("0.01")),
                    "utilization_percent": utilization_percent.quantize(Decimal("0.01")),
                }
            )
        return results
