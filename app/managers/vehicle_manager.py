from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictException,
    InvalidRequestException,
    ResourceNotFoundException,
)
from app.core.vehicle_cache import invalidate_vehicle_search
from app.models.booking_model import Booking, BookingStatus, VehicleBlockType, VehicleTimeBlock
from app.models.fleet_model import (
    Branch,
    RentalMode,
    Vehicle,
    VehicleCategory,
    VehicleOperationalStatus,
)
from app.repositories.vehicle_repository import VehicleRepository
from app.schemas.vehicle_schema import (
    VehicleCategoryCreate,
    VehicleCategoryUpdate,
    VehicleCreate,
    VehicleTimeBlockCreate,
    VehicleUpdate,
)


class VehicleManager:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = VehicleRepository(session)

    async def list_categories(self, *, search: str | None = None) -> list[VehicleCategory]:
        return await self.repository.list_categories(search=search)

    async def create_category(self, data: VehicleCategoryCreate) -> VehicleCategory:
        try:
            async with self.session.begin():
                category = VehicleCategory(**data.model_dump())
                self.session.add(category)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException("A vehicle category with this name already exists") from error
        await invalidate_vehicle_search()
        return category

    async def update_category(
        self, category_id: UUID, data: VehicleCategoryUpdate
    ) -> VehicleCategory:
        try:
            async with self.session.begin():
                category = await self.session.scalar(
                    select(VehicleCategory)
                    .where(VehicleCategory.id == category_id)
                    .with_for_update()
                )
                if category is None:
                    raise ResourceNotFoundException("Vehicle category was not found")
                for field, value in data.model_dump(exclude_unset=True).items():
                    setattr(category, field, value)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException("A vehicle category with this name already exists") from error
        await invalidate_vehicle_search()
        return category

    async def deactivate_category(self, category_id: UUID) -> None:
        async with self.session.begin():
            category = await self.session.scalar(
                select(VehicleCategory).where(VehicleCategory.id == category_id).with_for_update()
            )
            if category is None:
                raise ResourceNotFoundException("Vehicle category was not found")
            active_vehicle_id = await self.session.scalar(
                select(Vehicle.id)
                .where(
                    Vehicle.category_id == category_id,
                    Vehicle.deleted_at.is_(None),
                    Vehicle.operational_status != VehicleOperationalStatus.INACTIVE,
                )
                .limit(1)
            )
            if active_vehicle_id is not None:
                raise ConflictException(
                    "Vehicle category cannot be deactivated while active vehicles use it"
                )
            category.is_active = False
        await invalidate_vehicle_search()

    async def list_vehicles(
        self,
        *,
        branch_id: UUID | None,
        category_id: UUID | None,
        operational_status: VehicleOperationalStatus | None,
        search: str | None,
        city: str | None = None,
        fuel_type: str | None = None,
        transmission: str | None = None,
        min_seats: int | None = None,
        max_price_per_day: Decimal | None = None,
        rental_type: RentalMode | None = None,
        available_from: datetime | None = None,
        available_to: datetime | None = None,
        page: int,
        page_size: int,
    ) -> tuple[list[Vehicle], int]:
        if (available_from is None) != (available_to is None):
            raise InvalidRequestException(
                "available_from and available_to must be supplied together"
            )
        if available_from is not None and available_to is not None:
            if available_from.tzinfo is None or available_to.tzinfo is None:
                raise InvalidRequestException("Availability window times must include a timezone")
            if available_from >= available_to:
                raise InvalidRequestException("available_to must be after available_from")
        return await self.repository.list_vehicles(
            branch_id=branch_id,
            category_id=category_id,
            operational_status=operational_status,
            search=search,
            city=city,
            fuel_type=fuel_type,
            transmission=transmission,
            min_seats=min_seats,
            max_price_per_day=max_price_per_day,
            rental_type=rental_type,
            available_from=available_from,
            available_to=available_to,
            page=page,
            page_size=page_size,
        )

    async def get_vehicle(self, vehicle_id: UUID) -> Vehicle:
        vehicle = await self.repository.get_vehicle(vehicle_id)
        if vehicle is None:
            raise ResourceNotFoundException("Vehicle was not found")
        return vehicle

    async def create_vehicle(self, data: VehicleCreate) -> Vehicle:
        try:
            async with self.session.begin():
                await self._require_active_parents(data.branch_id, data.category_id)
                vehicle = Vehicle(**data.model_dump())
                self.session.add(vehicle)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException(
                "A vehicle with this registration number or VIN already exists"
            ) from error
        await invalidate_vehicle_search()
        return vehicle

    async def update_vehicle(self, vehicle_id: UUID, data: VehicleUpdate) -> Vehicle:
        values = data.model_dump(exclude_unset=True)
        try:
            async with self.session.begin():
                vehicle = await self.session.scalar(
                    select(Vehicle)
                    .where(Vehicle.id == vehicle_id, Vehicle.deleted_at.is_(None))
                    .with_for_update()
                )
                if vehicle is None:
                    raise ResourceNotFoundException("Vehicle was not found")
                branch_id = values.get("branch_id", vehicle.branch_id)
                category_id = values.get("category_id", vehicle.category_id)
                if "branch_id" in values or "category_id" in values:
                    await self._require_active_parents(branch_id, category_id)
                if values.get("operational_status") == VehicleOperationalStatus.INACTIVE:
                    active_block = await self.session.scalar(
                        select(VehicleTimeBlock.id)
                        .where(
                            VehicleTimeBlock.vehicle_id == vehicle_id,
                            VehicleTimeBlock.is_active.is_(True),
                        )
                        .limit(1)
                    )
                    if active_block is not None:
                        raise ConflictException(
                            "Vehicle cannot be set INACTIVE while it has active bookings "
                            "or maintenance"
                        )
                if "branch_id" in values and values["branch_id"] != vehicle.branch_id:
                    open_booking = await self.session.scalar(
                        select(Booking.id)
                        .where(
                            Booking.vehicle_id == vehicle_id,
                            Booking.booking_status.in_(
                                [
                                    BookingStatus.PENDING,
                                    BookingStatus.CONFIRMED,
                                    BookingStatus.READY_FOR_PICKUP,
                                    BookingStatus.ACTIVE,
                                ]
                            ),
                        )
                        .limit(1)
                    )
                    if open_booking is not None:
                        raise ConflictException(
                            "Vehicle branch cannot be changed while open bookings exist"
                        )
                for field, value in values.items():
                    setattr(vehicle, field, value)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException(
                "A vehicle with this registration number or VIN already exists"
            ) from error
        await invalidate_vehicle_search()
        return vehicle

    async def deactivate_vehicle(self, vehicle_id: UUID) -> None:
        async with self.session.begin():
            vehicle = await self.session.scalar(
                select(Vehicle)
                .where(Vehicle.id == vehicle_id, Vehicle.deleted_at.is_(None))
                .with_for_update()
            )
            if vehicle is None:
                raise ResourceNotFoundException("Vehicle was not found")
            active_block_id = await self.session.scalar(
                select(VehicleTimeBlock.id)
                .where(
                    VehicleTimeBlock.vehicle_id == vehicle_id,
                    VehicleTimeBlock.is_active.is_(True),
                )
                .limit(1)
            )
            if active_block_id is not None:
                raise ConflictException(
                    "Vehicle cannot be deactivated while it has active bookings or maintenance"
                )
            vehicle.deleted_at = datetime.now(UTC)
            vehicle.operational_status = VehicleOperationalStatus.INACTIVE
        await invalidate_vehicle_search()

    async def list_time_blocks(
        self, vehicle_id: UUID, *, active_only: bool = True
    ) -> list[VehicleTimeBlock]:
        vehicle = await self.repository.get_vehicle(vehicle_id)
        if vehicle is None:
            raise ResourceNotFoundException("Vehicle was not found")
        query = select(VehicleTimeBlock).where(VehicleTimeBlock.vehicle_id == vehicle_id)
        if active_only:
            query = query.where(VehicleTimeBlock.is_active.is_(True))
        rows = await self.session.scalars(
            query.order_by(VehicleTimeBlock.start_datetime, VehicleTimeBlock.id)
        )
        return list(rows.all())

    async def create_admin_block(
        self, vehicle_id: UUID, data: VehicleTimeBlockCreate
    ) -> VehicleTimeBlock:
        try:
            async with self.session.begin():
                vehicle = await self.session.scalar(
                    select(Vehicle)
                    .where(Vehicle.id == vehicle_id, Vehicle.deleted_at.is_(None))
                    .with_for_update()
                )
                if vehicle is None:
                    raise ResourceNotFoundException("Vehicle was not found")
                block = VehicleTimeBlock(
                    vehicle_id=vehicle.id,
                    block_type=VehicleBlockType.ADMIN_BLOCK,
                    start_datetime=data.start_datetime,
                    end_datetime=data.end_datetime,
                    is_active=True,
                )
                self.session.add(block)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException(
                "The vehicle already has a booking, maintenance, or admin block during this period"
            ) from error
        return block

    async def release_admin_block(self, vehicle_id: UUID, block_id: UUID) -> None:
        async with self.session.begin():
            block = await self.session.scalar(
                select(VehicleTimeBlock)
                .where(
                    VehicleTimeBlock.id == block_id,
                    VehicleTimeBlock.vehicle_id == vehicle_id,
                )
                .with_for_update()
            )
            if block is None:
                raise ResourceNotFoundException("Vehicle time block was not found")
            if block.block_type != VehicleBlockType.ADMIN_BLOCK:
                raise ConflictException("Only admin blocks can be removed through this endpoint")
            block.is_active = False

    async def _require_active_parents(
        self, branch_id: UUID, category_id: UUID
    ) -> tuple[Branch, VehicleCategory]:
        branch = await self.repository.get_active_branch(branch_id)
        category = await self.repository.get_category(category_id)
        if branch is None:
            raise ResourceNotFoundException("Active branch was not found")
        if category is None:
            raise ResourceNotFoundException("Active vehicle category was not found")
        return branch, category
