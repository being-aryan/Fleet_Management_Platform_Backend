from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_model import AuditLog
from app.repositories.audit_repository import AuditRepository


class AuditManager:
    def __init__(self, session: AsyncSession) -> None:
        self.repository = AuditRepository(session)

    async def list_logs(
        self,
        *,
        page: int,
        page_size: int,
        actor_user_id: UUID | None,
        resource_type: str | None,
        resource_id: UUID | None,
        action: str | None,
        created_after: datetime | None,
        created_before: datetime | None,
        search: str | None = None,
    ) -> tuple[list[AuditLog], int]:
        return await self.repository.list_logs(
            offset=(page - 1) * page_size,
            limit=page_size,
            actor_user_id=actor_user_id,
            resource_type=resource_type,
            resource_id=resource_id,
            action=action,
            created_after=created_after,
            created_before=created_before,
            search=search,
        )
