from __future__ import annotations

from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking_model import Booking
from app.models.identity_model import User
from app.models.support_model import (
    FaqItem,
    StaticContent,
    SupportTicket,
    SupportTicketMessage,
    TicketCategory,
    TicketPriority,
    TicketStatus,
)

ModelT = TypeVar("ModelT")


class SupportRepository:
    """Data-access layer for support tickets, FAQs, and static content."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _paginate(
        self,
        model: type[ModelT],
        conditions: list[ColumnElement[bool]],
        order_by: tuple[Any, ...],
        offset: int,
        limit: int,
    ) -> tuple[list[ModelT], int]:
        total = int(
            await self.session.scalar(select(func.count()).select_from(model).where(*conditions))
            or 0
        )
        rows = await self.session.scalars(
            select(model).where(*conditions).order_by(*order_by).offset(offset).limit(limit)
        )
        return list(rows.all()), total

    async def get_booking(self, booking_id: UUID) -> Booking | None:
        return await self.session.scalar(select(Booking).where(Booking.id == booking_id))

    async def get_active_user(self, user_id: UUID) -> User | None:
        return await self.session.scalar(
            select(User).where(
                User.id == user_id,
                User.deleted_at.is_(None),
                User.is_active.is_(True),
                User.is_blocked.is_(False),
            )
        )

    async def get_ticket(self, ticket_id: UUID, *, lock: bool = False) -> SupportTicket | None:
        query = select(SupportTicket).where(SupportTicket.id == ticket_id)
        if lock:
            query = query.with_for_update()
        return await self.session.scalar(query)

    async def get_ticket_messages(
        self, ticket_id: UUID, *, include_internal: bool
    ) -> list[SupportTicketMessage]:
        conditions: list[ColumnElement[bool]] = [SupportTicketMessage.ticket_id == ticket_id]
        if not include_internal:
            conditions.append(SupportTicketMessage.is_internal_note.is_(False))
        rows = await self.session.scalars(
            select(SupportTicketMessage)
            .where(*conditions)
            .order_by(SupportTicketMessage.created_at.asc(), SupportTicketMessage.id.asc())
        )
        return list(rows.all())

    async def list_tickets(
        self,
        *,
        user_id: UUID | None = None,
        search: str | None = None,
        status: TicketStatus | None = None,
        category: TicketCategory | None = None,
        priority: TicketPriority | None = None,
        assigned_to: UUID | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[SupportTicket], int]:
        conditions: list[ColumnElement[bool]] = []
        if user_id is not None:
            conditions.append(SupportTicket.user_id == user_id)
        if status is not None:
            conditions.append(SupportTicket.status == status)
        if category is not None:
            conditions.append(SupportTicket.category == category)
        if priority is not None:
            conditions.append(SupportTicket.priority == priority)
        if assigned_to is not None:
            conditions.append(SupportTicket.assigned_to == assigned_to)
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    SupportTicket.ticket_number.ilike(pattern),
                    SupportTicket.subject.ilike(pattern),
                    SupportTicket.description.ilike(pattern),
                )
            )
        return await self._paginate(
            SupportTicket,
            conditions,
            (SupportTicket.created_at.desc(), SupportTicket.id),
            offset,
            limit,
        )

    async def get_faq(
        self, faq_id: UUID, *, published_only: bool = False, lock: bool = False
    ) -> FaqItem | None:
        conditions: list[ColumnElement[bool]] = [FaqItem.id == faq_id]
        if published_only:
            conditions.append(FaqItem.is_published.is_(True))
        query = select(FaqItem).where(*conditions)
        if lock:
            query = query.with_for_update()
        return await self.session.scalar(query)

    async def list_faqs(
        self,
        *,
        search: str | None = None,
        category: str | None = None,
        published_only: bool = True,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[FaqItem], int]:
        conditions: list[ColumnElement[bool]] = []
        if published_only:
            conditions.append(FaqItem.is_published.is_(True))
        if category and category.strip():
            conditions.append(FaqItem.category == category.strip().upper())
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    FaqItem.question.ilike(pattern),
                    FaqItem.answer.ilike(pattern),
                )
            )
        return await self._paginate(
            FaqItem,
            conditions,
            (FaqItem.display_order.asc(), FaqItem.created_at.asc(), FaqItem.id),
            offset,
            limit,
        )

    async def get_static_content_by_slug(
        self, slug: str, *, published_only: bool = False, lock: bool = False
    ) -> StaticContent | None:
        conditions: list[ColumnElement[bool]] = [StaticContent.slug == slug]
        if published_only:
            conditions.append(StaticContent.is_published.is_(True))
        query = select(StaticContent).where(*conditions)
        if lock:
            query = query.with_for_update()
        return await self.session.scalar(query)

    async def list_static_contents(
        self,
        *,
        search: str | None = None,
        published_only: bool = True,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[StaticContent], int]:
        conditions: list[ColumnElement[bool]] = []
        if published_only:
            conditions.append(StaticContent.is_published.is_(True))
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    StaticContent.slug.ilike(pattern),
                    StaticContent.title.ilike(pattern),
                    StaticContent.summary.ilike(pattern),
                )
            )
        return await self._paginate(
            StaticContent,
            conditions,
            (StaticContent.slug.asc(),),
            offset,
            limit,
        )

    async def delete(self, entity: object) -> None:
        await self.session.delete(entity)
