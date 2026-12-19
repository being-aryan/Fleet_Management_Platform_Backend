from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.booking_model import Booking, DriverAssignment, DriverAssignmentStatus
from app.models.fleet_model import Driver, Vehicle
from app.models.inspection_model import InspectionPhoto, InspectionType, VehicleInspection


class InspectionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_booking(self, booking_id: UUID, *, lock: bool = False) -> Booking | None:
        query = select(Booking).where(Booking.id == booking_id)
        if lock:
            query = query.with_for_update()
        return await self.session.scalar(query)

    async def get_vehicle(self, vehicle_id: UUID, *, lock: bool = False) -> Vehicle | None:
        query = select(Vehicle).where(Vehicle.id == vehicle_id)
        if lock:
            query = query.with_for_update()
        return await self.session.scalar(query)

    async def get_pre_pickup_inspection(self, booking_id: UUID) -> VehicleInspection | None:
        return await self.session.scalar(
            select(VehicleInspection).where(
                VehicleInspection.booking_id == booking_id,
                VehicleInspection.inspection_type == InspectionType.PRE_PICKUP,
            )
        )

    async def get_driver_id(self, user_id: UUID) -> UUID | None:
        return await self.session.scalar(
            select(Driver.id).where(Driver.user_id == user_id, Driver.is_active.is_(True))
        )

    async def has_active_assignment(
        self, *, booking_id: UUID, driver_id: UUID, allow_released: bool = False
    ) -> bool:
        allowed_statuses = (
            (DriverAssignmentStatus.ASSIGNED, DriverAssignmentStatus.RELEASED)
            if allow_released
            else (DriverAssignmentStatus.ASSIGNED,)
        )
        assignment_id = await self.session.scalar(
            select(DriverAssignment.id).where(
                DriverAssignment.booking_id == booking_id,
                DriverAssignment.driver_id == driver_id,
                DriverAssignment.assignment_status.in_(allowed_statuses),
            )
        )
        return assignment_id is not None

    async def get_inspection(
        self,
        inspection_id: UUID,
        *,
        include_photos: bool = False,
        lock: bool = False,
    ) -> VehicleInspection | None:
        query = select(VehicleInspection).where(VehicleInspection.id == inspection_id)
        if include_photos:
            query = query.options(selectinload(VehicleInspection.photos))
        if lock:
            query = query.with_for_update()
        return await self.session.scalar(query)

    async def list_for_booking(self, booking_id: UUID) -> list[VehicleInspection]:
        rows = await self.session.scalars(
            select(VehicleInspection)
            .where(VehicleInspection.booking_id == booking_id)
            .order_by(VehicleInspection.created_at, VehicleInspection.id)
        )
        return list(rows.all())

    async def get_photo(self, *, inspection_id: UUID, photo_id: UUID) -> InspectionPhoto | None:
        return await self.session.scalar(
            select(InspectionPhoto).where(
                InspectionPhoto.inspection_id == inspection_id,
                InspectionPhoto.id == photo_id,
            )
        )
