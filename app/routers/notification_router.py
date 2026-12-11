from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import AuthenticatedPrincipal, get_current_principal
from app.database.session import get_db
from app.managers.notification_manager import NotificationManager
from app.schemas.notification_schema import NotificationResponse

router = APIRouter(prefix="/notifications", tags=["notifications"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CurrentPrincipal = Annotated[AuthenticatedPrincipal, Depends(get_current_principal)]


@router.get("", response_model=list[NotificationResponse])
async def list_notifications(
    session: DatabaseSession,
    principal: CurrentPrincipal,
    search: Annotated[str | None, Query(max_length=120)] = None,
    unread_only: bool = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[NotificationResponse]:
    rows, _ = await NotificationManager(session).list_for_user(
        user_id=principal.user_id,
        offset=(page - 1) * page_size,
        limit=page_size,
        search=search,
        unread_only=unread_only,
    )
    return [NotificationResponse.model_validate(row) for row in rows]


@router.patch("/{notification_id}/read", response_model=NotificationResponse)
async def mark_notification_read(
    notification_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> NotificationResponse:
    notification = await NotificationManager(session).mark_read(
        notification_id=notification_id,
        user_id=principal.user_id,
    )
    return NotificationResponse.model_validate(notification)


@router.patch("/read-all", status_code=status.HTTP_204_NO_CONTENT)
async def mark_all_notifications_read(
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> Response:
    await NotificationManager(session).mark_all_read(user_id=principal.user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
