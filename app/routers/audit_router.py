from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import require_permission
from app.core.exceptions import ConflictException
from app.database.session import get_db
from app.managers.audit_manager import AuditManager
from app.schemas.audit_schema import AuditLogPage, AuditLogResponse

router = APIRouter(prefix="/audit-logs", tags=["audit"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CanReadAudit = Depends(require_permission("audit:read"))


@router.get("", response_model=AuditLogPage, dependencies=[CanReadAudit])
async def list_audit_logs(
    session: DatabaseSession,
    actor_user_id: UUID | None = None,
    resource_type: Annotated[str | None, Query(max_length=100)] = None,
    resource_id: UUID | None = None,
    action: Annotated[str | None, Query(max_length=160)] = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> AuditLogPage:
    if created_after is not None and created_before is not None and created_after > created_before:
        raise ConflictException("created_after must be earlier than created_before")
    rows, total = await AuditManager(session).list_logs(
        page=page,
        page_size=page_size,
        actor_user_id=actor_user_id,
        resource_type=resource_type,
        resource_id=resource_id,
        action=action,
        created_after=created_after,
        created_before=created_before,
        search=search,
    )
    return AuditLogPage(
        items=[AuditLogResponse.model_validate(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )
