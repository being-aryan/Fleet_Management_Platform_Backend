from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import (
    AuthenticatedPrincipal,
    get_current_principal,
    require_any_permission,
    require_permission,
)
from app.database.session import get_db
from app.managers.fleet_asset_manager import DriverManager
from app.schemas.fleet_asset_schema import (
    DriverCreate,
    DriverPage,
    DriverResponse,
    DriverUpdate,
    DriverVerificationStatus,
    DriverVerificationUpdate,
)

router = APIRouter(prefix="/drivers", tags=["drivers"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CurrentPrincipal = Annotated[AuthenticatedPrincipal, Depends(get_current_principal)]
CanManageDrivers = Depends(require_permission("drivers:manage"))


@router.get("", response_model=DriverPage)
async def list_drivers(
    session: DatabaseSession,
    principal: CurrentPrincipal,
    search: Annotated[str | None, Query(max_length=120)] = None,
    branch_id: UUID | None = None,
    verification_status: DriverVerificationStatus | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> DriverPage:
    require_any_permission(principal, "drivers:read", "drivers:manage")
    drivers, total = await DriverManager(session).list_drivers(
        page=page,
        page_size=page_size,
        search=search,
        branch_id=branch_id,
        verification_status=verification_status,
    )
    return DriverPage(
        items=[DriverResponse.model_validate(driver) for driver in drivers],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{driver_id}", response_model=DriverResponse)
async def get_driver(
    driver_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> DriverResponse:
    require_any_permission(principal, "drivers:read", "drivers:manage")
    driver = await DriverManager(session).get(driver_id)
    return DriverResponse.model_validate(driver)


@router.post(
    "",
    response_model=DriverResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[CanManageDrivers],
)
async def create_driver(data: DriverCreate, session: DatabaseSession) -> DriverResponse:
    driver = await DriverManager(session).create(data)
    return DriverResponse.model_validate(driver)


@router.patch("/{driver_id}", response_model=DriverResponse, dependencies=[CanManageDrivers])
async def update_driver(
    driver_id: UUID, data: DriverUpdate, session: DatabaseSession
) -> DriverResponse:
    driver = await DriverManager(session).update(driver_id, data)
    return DriverResponse.model_validate(driver)


@router.patch(
    "/{driver_id}/verify",
    response_model=DriverResponse,
    dependencies=[CanManageDrivers],
)
async def verify_driver(
    driver_id: UUID, data: DriverVerificationUpdate, session: DatabaseSession
) -> DriverResponse:
    driver = await DriverManager(session).set_verification_status(
        driver_id, data.verification_status
    )
    return DriverResponse.model_validate(driver)


@router.delete(
    "/{driver_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[CanManageDrivers]
)
async def deactivate_driver(driver_id: UUID, session: DatabaseSession) -> Response:
    await DriverManager(session).deactivate(driver_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
