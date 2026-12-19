from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictException, ResourceNotFoundException
from app.core.vehicle_cache import invalidate_vehicle_search
from app.models.booking_model import Booking, BookingStatus
from app.models.fleet_model import Branch, Driver, Vehicle, VehicleOperationalStatus
from app.repositories.branch_repository import BranchRepository
from app.schemas.branch_schema import BranchCreate, BranchUpdate


class BranchManager:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = BranchRepository(session)

    async def list_active(self, *, search: str | None = None) -> list[Branch]:
        return await self.repository.list_active(search=search)

    async def get_active(self, branch_id: UUID) -> Branch:
        branch = await self.repository.get_active(branch_id)
        if branch is None:
            raise ResourceNotFoundException("Branch was not found")
        return branch

    async def create(self, data: BranchCreate) -> Branch:
        async with self.session.begin():
            branch = Branch(**data.model_dump())
            self.session.add(branch)
            await self.session.flush()
        await invalidate_vehicle_search()
        return branch

    async def _ensure_deactivatable(self, branch_id: UUID) -> None:
        active_vehicle_id = await self.session.scalar(
            select(Vehicle.id)
            .where(
                Vehicle.branch_id == branch_id,
                Vehicle.deleted_at.is_(None),
                Vehicle.operational_status != VehicleOperationalStatus.INACTIVE,
            )
            .limit(1)
        )
        if active_vehicle_id is not None:
            raise ConflictException(
                "Branch cannot be deactivated while active vehicles belong to it"
            )
        active_driver_id = await self.session.scalar(
            select(Driver.id)
            .where(Driver.branch_id == branch_id, Driver.is_active.is_(True))
            .limit(1)
        )
        if active_driver_id is not None:
            raise ConflictException(
                "Branch cannot be deactivated while active drivers belong to it"
            )
        active_booking_id = await self.session.scalar(
            select(Booking.id)
            .where(
                or_(
                    Booking.pickup_branch_id == branch_id,
                    Booking.dropoff_branch_id == branch_id,
                ),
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
        if active_booking_id is not None:
            raise ConflictException(
                "Branch cannot be deactivated while active bookings reference it"
            )

    async def update(self, branch_id: UUID, data: BranchUpdate) -> Branch:
        values = data.model_dump(exclude_unset=True)
        async with self.session.begin():
            branch = await self.session.scalar(
                select(Branch).where(Branch.id == branch_id).with_for_update()
            )
            if branch is None:
                raise ResourceNotFoundException("Branch was not found")
            if values.get("is_active") is False and branch.is_active:
                await self._ensure_deactivatable(branch_id)
            for field, value in values.items():
                setattr(branch, field, value)
            await self.session.flush()
        await invalidate_vehicle_search()
        return branch

    async def deactivate(self, branch_id: UUID) -> None:
        async with self.session.begin():
            branch = await self.session.scalar(
                select(Branch).where(Branch.id == branch_id).with_for_update()
            )
            if branch is None:
                raise ResourceNotFoundException("Branch was not found")
            await self._ensure_deactivatable(branch_id)
            branch.is_active = False
        await invalidate_vehicle_search()
