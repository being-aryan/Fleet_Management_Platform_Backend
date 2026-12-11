from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.core.exceptions import ConflictException
from app.managers.booking_manager import BookingManager
from app.models.booking_model import (
    BookingStatus,
    DriverAssignmentStatus,
    RentalType,
    VehicleBlockType,
)
from app.models.inspection_model import InspectionType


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


@pytest.mark.asyncio
async def test_pickup_requires_inspection_and_moves_booking_to_active() -> None:
    booking = SimpleNamespace(
        id=uuid4(),
        booking_status=BookingStatus.READY_FOR_PICKUP,
        rental_type=RentalType.CHAUFFEUR,
        customer_id=uuid4(),
        booking_reference="VR-TEST",
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    block = SimpleNamespace(block_type=VehicleBlockType.BOOKING_PENDING, is_active=True)
    manager = BookingManager(make_session(scalar_results=[booking, uuid4(), uuid4(), block]))

    result = await manager.pickup(booking_id=booking.id, actor_id=uuid4())

    assert result.booking_status == BookingStatus.ACTIVE
    assert result.actual_pickup_at is not None
    assert result.expires_at is None
    assert block.block_type == VehicleBlockType.BOOKING_ACTIVE


@pytest.mark.asyncio
async def test_pickup_rejects_missing_pre_pickup_inspection() -> None:
    booking = SimpleNamespace(
        id=uuid4(),
        booking_status=BookingStatus.CONFIRMED,
        rental_type=RentalType.CHAUFFEUR,
        customer_id=uuid4(),
    )
    manager = BookingManager(make_session(scalar_results=[booking, uuid4(), None]))

    with pytest.raises(ConflictException, match="pre-pickup inspection"):
        await manager.pickup(booking_id=booking.id, actor_id=uuid4())


@pytest.mark.asyncio
async def test_return_requires_inspection_and_releases_booking_blocks() -> None:
    booking = SimpleNamespace(
        id=uuid4(),
        vehicle_id=uuid4(),
        booking_status=BookingStatus.ACTIVE,
        customer_id=uuid4(),
        booking_reference="VR-TEST",
    )
    inspection = SimpleNamespace(
        odometer_reading=12_500,
        inspection_type=InspectionType.POST_RETURN,
    )
    vehicle = SimpleNamespace(odometer_reading=12_000)
    block = SimpleNamespace(is_active=True)
    assignment = SimpleNamespace(
        assignment_status=DriverAssignmentStatus.ASSIGNED,
        released_at=None,
    )
    manager = BookingManager(
        make_session(
            scalar_results=[booking, inspection, vehicle, block],
            row_results=[[], [assignment]],
        )
    )

    result = await manager.return_vehicle(booking_id=booking.id, actor_id=uuid4())

    assert result.booking_status == BookingStatus.COMPLETED
    assert result.actual_return_at is not None
    assert block.is_active is False
    assert vehicle.odometer_reading == 12_500
    assert assignment.assignment_status == DriverAssignmentStatus.RELEASED
    assert assignment.released_at is not None


@pytest.mark.asyncio
async def test_return_rejects_missing_post_return_inspection() -> None:
    booking = SimpleNamespace(id=uuid4(), booking_status=BookingStatus.ACTIVE)
    manager = BookingManager(make_session(scalar_results=[booking, None]))

    with pytest.raises(ConflictException, match="post-return inspection"):
        await manager.return_vehicle(booking_id=booking.id, actor_id=uuid4())


@pytest.mark.asyncio
async def test_cancel_refreshes_booking_after_flush() -> None:
    booking = SimpleNamespace(
        id=uuid4(),
        booking_status=BookingStatus.PENDING,
        customer_id=uuid4(),
        booking_reference="VR-CANCEL",
        cancelled_at=None,
        cancellation_reason=None,
    )
    session = make_session(scalar_results=[booking], row_results=[[], [], []])
    manager = BookingManager(session)

    result = await manager.cancel(
        booking_id=booking.id,
        customer_id=booking.customer_id,
        actor_id=booking.customer_id,
        reason="Test cancel",
    )

    assert result.booking_status == BookingStatus.CANCELLED
    assert result.cancellation_reason == "Test cancel"
    session.refresh.assert_awaited_once_with(booking)
