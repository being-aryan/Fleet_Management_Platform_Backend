from __future__ import annotations

import enum
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, ExcludeConstraint
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class RentalType(enum.StrEnum):
    SELF_DRIVE = "SELF_DRIVE"
    CHAUFFEUR = "CHAUFFEUR"


class BookingStatus(enum.StrEnum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    READY_FOR_PICKUP = "READY_FOR_PICKUP"
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


class PaymentStatus(enum.StrEnum):
    UNPAID = "UNPAID"
    PARTIALLY_PAID = "PARTIALLY_PAID"
    PAID = "PAID"
    REFUND_PENDING = "REFUND_PENDING"
    PARTIALLY_REFUNDED = "PARTIALLY_REFUNDED"
    REFUNDED = "REFUNDED"
    FAILED = "FAILED"


class PricingItemType(enum.StrEnum):
    RENTAL = "RENTAL"
    ADDON = "ADDON"
    CHAUFFEUR = "CHAUFFEUR"
    DISCOUNT = "DISCOUNT"
    TAX = "TAX"
    DEPOSIT = "DEPOSIT"
    EXTENSION = "EXTENSION"
    LATE_FEE = "LATE_FEE"


class VehicleBlockType(enum.StrEnum):
    BOOKING_PENDING = "BOOKING_PENDING"
    BOOKING_CONFIRMED = "BOOKING_CONFIRMED"
    BOOKING_ACTIVE = "BOOKING_ACTIVE"
    MAINTENANCE = "MAINTENANCE"
    ADMIN_BLOCK = "ADMIN_BLOCK"


class DriverAssignmentStatus(enum.StrEnum):
    ASSIGNED = "ASSIGNED"
    RELEASED = "RELEASED"
    CANCELLED = "CANCELLED"


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("start_datetime < end_datetime", name="booking_window_valid"),
        CheckConstraint("rental_amount >= 0", name="rental_amount_nonnegative"),
        CheckConstraint("addons_amount >= 0", name="addons_amount_nonnegative"),
        CheckConstraint("driver_fee_amount >= 0", name="driver_fee_nonnegative"),
        CheckConstraint("discount_amount >= 0", name="discount_amount_nonnegative"),
        CheckConstraint("tax_amount >= 0", name="tax_amount_nonnegative"),
        CheckConstraint("security_deposit_amount >= 0", name="deposit_amount_nonnegative"),
        CheckConstraint("total_amount >= 0", name="total_amount_nonnegative"),
        Index("ix_bookings_customer_created_at", "customer_id", "created_at"),
        Index("ix_bookings_vehicle_window", "vehicle_id", "start_datetime", "end_datetime"),
        Index("ix_bookings_status_expires_at", "booking_status", "expires_at"),
        Index(
            "uq_bookings_customer_idempotency_key",
            "customer_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    booking_reference: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    customer_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    request_hash: Mapped[str | None] = mapped_column(String(64))
    payment_method_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("payment_methods.id", ondelete="RESTRICT")
    )
    vehicle_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("vehicles.id", ondelete="RESTRICT"), nullable=False
    )
    pickup_branch_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    dropoff_branch_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    rental_type: Mapped[RentalType] = mapped_column(
        Enum(
            RentalType,
            name="rental_type",
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
    )
    start_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actual_pickup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    actual_return_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="INR", server_default="INR"
    )
    rental_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    addons_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    driver_fee_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    security_deposit_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    pricing_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    booking_status: Mapped[BookingStatus] = mapped_column(
        Enum(
            BookingStatus,
            name="booking_status",
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=BookingStatus.PENDING,
        server_default=BookingStatus.PENDING.value,
    )
    payment_status: Mapped[PaymentStatus] = mapped_column(
        Enum(
            PaymentStatus,
            name="payment_status",
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=PaymentStatus.UNPAID,
        server_default=PaymentStatus.UNPAID.value,
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_reason: Mapped[str | None] = mapped_column(String(500))
    deposit_refunded_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    deposit_settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class BookingStatusHistory(Base):
    __tablename__ = "booking_status_history"
    __table_args__ = (
        Index("ix_booking_status_history_booking_created", "booking_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    booking_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("bookings.id", ondelete="RESTRICT"), nullable=False
    )
    old_status: Mapped[BookingStatus | None] = mapped_column(
        Enum(
            BookingStatus,
            name="booking_status",
            values_callable=lambda values: [item.value for item in values],
            create_type=False,
        )
    )
    new_status: Mapped[BookingStatus] = mapped_column(
        Enum(
            BookingStatus,
            name="booking_status",
            values_callable=lambda values: [item.value for item in values],
            create_type=False,
        ),
        nullable=False,
    )
    changed_by: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    reason: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class BookingAddon(Base):
    __tablename__ = "booking_addons"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("unit_price >= 0", name="unit_price_nonnegative"),
        CheckConstraint("total_price >= 0", name="total_price_nonnegative"),
        Index("ix_booking_addons_booking_id", "booking_id"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    booking_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("bookings.id", ondelete="RESTRICT"), nullable=False
    )
    addon_name: Mapped[str] = mapped_column(String(120), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    total_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)


class BookingPricingItem(Base):
    __tablename__ = "booking_pricing_items"
    __table_args__ = (
        CheckConstraint("amount >= 0", name="amount_nonnegative"),
        Index("ix_booking_pricing_items_booking_id", "booking_id"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    booking_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("bookings.id", ondelete="RESTRICT"), nullable=False
    )
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    item_type: Mapped[PricingItemType] = mapped_column(
        Enum(
            PricingItemType,
            name="booking_pricing_item_type",
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)


class VehicleTimeBlock(Base):
    __tablename__ = "vehicle_time_blocks"
    __table_args__ = (
        CheckConstraint("start_datetime < end_datetime", name="time_window_valid"),
        Index("ix_vehicle_time_blocks_booking_id", "booking_id"),
        Index("ix_vehicle_time_blocks_maintenance_id", "maintenance_id"),
        ExcludeConstraint(
            ("vehicle_id", "="),
            (text("tstzrange(start_datetime, end_datetime, '[)')"), "&&"),
            using="gist",
            where=text("is_active IS TRUE"),
            name="vehicle_time_blocks_no_overlap",
        ),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    vehicle_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("vehicles.id", ondelete="RESTRICT"), nullable=False
    )
    booking_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("bookings.id", ondelete="RESTRICT")
    )
    maintenance_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("maintenance_records.id", ondelete="RESTRICT"),
    )
    block_type: Mapped[VehicleBlockType] = mapped_column(
        Enum(
            VehicleBlockType,
            name="vehicle_block_type",
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
    )
    start_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DriverAssignment(Base):
    __tablename__ = "driver_assignments"
    __table_args__ = (
        CheckConstraint(
            "released_at IS NULL OR released_at >= assigned_at", name="assignment_dates_ordered"
        ),
        Index("ix_driver_assignments_booking_status", "booking_id", "assignment_status"),
        Index(
            "uq_driver_assignments_one_active_per_booking",
            "booking_id",
            unique=True,
            postgresql_where=text("assignment_status = 'ASSIGNED'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    booking_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("bookings.id", ondelete="RESTRICT"), nullable=False
    )
    driver_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("drivers.id", ondelete="RESTRICT"), nullable=False
    )
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    assignment_status: Mapped[DriverAssignmentStatus] = mapped_column(
        Enum(
            DriverAssignmentStatus,
            name="driver_assignment_status",
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=DriverAssignmentStatus.ASSIGNED,
        server_default=DriverAssignmentStatus.ASSIGNED.value,
    )


class DriverTimeBlock(Base):
    __tablename__ = "driver_time_blocks"
    __table_args__ = (
        CheckConstraint("start_datetime < end_datetime", name="time_window_valid"),
        Index("ix_driver_time_blocks_booking_id", "booking_id"),
        ExcludeConstraint(
            ("driver_id", "="),
            (text("tstzrange(start_datetime, end_datetime, '[)')"), "&&"),
            using="gist",
            where=text("is_active IS TRUE"),
            name="driver_time_blocks_no_overlap",
        ),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    driver_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("drivers.id", ondelete="RESTRICT"), nullable=False
    )
    booking_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("bookings.id", ondelete="RESTRICT"), nullable=False
    )
    block_type: Mapped[str] = mapped_column(String(40), nullable=False)
    start_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
