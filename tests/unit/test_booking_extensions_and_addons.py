from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.core.exceptions import ConflictException, InvalidRequestException
from app.managers.booking_manager import BookingManager
from app.models.booking_model import (
    BookingPricingItem,
    BookingStatus,
    PricingItemType,
    RentalType,
    VehicleBlockType,
)


class AsyncTransaction:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> bool:
        return False


class ResultRows:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    def all(self) -> list[object]:
        return self.rows


def make_session(
    *, scalar_results: list[object], row_results: list[list[object]] | None = None
) -> Mock:
    session = Mock()
    session.begin.return_value = AsyncTransaction()
    session.scalar = AsyncMock(side_effect=scalar_results)
    session.scalars = AsyncMock(side_effect=[ResultRows(rows) for rows in row_results or []])
    session.add = Mock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()
    return session


async def test_extend_booking_updates_window_blocks_and_pricing() -> None:
    customer_id = uuid4()
    vehicle_id = uuid4()
    branch_id = uuid4()
    start = datetime.now(UTC) + timedelta(hours=2)
    old_end = start + timedelta(hours=4)
    new_end = old_end + timedelta(hours=3)
    booking = SimpleNamespace(
        id=uuid4(),
        booking_reference="VR-EXTEND01",
        customer_id=customer_id,
        vehicle_id=vehicle_id,
        dropoff_branch_id=branch_id,
        rental_type=RentalType.SELF_DRIVE,
        start_datetime=start,
        end_datetime=old_end,
        booking_status=BookingStatus.CONFIRMED,
        rental_amount=Decimal("800.00"),
        driver_fee_amount=Decimal("0.00"),
        tax_amount=Decimal("0.00"),
        total_amount=Decimal("5800.00"),
        pricing_snapshot={"total_amount": "5800.00"},
    )
    vehicle = SimpleNamespace(
        id=vehicle_id,
        price_per_hour=Decimal("200.00"),
        price_per_day=Decimal("3000.00"),
    )
    dropoff_branch = SimpleNamespace(id=branch_id, turnaround_buffer_minutes=60)
    block = SimpleNamespace(
        id=uuid4(),
        booking_id=booking.id,
        block_type=VehicleBlockType.BOOKING_CONFIRMED,
        start_datetime=start,
        end_datetime=old_end + timedelta(minutes=60),
        is_active=True,
    )
    driver_block = SimpleNamespace(
        id=uuid4(),
        driver_id=uuid4(),
        booking_id=booking.id,
        start_datetime=start,
        end_datetime=old_end,
        is_active=True,
    )
    session = make_session(
        scalar_results=[booking, vehicle, dropoff_branch, block, None, None],
        row_results=[[driver_block]],
    )
    manager = BookingManager(session)
    manager.settings = SimpleNamespace(
        booking_tax_rate=Decimal("0.18"),
        chauffeur_fee_per_hour=Decimal("0.00"),
    )

    updated = await manager.extend(
        booking_id=booking.id,
        customer_id=customer_id,
        actor_id=customer_id,
        new_end_datetime=new_end,
        reason="Need vehicle for 3 more hours",
    )

    assert updated.end_datetime == new_end
    assert block.end_datetime == new_end + timedelta(minutes=60)
    assert driver_block.end_datetime == new_end
    assert updated.rental_amount == Decimal("1400.00")
    assert updated.tax_amount == Decimal("108.00")
    assert updated.total_amount == Decimal("6508.00")
    added = [call.args[0] for call in session.add.call_args_list]
    assert any(
        isinstance(item, BookingPricingItem)
        and item.item_type == PricingItemType.EXTENSION
        and item.amount == Decimal("600.00")
        for item in added
    )


async def test_extend_booking_rejects_conflict_and_invalid_end_time() -> None:
    booking = SimpleNamespace(
        id=uuid4(),
        customer_id=uuid4(),
        vehicle_id=uuid4(),
        dropoff_branch_id=uuid4(),
        rental_type=RentalType.SELF_DRIVE,
        start_datetime=datetime.now(UTC) + timedelta(hours=1),
        end_datetime=datetime.now(UTC) + timedelta(hours=5),
        booking_status=BookingStatus.ACTIVE,
    )
    manager = BookingManager(make_session(scalar_results=[booking]))
    with pytest.raises(InvalidRequestException, match="new_end_datetime"):
        await manager.extend(
            booking_id=booking.id,
            customer_id=None,
            actor_id=uuid4(),
            new_end_datetime=booking.end_datetime,
        )

    vehicle = SimpleNamespace(id=booking.vehicle_id)
    branch = SimpleNamespace(id=booking.dropoff_branch_id, turnaround_buffer_minutes=30)
    block = SimpleNamespace(id=uuid4(), start_datetime=booking.start_datetime)
    conflict_manager = BookingManager(
        make_session(scalar_results=[booking, vehicle, branch, block, uuid4()])
    )
    with pytest.raises(ConflictException, match="unavailable for the extended"):
        await conflict_manager.extend(
            booking_id=booking.id,
            customer_id=None,
            actor_id=uuid4(),
            new_end_datetime=booking.end_datetime + timedelta(hours=2),
        )


async def test_return_vehicle_applies_late_return_fee() -> None:
    now = datetime.now(UTC)
    scheduled_end = now - timedelta(hours=2, minutes=10)
    booking = SimpleNamespace(
        id=uuid4(),
        booking_reference="VR-LATE01",
        customer_id=uuid4(),
        vehicle_id=uuid4(),
        booking_status=BookingStatus.ACTIVE,
        actual_return_at=None,
        end_datetime=scheduled_end,
        tax_amount=Decimal("0.00"),
        total_amount=Decimal("2000.00"),
    )
    vehicle = SimpleNamespace(
        id=booking.vehicle_id,
        odometer_reading=1000,
        price_per_hour=Decimal("200.00"),
        price_per_day=Decimal("3000.00"),
    )
    inspection = SimpleNamespace(id=uuid4(), odometer_reading=1120)
    block = SimpleNamespace(id=uuid4(), is_active=True)
    session = make_session(
        scalar_results=[booking, inspection, vehicle, block],
        row_results=[[], []],
    )
    manager = BookingManager(session)
    manager.settings = SimpleNamespace(
        booking_tax_rate=Decimal("0.10"),
        booking_late_fee_hourly_multiplier=Decimal("1.50"),
    )

    returned = await manager.return_vehicle(booking_id=booking.id, actor_id=uuid4())

    # 2h10m late => 3 billable late hours * 200 * 1.50 = 900.00 fee + 90.00 tax = 990.00
    assert returned.booking_status == BookingStatus.COMPLETED
    assert returned.tax_amount == Decimal("90.00")
    assert returned.total_amount == Decimal("2990.00")
    added = [call.args[0] for call in session.add.call_args_list]
    assert any(
        isinstance(item, BookingPricingItem)
        and item.item_type == PricingItemType.LATE_FEE
        and item.amount == Decimal("900.00")
        for item in added
    )
