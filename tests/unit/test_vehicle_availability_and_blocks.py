from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ConflictException, InvalidRequestException
from app.managers.vehicle_manager import VehicleManager
from app.models.booking_model import VehicleBlockType
from app.models.fleet_model import RentalMode
from app.schemas.vehicle_schema import VehicleTimeBlockCreate


class AsyncTransaction:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> bool:
        return False


def make_session(
    *, scalar_results: list[object] | None = None, flush_error: Exception | None = None
) -> Mock:
    session = Mock()
    session.begin.return_value = AsyncTransaction()
    session.scalar = AsyncMock(side_effect=scalar_results or [])
    session.add = Mock()
    session.flush = AsyncMock(side_effect=flush_error)
    return session


async def test_list_vehicles_validates_availability_window() -> None:
    manager = VehicleManager(make_session())
    now = datetime.now(UTC)

    with pytest.raises(InvalidRequestException, match="supplied together"):
        await manager.list_vehicles(
            branch_id=None,
            category_id=None,
            operational_status=None,
            search=None,
            available_from=now,
            available_to=None,
            page=1,
            page_size=20,
        )

    with pytest.raises(InvalidRequestException, match="timezone"):
        await manager.list_vehicles(
            branch_id=None,
            category_id=None,
            operational_status=None,
            search=None,
            available_from=datetime(2027, 1, 1, 10, 0),
            available_to=datetime(2027, 1, 2, 10, 0),
            page=1,
            page_size=20,
        )

    with pytest.raises(InvalidRequestException, match="available_to"):
        await manager.list_vehicles(
            branch_id=None,
            category_id=None,
            operational_status=None,
            search=None,
            available_from=now + timedelta(days=2),
            available_to=now + timedelta(days=1),
            page=1,
            page_size=20,
        )


async def test_list_vehicles_forwards_extended_filters_to_repository() -> None:
    manager = VehicleManager(make_session())
    manager.repository = Mock()
    manager.repository.list_vehicles = AsyncMock(return_value=([], 0))
    window_start = datetime.now(UTC) + timedelta(days=1)
    window_end = window_start + timedelta(hours=6)

    items, total = await manager.list_vehicles(
        branch_id=None,
        category_id=None,
        operational_status=None,
        search="City",
        city="Bengaluru",
        fuel_type="Petrol",
        transmission="Automatic",
        min_seats=5,
        max_price_per_day=Decimal("3500.00"),
        rental_type=RentalMode.SELF_DRIVE,
        available_from=window_start,
        available_to=window_end,
        page=1,
        page_size=10,
    )
    assert items == []
    assert total == 0
    manager.repository.list_vehicles.assert_awaited_once_with(
        branch_id=None,
        category_id=None,
        operational_status=None,
        search="City",
        city="Bengaluru",
        fuel_type="Petrol",
        transmission="Automatic",
        min_seats=5,
        max_price_per_day=Decimal("3500.00"),
        rental_type=RentalMode.SELF_DRIVE,
        available_from=window_start,
        available_to=window_end,
        page=1,
        page_size=10,
    )


async def test_create_and_release_admin_block() -> None:
    vehicle_id = uuid4()
    vehicle = SimpleNamespace(id=vehicle_id)
    start = datetime.now(UTC) + timedelta(days=1)
    end = start + timedelta(hours=8)
    session = make_session(scalar_results=[vehicle])
    manager = VehicleManager(session)

    block = await manager.create_admin_block(
        vehicle_id,
        VehicleTimeBlockCreate(start_datetime=start, end_datetime=end),
    )
    assert block.vehicle_id == vehicle_id
    assert block.block_type == VehicleBlockType.ADMIN_BLOCK
    assert block.is_active is True

    conflict_session = make_session(
        scalar_results=[vehicle],
        flush_error=IntegrityError("INSERT", {}, Exception("exclusion violation")),
    )
    with pytest.raises(ConflictException, match="already has a booking"):
        await VehicleManager(conflict_session).create_admin_block(
            vehicle_id,
            VehicleTimeBlockCreate(start_datetime=start, end_datetime=end),
        )

    booking_block = SimpleNamespace(
        id=uuid4(),
        vehicle_id=vehicle_id,
        block_type=VehicleBlockType.BOOKING_CONFIRMED,
        is_active=True,
    )
    admin_block = SimpleNamespace(
        id=uuid4(),
        vehicle_id=vehicle_id,
        block_type=VehicleBlockType.ADMIN_BLOCK,
        is_active=True,
    )
    release_manager = VehicleManager(make_session(scalar_results=[booking_block, admin_block]))
    with pytest.raises(ConflictException, match="Only admin blocks"):
        await release_manager.release_admin_block(vehicle_id, booking_block.id)
    await release_manager.release_admin_block(vehicle_id, admin_block.id)
    assert admin_block.is_active is False
