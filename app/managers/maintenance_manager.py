from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictException, ResourceNotFoundException
from app.models.booking_model import VehicleBlockType, VehicleTimeBlock
from app.models.maintenance_model import MaintenanceRecord, MaintenanceStatus
from app.repositories.maintenance_repository import MaintenanceRepository
from app.schemas.maintenance_schema import MaintenanceComplete, MaintenanceCreate, MaintenanceUpdate


class MaintenanceManager:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = MaintenanceRepository(session)

    async def list_records(
        self,
        *,
        page: int,
        page_size: int,
        vehicle_id: UUID | None,
        status: MaintenanceStatus | None,
        search: str | None = None,
    ) -> tuple[list[MaintenanceRecord], int]:
        return await self.repository.list_records(
            page=page,
            page_size=page_size,
            vehicle_id=vehicle_id,
            status=status,
            search=search,
        )

    async def create(self, data: MaintenanceCreate) -> MaintenanceRecord:
        try:
            async with self.session.begin():
                vehicle = await self.repository.get_active_vehicle(data.vehicle_id, lock=True)
                if vehicle is None:
                    raise ResourceNotFoundException("Vehicle was not found")
                record = MaintenanceRecord(
                    vehicle_id=vehicle.id,
                    maintenance_type=data.maintenance_type.strip(),
                    description=data.description.strip(),
                    scheduled_at=data.scheduled_at,
                    scheduled_end_at=data.scheduled_end_at,
                    service_provider=data.service_provider.strip()
                    if data.service_provider
                    else None,
                    status=MaintenanceStatus.SCHEDULED,
                )
                self.session.add(record)
                await self.session.flush()
                self.session.add(
                    VehicleTimeBlock(
                        vehicle_id=vehicle.id,
                        maintenance_id=record.id,
                        block_type=VehicleBlockType.MAINTENANCE,
                        start_datetime=record.scheduled_at,
                        end_datetime=record.scheduled_end_at,
                    )
                )
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException(
                "The vehicle already has a booking or maintenance block during this period"
            ) from error
        return record

    async def update(self, maintenance_id: UUID, data: MaintenanceUpdate) -> MaintenanceRecord:
        values = data.model_dump(exclude_unset=True)
        status = values.pop("status", None)
        try:
            async with self.session.begin():
                record = await self.repository.get_record(maintenance_id, lock=True)
                if record is None:
                    raise ResourceNotFoundException("Maintenance record was not found")
                if record.status in {MaintenanceStatus.COMPLETED, MaintenanceStatus.CANCELLED}:
                    raise ConflictException("Completed or cancelled maintenance cannot be changed")
                block = await self.repository.get_time_block(maintenance_id, lock=True)
                if block is None:
                    raise ConflictException("Maintenance time block is missing")
                if status is not None:
                    if status == MaintenanceStatus.IN_PROGRESS:
                        if record.status != MaintenanceStatus.SCHEDULED:
                            raise ConflictException("Only scheduled maintenance can be started")
                        record.status = MaintenanceStatus.IN_PROGRESS
                        record.started_at = datetime.now(UTC)
                    elif status == MaintenanceStatus.CANCELLED:
                        if record.status != MaintenanceStatus.SCHEDULED:
                            raise ConflictException("In-progress maintenance cannot be cancelled")
                        record.status = MaintenanceStatus.CANCELLED
                        block.is_active = False
                    else:
                        raise ConflictException("Use the complete endpoint to finish maintenance")
                if "scheduled_at" in values or "scheduled_end_at" in values:
                    if record.status != MaintenanceStatus.SCHEDULED:
                        raise ConflictException("Only scheduled maintenance can be rescheduled")
                    record.scheduled_at = values.pop("scheduled_at", record.scheduled_at)
                    record.scheduled_end_at = values.pop(
                        "scheduled_end_at", record.scheduled_end_at
                    )
                    if record.scheduled_at >= record.scheduled_end_at:
                        raise ConflictException("scheduled_end_at must be after scheduled_at")
                    block.start_datetime = record.scheduled_at
                    block.end_datetime = record.scheduled_end_at
                for field, value in values.items():
                    setattr(record, field, value.strip() if isinstance(value, str) else value)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException(
                "The vehicle already has a booking or maintenance block during this period"
            ) from error
        return record

    async def complete(self, maintenance_id: UUID, data: MaintenanceComplete) -> MaintenanceRecord:
        async with self.session.begin():
            record = await self.repository.get_record(maintenance_id, lock=True)
            if record is None:
                raise ResourceNotFoundException("Maintenance record was not found")
            if record.status not in {MaintenanceStatus.SCHEDULED, MaintenanceStatus.IN_PROGRESS}:
                raise ConflictException("Maintenance is already completed or cancelled")
            block = await self.repository.get_time_block(maintenance_id, lock=True)
            if block is None:
                raise ConflictException("Maintenance time block is missing")
            now = datetime.now(UTC)
            record.status = MaintenanceStatus.COMPLETED
            record.started_at = record.started_at or now
            record.completed_at = now
            if data.cost is not None:
                record.cost = data.cost
            block.is_active = False
            await self.session.flush()
        return record
