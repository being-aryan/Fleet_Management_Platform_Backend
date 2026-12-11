from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_model import AuditLog


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_logs(
        self,
        *,
        offset: int,
        limit: int,
        actor_user_id: UUID | None,
        resource_type: str | None,
        resource_id: UUID | None,
        action: str | None,
        created_after: datetime | None,
        created_before: datetime | None,
        search: str | None = None,
    ) -> tuple[list[AuditLog], int]:
        conditions: list[ColumnElement[bool]] = []
        if actor_user_id is not None:
            conditions.append(AuditLog.actor_user_id == actor_user_id)
        if resource_type is not None:
            conditions.append(AuditLog.resource_type == resource_type)
        if resource_id is not None:
            conditions.append(AuditLog.resource_id == resource_id)
        if action is not None:
            conditions.append(AuditLog.action == action)
        if created_after is not None:
            conditions.append(AuditLog.created_at >= created_after)
        if created_before is not None:
            conditions.append(AuditLog.created_at <= created_before)
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    AuditLog.action.ilike(pattern),
                    AuditLog.resource_type.ilike(pattern),
                    AuditLog.request_id.ilike(pattern),
                )
            )
        total = int(
            await self.session.scalar(select(func.count()).select_from(AuditLog).where(*conditions))
            or 0
        )
        rows = await self.session.scalars(
            select(AuditLog)
            .where(*conditions)
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(rows.all()), total
