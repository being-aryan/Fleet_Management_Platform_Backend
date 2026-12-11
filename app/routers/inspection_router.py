from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import AuthenticatedPrincipal, get_current_principal
from app.core.file_uploads import enforce_upload_rate_limit, read_limited_body
from app.core.file_validation import sanitize_image
from app.database.session import get_db
from app.integrations.storage import create_object_storage
from app.managers.inspection_manager import InspectionManager
from app.schemas.inspection_schema import (
    InspectionCreate,
    InspectionDetailResponse,
    InspectionPhotoResponse,
    InspectionResponse,
)

router = APIRouter(tags=["inspections"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CurrentPrincipal = Annotated[AuthenticatedPrincipal, Depends(get_current_principal)]


@router.post(
    "/inspections",
    response_model=InspectionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_inspection(
    data: InspectionCreate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> InspectionResponse:
    inspection = await InspectionManager(session).create(
        data,
        user_id=principal.user_id,
        permissions=principal.permissions,
    )
    return InspectionResponse.model_validate(inspection)


@router.get("/inspections/{inspection_id}", response_model=InspectionDetailResponse)
async def get_inspection(
    inspection_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> InspectionDetailResponse:
    inspection = await InspectionManager(session).get(
        inspection_id,
        user_id=principal.user_id,
        permissions=principal.permissions,
    )
    return InspectionDetailResponse.model_validate(inspection)


@router.get("/bookings/{booking_id}/inspections", response_model=list[InspectionResponse])
async def list_booking_inspections(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> list[InspectionResponse]:
    inspections = await InspectionManager(session).list_for_booking(
        booking_id,
        user_id=principal.user_id,
        permissions=principal.permissions,
    )
    return [InspectionResponse.model_validate(inspection) for inspection in inspections]


@router.post(
    "/inspections/{inspection_id}/photos",
    response_model=InspectionPhotoResponse,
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
async def upload_inspection_photo(
    inspection_id: UUID,
    request: Request,
    session: DatabaseSession,
    principal: CurrentPrincipal,
    description: Annotated[str | None, Query(max_length=500)] = None,
) -> InspectionPhotoResponse:
    manager = InspectionManager(session)
    await manager.get(
        inspection_id,
        user_id=principal.user_id,
        permissions=principal.permissions,
    )
    await enforce_upload_rate_limit(request, user_id=principal.user_id)
    content_type = request.headers.get("content-type", "").split(";", maxsplit=1)[0].lower()
    content, suffix = sanitize_image(await read_limited_body(request), content_type=content_type)
    photo_id = uuid4()
    storage_key = f"inspections/{inspection_id}/photos/{photo_id.hex}{suffix}"
    storage = create_object_storage()
    await storage.save(key=storage_key, content=content, content_type=content_type)
    try:
        photo = await manager.add_photo(
            inspection_id=inspection_id,
            photo_id=photo_id,
            user_id=principal.user_id,
            permissions=principal.permissions,
            storage_key=storage_key,
            image_url=f"/api/v1/inspections/{inspection_id}/photos/{photo_id}/content",
            description=description,
        )
    except Exception:
        await storage.delete(key=storage_key)
        raise
    return InspectionPhotoResponse.model_validate(photo)


@router.get("/inspections/{inspection_id}/photos/{photo_id}/content")
async def get_inspection_photo(
    inspection_id: UUID,
    photo_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> Response:
    photo = await InspectionManager(session).get_photo(
        inspection_id=inspection_id,
        photo_id=photo_id,
        user_id=principal.user_id,
        permissions=principal.permissions,
    )
    content = await create_object_storage().read(key=photo.storage_key)
    media_type = "image/png" if photo.storage_key.endswith(".png") else "image/jpeg"
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "private, no-store",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )
