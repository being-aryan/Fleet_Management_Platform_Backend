from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ResourceNotFoundException
from app.models.notification_model import Notification


class NotificationManager:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_for_user(
        self,
        *,
        user_id: UUID,
        offset: int,
        limit: int,
        search: str | None = None,
        unread_only: bool = False,
    ) -> tuple[list[Notification], int]:
        conditions: list[ColumnElement[bool]] = [Notification.user_id == user_id]
        if unread_only:
            conditions.append(Notification.is_read.is_(False))
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    Notification.title.ilike(pattern),
                    Notification.message.ilike(pattern),
                    Notification.notification_type.ilike(pattern),
                )
            )
        rows = await self.session.scalars(
            select(Notification)
            .where(*conditions)
            .order_by(Notification.created_at.desc(), Notification.id)
            .offset(offset)
            .limit(limit)
        )
        total = await self.session.scalar(
            select(func.count()).select_from(Notification).where(*conditions)
        )
        return list(rows.all()), int(total or 0)

    async def mark_read(self, *, notification_id: UUID, user_id: UUID) -> Notification:
        async with self.session.begin():
            notification = await self.session.scalar(
                select(Notification)
                .where(
                    Notification.id == notification_id,
                    Notification.user_id == user_id,
                )
                .with_for_update()
            )
            if notification is None:
                raise ResourceNotFoundException("Notification was not found")
            notification.is_read = True
            await self.session.flush()
            return notification

    async def mark_all_read(self, *, user_id: UUID) -> None:
        async with self.session.begin():
            await self.session.execute(
                update(Notification)
                .where(Notification.user_id == user_id, Notification.is_read.is_(False))
                .values(is_read=True)
            )
