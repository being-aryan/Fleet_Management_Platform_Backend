from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import require_permission
from app.database.session import get_db
from app.managers.maintenance_manager import MaintenanceManager
from app.models.maintenance_model import MaintenanceStatus
from app.schemas.maintenance_schema import (
    MaintenanceComplete,
    MaintenanceCreate,
    MaintenancePage,
    MaintenanceResponse,
    MaintenanceUpdate,
)

router = APIRouter(prefix="/maintenance", tags=["maintenance"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CanManageMaintenance = Depends(require_permission("maintenance:manage"))


@router.get("", response_model=MaintenancePage, dependencies=[CanManageMaintenance])
async def list_maintenance(
    session: DatabaseSession,
    vehicle_id: UUID | None = None,
    maintenance_status: Annotated[MaintenanceStatus | None, Query(alias="status")] = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> MaintenancePage:
    rows, total = await MaintenanceManager(session).list_records(
        page=page,
        page_size=page_size,
        vehicle_id=vehicle_id,
        status=maintenance_status,
        search=search,
    )
    return MaintenancePage(
        items=[MaintenanceResponse.model_validate(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post(
    "",
    response_model=MaintenanceResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[CanManageMaintenance],
)
async def create_maintenance(
    data: MaintenanceCreate,
    session: DatabaseSession,
) -> MaintenanceResponse:
    record = await MaintenanceManager(session).create(data)
    return MaintenanceResponse.model_validate(record)


@router.patch(
    "/{maintenance_id}",
    response_model=MaintenanceResponse,
    dependencies=[CanManageMaintenance],
)
async def update_maintenance(
    maintenance_id: UUID,
    data: MaintenanceUpdate,
    session: DatabaseSession,
) -> MaintenanceResponse:
    record = await MaintenanceManager(session).update(maintenance_id, data)
    return MaintenanceResponse.model_validate(record)


@router.post(
    "/{maintenance_id}/complete",
    response_model=MaintenanceResponse,
    dependencies=[CanManageMaintenance],
)
async def complete_maintenance(
    maintenance_id: UUID,
    data: MaintenanceComplete,
    session: DatabaseSession,
) -> MaintenanceResponse:
    record = await MaintenanceManager(session).complete(maintenance_id, data)
    return MaintenanceResponse.model_validate(record)
