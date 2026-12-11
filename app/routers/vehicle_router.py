from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import AuthenticatedPrincipal, require_permission
from app.core.file_uploads import enforce_upload_rate_limit, read_limited_body
from app.core.file_validation import InvalidFileException, sanitize_image, validate_pdf
from app.database.session import get_db
from app.integrations.storage import create_object_storage
from app.managers.fleet_asset_manager import FleetAssetManager
from app.managers.vehicle_manager import VehicleManager
from app.models.fleet_model import RentalMode, VehicleOperationalStatus
from app.schemas.fleet_asset_schema import (
    VehicleDocumentResponse,
    VehicleDocumentStatusUpdate,
    VehicleImageResponse,
    VehicleRentalOptionReplace,
    VehicleRentalOptionResponse,
)
from app.schemas.vehicle_schema import (
    VehicleCategoryCreate,
    VehicleCategoryResponse,
    VehicleCategoryUpdate,
    VehicleCreate,
    VehiclePage,
    VehicleResponse,
    VehicleTimeBlockCreate,
    VehicleTimeBlockResponse,
    VehicleUpdate,
)

router = APIRouter(prefix="/vehicles", tags=["vehicles"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CanManageVehicles = Depends(require_permission("vehicles:manage"))


@router.get("/categories", response_model=list[VehicleCategoryResponse])
async def list_categories(
    session: DatabaseSession,
    search: Annotated[str | None, Query(max_length=100)] = None,
) -> list[VehicleCategoryResponse]:
    categories = await VehicleManager(session).list_categories(search=search)
    return [VehicleCategoryResponse.model_validate(category) for category in categories]


@router.post(
    "/categories",
    response_model=VehicleCategoryResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[CanManageVehicles],
)
async def create_category(
    data: VehicleCategoryCreate, session: DatabaseSession
) -> VehicleCategoryResponse:
    category = await VehicleManager(session).create_category(data)
    return VehicleCategoryResponse.model_validate(category)


@router.patch(
    "/categories/{category_id}",
    response_model=VehicleCategoryResponse,
    dependencies=[CanManageVehicles],
)
async def update_category(
    category_id: UUID, data: VehicleCategoryUpdate, session: DatabaseSession
) -> VehicleCategoryResponse:
    category = await VehicleManager(session).update_category(category_id, data)
    return VehicleCategoryResponse.model_validate(category)


@router.delete(
    "/categories/{category_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[CanManageVehicles],
)
async def delete_category(category_id: UUID, session: DatabaseSession) -> Response:
    await VehicleManager(session).deactivate_category(category_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("", response_model=VehiclePage)
async def list_vehicles(
    session: DatabaseSession,
    branch_id: UUID | None = None,
    category_id: UUID | None = None,
    operational_status: VehicleOperationalStatus | None = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    city: Annotated[str | None, Query(max_length=120)] = None,
    fuel_type: Annotated[str | None, Query(max_length=40)] = None,
    transmission: Annotated[str | None, Query(max_length=40)] = None,
    min_seats: Annotated[int | None, Query(ge=1, le=100)] = None,
    max_price_per_day: Annotated[Decimal | None, Query(ge=0)] = None,
    rental_type: RentalMode | None = None,
    available_from: datetime | None = None,
    available_to: datetime | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> VehiclePage:
    vehicles, total = await VehicleManager(session).list_vehicles(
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
    return VehiclePage(
        items=[VehicleResponse.model_validate(vehicle) for vehicle in vehicles],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{vehicle_id}", response_model=VehicleResponse)
async def get_vehicle(vehicle_id: UUID, session: DatabaseSession) -> VehicleResponse:
    vehicle = await VehicleManager(session).get_vehicle(vehicle_id)
    return VehicleResponse.model_validate(vehicle)


@router.post(
    "",
    response_model=VehicleResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[CanManageVehicles],
)
async def create_vehicle(data: VehicleCreate, session: DatabaseSession) -> VehicleResponse:
    vehicle = await VehicleManager(session).create_vehicle(data)
    return VehicleResponse.model_validate(vehicle)


@router.patch("/{vehicle_id}", response_model=VehicleResponse, dependencies=[CanManageVehicles])
async def update_vehicle(
    vehicle_id: UUID, data: VehicleUpdate, session: DatabaseSession
) -> VehicleResponse:
    vehicle = await VehicleManager(session).update_vehicle(vehicle_id, data)
    return VehicleResponse.model_validate(vehicle)


@router.delete(
    "/{vehicle_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[CanManageVehicles],
)
async def delete_vehicle(vehicle_id: UUID, session: DatabaseSession) -> Response:
    await VehicleManager(session).deactivate_vehicle(vehicle_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{vehicle_id}/blocks",
    response_model=list[VehicleTimeBlockResponse],
    dependencies=[CanManageVehicles],
)
async def list_vehicle_blocks(
    vehicle_id: UUID,
    session: DatabaseSession,
    active_only: bool = True,
) -> list[VehicleTimeBlockResponse]:
    blocks = await VehicleManager(session).list_time_blocks(vehicle_id, active_only=active_only)
    return [VehicleTimeBlockResponse.model_validate(block) for block in blocks]


@router.post(
    "/{vehicle_id}/blocks",
    response_model=VehicleTimeBlockResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[CanManageVehicles],
)
async def create_vehicle_block(
    vehicle_id: UUID,
    data: VehicleTimeBlockCreate,
    session: DatabaseSession,
) -> VehicleTimeBlockResponse:
    block = await VehicleManager(session).create_admin_block(vehicle_id, data)
    return VehicleTimeBlockResponse.model_validate(block)


@router.delete(
    "/{vehicle_id}/blocks/{block_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[CanManageVehicles],
)
async def delete_vehicle_block(
    vehicle_id: UUID,
    block_id: UUID,
    session: DatabaseSession,
) -> Response:
    await VehicleManager(session).release_admin_block(vehicle_id, block_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put(
    "/{vehicle_id}/rental-options",
    response_model=list[VehicleRentalOptionResponse],
    dependencies=[CanManageVehicles],
)
async def replace_rental_options(
    vehicle_id: UUID, data: VehicleRentalOptionReplace, session: DatabaseSession
) -> list[VehicleRentalOptionResponse]:
    options = await FleetAssetManager(session).replace_rental_modes(
        vehicle_id=vehicle_id, modes=data.modes
    )
    return [VehicleRentalOptionResponse.model_validate(option) for option in options]


@router.post(
    "/{vehicle_id}/images",
    response_model=VehicleImageResponse,
    status_code=status.HTTP_201_CREATED,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
                "image/png": {"schema": {"type": "string", "format": "binary"}},
            },
        }
    },
)
async def upload_vehicle_image(
    vehicle_id: UUID,
    request: Request,
    session: DatabaseSession,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_permission("vehicles:manage"))],
    is_primary: bool = False,
    display_order: Annotated[int, Query(ge=0, le=1000)] = 0,
) -> VehicleImageResponse:
    await enforce_upload_rate_limit(request, user_id=principal.user_id)
    content_type = request.headers.get("content-type", "").split(";", maxsplit=1)[0].lower()
    content, suffix = sanitize_image(await read_limited_body(request), content_type=content_type)
    image_id = uuid4()
    storage_key = f"vehicles/{vehicle_id}/images/{image_id.hex}{suffix}"
    storage = create_object_storage()
    await storage.save(key=storage_key, content=content, content_type=content_type)
    try:
        image = await FleetAssetManager(session).add_image(
            vehicle_id=vehicle_id,
            image_id=image_id,
            storage_key=storage_key,
            content_url=f"/api/v1/vehicles/{vehicle_id}/images/{image_id}/content",
            is_primary=is_primary,
            display_order=display_order,
        )
    except Exception:
        await storage.delete(key=storage_key)
        raise
    return VehicleImageResponse.model_validate(image)


@router.get("/{vehicle_id}/images/{image_id}/content")
async def get_vehicle_image(vehicle_id: UUID, image_id: UUID, session: DatabaseSession) -> Response:
    image = await FleetAssetManager(session).get_image(vehicle_id=vehicle_id, image_id=image_id)
    content = await create_object_storage().read(key=image.storage_key)
    media_type = "image/png" if image.storage_key.endswith(".png") else "image/jpeg"
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@router.delete(
    "/{vehicle_id}/images/{image_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[CanManageVehicles],
)
async def delete_vehicle_image(
    vehicle_id: UUID, image_id: UUID, session: DatabaseSession
) -> Response:
    storage_key = await FleetAssetManager(session).delete_image(
        vehicle_id=vehicle_id, image_id=image_id
    )
    await create_object_storage().delete(key=storage_key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{vehicle_id}/documents",
    response_model=VehicleDocumentResponse,
    status_code=status.HTTP_201_CREATED,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def upload_vehicle_document(
    vehicle_id: UUID,
    request: Request,
    session: DatabaseSession,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_permission("vehicles:manage"))],
    document_type: Annotated[str, Query(min_length=1, max_length=80)],
    document_number: Annotated[str | None, Query(max_length=120)] = None,
    issued_at: date | None = None,
    expires_at: date | None = None,
) -> VehicleDocumentResponse:
    await enforce_upload_rate_limit(request, user_id=principal.user_id)
    content_type = request.headers.get("content-type", "").split(";", maxsplit=1)[0].lower()
    content = await read_limited_body(request)
    validate_pdf(content, content_type=content_type)
    if issued_at is not None and expires_at is not None and expires_at < issued_at:
        raise InvalidFileException("Document expiry date must be on or after its issue date")
    document_id = uuid4()
    storage_key = f"vehicles/{vehicle_id}/documents/{document_id.hex}.pdf"
    storage = create_object_storage()
    await storage.save(key=storage_key, content=content, content_type="application/pdf")
    try:
        document = await FleetAssetManager(session).add_document(
            vehicle_id=vehicle_id,
            document_id=document_id,
            storage_key=storage_key,
            content_url=f"/api/v1/vehicles/{vehicle_id}/documents/{document_id}/content",
            document_type=document_type.strip(),
            document_number=document_number,
            issued_at=issued_at,
            expires_at=expires_at,
        )
    except Exception:
        await storage.delete(key=storage_key)
        raise
    return VehicleDocumentResponse.model_validate(document)


@router.get("/{vehicle_id}/documents/{document_id}/content")
async def get_vehicle_document(
    vehicle_id: UUID,
    document_id: UUID,
    session: DatabaseSession,
    _: Annotated[object, Depends(require_permission("vehicles:manage"))],
) -> Response:
    document = await FleetAssetManager(session).get_document(
        vehicle_id=vehicle_id, document_id=document_id
    )
    content = await create_object_storage().read(key=document.storage_key)
    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "private, no-store",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@router.patch(
    "/{vehicle_id}/documents/{document_id}/status",
    response_model=VehicleDocumentResponse,
    dependencies=[CanManageVehicles],
)
async def update_vehicle_document_status(
    vehicle_id: UUID,
    document_id: UUID,
    data: VehicleDocumentStatusUpdate,
    session: DatabaseSession,
) -> VehicleDocumentResponse:
    document = await FleetAssetManager(session).update_document_status(
        vehicle_id=vehicle_id, document_id=document_id, status=data.verification_status
    )
    return VehicleDocumentResponse.model_validate(document)


@router.delete(
    "/{vehicle_id}/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[CanManageVehicles],
)
async def delete_vehicle_document(
    vehicle_id: UUID, document_id: UUID, session: DatabaseSession
) -> Response:
    storage_key = await FleetAssetManager(session).delete_document(
        vehicle_id=vehicle_id, document_id=document_id
    )
    await create_object_storage().delete(key=storage_key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
