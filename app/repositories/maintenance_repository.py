from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking_model import VehicleTimeBlock
from app.models.fleet_model import Vehicle
from app.models.maintenance_model import MaintenanceRecord, MaintenanceStatus


class MaintenanceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_records(
        self,
        *,
        page: int,
        page_size: int,
        vehicle_id: UUID | None,
        status: MaintenanceStatus | None,
        search: str | None = None,
    ) -> tuple[list[MaintenanceRecord], int]:
        conditions: list[ColumnElement[bool]] = []
        if vehicle_id is not None:
            conditions.append(MaintenanceRecord.vehicle_id == vehicle_id)
        if status is not None:
            conditions.append(MaintenanceRecord.status == status)
        query = select(MaintenanceRecord)
        count_query = select(func.count(MaintenanceRecord.id)).select_from(MaintenanceRecord)
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            query = query.join(Vehicle, Vehicle.id == MaintenanceRecord.vehicle_id)
            count_query = count_query.join(Vehicle, Vehicle.id == MaintenanceRecord.vehicle_id)
            conditions.append(
                or_(
                    MaintenanceRecord.maintenance_type.ilike(pattern),
                    MaintenanceRecord.description.ilike(pattern),
                    MaintenanceRecord.service_provider.ilike(pattern),
                    Vehicle.brand.ilike(pattern),
                    Vehicle.model.ilike(pattern),
                    Vehicle.registration_number.ilike(pattern),
                )
            )
        total = await self.session.scalar(count_query.where(*conditions))
        rows = await self.session.scalars(
            query.where(*conditions)
            .order_by(MaintenanceRecord.scheduled_at.desc(), MaintenanceRecord.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return list(rows.all()), int(total or 0)

    async def get_record(
        self, maintenance_id: UUID, *, lock: bool = False
    ) -> MaintenanceRecord | None:
        query = select(MaintenanceRecord).where(MaintenanceRecord.id == maintenance_id)
        if lock:
            query = query.with_for_update()
        return await self.session.scalar(query)

    async def get_active_vehicle(self, vehicle_id: UUID, *, lock: bool = False) -> Vehicle | None:
        query = select(Vehicle).where(
            Vehicle.id == vehicle_id,
            Vehicle.deleted_at.is_(None),
        )
        if lock:
            query = query.with_for_update()
        return await self.session.scalar(query)

    async def get_time_block(
        self, maintenance_id: UUID, *, lock: bool = False
    ) -> VehicleTimeBlock | None:
        query = select(VehicleTimeBlock).where(VehicleTimeBlock.maintenance_id == maintenance_id)
        if lock:
            query = query.with_for_update()
        return await self.session.scalar(query)
