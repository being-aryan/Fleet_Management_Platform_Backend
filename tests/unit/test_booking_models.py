from sqlalchemy import CheckConstraint, Numeric
from sqlalchemy.dialects.postgresql import JSONB, ExcludeConstraint

from app.database.base import Base
from app.models.booking_model import (
    Booking,
    BookingAddon,
    BookingPricingItem,
    BookingStatus,
    BookingStatusHistory,
    DriverAssignment,
    DriverTimeBlock,
    PaymentStatus,
    VehicleTimeBlock,
)


def test_booking_and_scheduling_models_are_registered() -> None:
    expected_tables = {
        "bookings",
        "booking_status_history",
        "booking_addons",
        "booking_pricing_items",
        "vehicle_time_blocks",
        "driver_assignments",
        "driver_time_blocks",
    }
    assert expected_tables.issubset(Base.metadata.tables)
    assert Booking.__tablename__ == "bookings"
    assert BookingStatusHistory.__tablename__ == "booking_status_history"
    assert BookingAddon.__tablename__ == "booking_addons"
    assert BookingPricingItem.__tablename__ == "booking_pricing_items"
    assert DriverAssignment.__tablename__ == "driver_assignments"


def test_booking_keeps_pricing_snapshot_and_fixed_precision_amounts() -> None:
    table = Base.metadata.tables["bookings"]
    assert isinstance(table.c.pricing_snapshot.type, JSONB)
    for column_name in (
        "rental_amount",
        "addons_amount",
        "driver_fee_amount",
        "discount_amount",
        "tax_amount",
        "security_deposit_amount",
        "total_amount",
    ):
        column_type = table.c[column_name].type
        assert isinstance(column_type, Numeric)
        assert (column_type.precision, column_type.scale) == (12, 2)


def test_booking_and_payment_statuses_are_independent() -> None:
    assert [status.value for status in BookingStatus] == [
        "PENDING",
        "CONFIRMED",
        "READY_FOR_PICKUP",
        "ACTIVE",
        "COMPLETED",
        "CANCELLED",
        "EXPIRED",
    ]
    assert [status.value for status in PaymentStatus] == [
        "UNPAID",
        "PARTIALLY_PAID",
        "PAID",
        "REFUND_PENDING",
        "PARTIALLY_REFUNDED",
        "REFUNDED",
        "FAILED",
    ]


def test_booking_foreign_keys_protect_financial_and_fleet_records() -> None:
    for table_name in ("bookings", "booking_addons", "booking_pricing_items"):
        table = Base.metadata.tables[table_name]
        assert all(foreign_key.ondelete == "RESTRICT" for foreign_key in table.foreign_keys)


def test_vehicle_and_driver_time_blocks_reject_overlaps() -> None:
    for model in (VehicleTimeBlock, DriverTimeBlock):
        table = model.__table__
        exclusions = [
            constraint
            for constraint in table.constraints
            if isinstance(constraint, ExcludeConstraint)
        ]
        assert len(exclusions) == 1
        assert str(exclusions[0].where) == "is_active IS TRUE"
        assert any(
            isinstance(constraint, CheckConstraint)
            and "start_datetime < end_datetime" in str(constraint.sqltext)
            for constraint in table.constraints
        )


def test_idempotency_and_active_driver_assignment_indexes_are_partial_unique() -> None:
    booking_indexes = {index.name: index for index in Booking.__table__.indexes}
    idempotency_index = booking_indexes["uq_bookings_customer_idempotency_key"]
    assert idempotency_index.unique is True
    assert str(idempotency_index.dialect_options["postgresql"]["where"]) == (
        "idempotency_key IS NOT NULL"
    )
    assignment_indexes = {index.name: index for index in DriverAssignment.__table__.indexes}
    active_index = assignment_indexes["uq_driver_assignments_one_active_per_booking"]
    assert active_index.unique is True
