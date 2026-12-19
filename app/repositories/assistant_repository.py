from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.assistant_model import AssistantMessage, AssistantSender, AssistantSession
from app.models.booking_model import Booking
from app.models.fleet_model import Branch
from app.models.identity_model import User
from app.models.support_model import FaqItem, StaticContent, SupportTicket, TicketStatus


class AssistantRepository:
    """Data-access layer for AI assistant sessions, grounded content, and insights."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_session(self, session_id: UUID) -> AssistantSession | None:
        return await self.session.scalar(
            select(AssistantSession).where(AssistantSession.id == session_id)
        )

    async def list_session_messages(self, session_id: UUID) -> list[AssistantMessage]:
        rows = await self.session.scalars(
            select(AssistantMessage)
            .where(AssistantMessage.session_id == session_id)
            .order_by(AssistantMessage.created_at.asc(), AssistantMessage.id.asc())
        )
        return list(rows.all())

    async def get_recent_user_messages(
        self, session_id: UUID, *, limit: int = 5
    ) -> list[AssistantMessage]:
        rows = await self.session.scalars(
            select(AssistantMessage)
            .where(
                AssistantMessage.session_id == session_id,
                AssistantMessage.sender == AssistantSender.USER,
            )
            .order_by(AssistantMessage.created_at.desc(), AssistantMessage.id.desc())
            .limit(limit)
        )
        return list(reversed(list(rows.all())))

    async def get_published_faqs(self, *, limit: int = 200) -> list[FaqItem]:
        rows = await self.session.scalars(
            select(FaqItem)
            .where(FaqItem.is_published.is_(True))
            .order_by(FaqItem.display_order.asc(), FaqItem.created_at.asc(), FaqItem.id)
            .limit(limit)
        )
        return list(rows.all())

    async def get_published_static_contents(self, *, limit: int = 100) -> list[StaticContent]:
        rows = await self.session.scalars(
            select(StaticContent)
            .where(StaticContent.is_published.is_(True))
            .order_by(StaticContent.slug.asc())
            .limit(limit)
        )
        return list(rows.all())

    async def get_active_branch_cities(self) -> list[str]:
        rows = await self.session.scalars(
            select(Branch.city).where(Branch.is_active.is_(True)).distinct()
        )
        return [str(city) for city in rows.all() if city]

    async def get_user(self, user_id: UUID) -> User | None:
        return await self.session.scalar(
            select(User).where(User.id == user_id, User.deleted_at.is_(None))
        )

    async def get_customer_booking(
        self, *, user_id: UUID, booking_id: UUID | None = None
    ) -> Booking | None:
        query = select(Booking).where(Booking.customer_id == user_id)
        if booking_id is not None:
            query = query.where(Booking.id == booking_id)
        else:
            query = query.order_by(Booking.created_at.desc(), Booking.id)
        return await self.session.scalar(query.limit(1))

    async def list_unresolved_queries(
        self, *, offset: int = 0, limit: int = 50
    ) -> tuple[list[AssistantMessage], int, int]:
        base_filter = (
            AssistantMessage.sender == AssistantSender.USER,
            AssistantMessage.was_answered.is_(False),
        )
        unresolved_total = int(
            await self.session.scalar(
                select(func.count()).select_from(AssistantMessage).where(*base_filter)
            )
            or 0
        )
        escalated_total = int(
            await self.session.scalar(
                select(func.count())
                .select_from(AssistantMessage)
                .where(
                    AssistantMessage.sender == AssistantSender.USER,
                    AssistantMessage.escalated_ticket_id.is_not(None),
                )
            )
            or 0
        )
        rows = await self.session.scalars(
            select(AssistantMessage)
            .where(*base_filter)
            .order_by(AssistantMessage.created_at.desc(), AssistantMessage.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(rows.all()), unresolved_total, escalated_total

    async def get_open_escalated_ticket_for_session(self, session_id: UUID) -> SupportTicket | None:
        open_statuses = (
            TicketStatus.OPEN,
            TicketStatus.IN_PROGRESS,
            TicketStatus.WAITING_CUSTOMER,
        )
        return await self.session.scalar(
            select(SupportTicket)
            .join(
                AssistantMessage,
                AssistantMessage.escalated_ticket_id == SupportTicket.id,
            )
            .where(
                AssistantMessage.session_id == session_id,
                SupportTicket.status.in_(open_statuses),
            )
            .order_by(SupportTicket.created_at.desc())
            .limit(1)
        )

    async def find_recent_open_ticket_by_subject(
        self,
        *,
        user_id: UUID | None,
        guest_email: str | None,
        subject: str,
        since: datetime,
    ) -> SupportTicket | None:
        open_statuses = (
            TicketStatus.OPEN,
            TicketStatus.IN_PROGRESS,
            TicketStatus.WAITING_CUSTOMER,
        )
        conditions = [
            SupportTicket.status.in_(open_statuses),
            func.lower(SupportTicket.subject) == subject.strip().lower(),
            SupportTicket.created_at >= since,
        ]
        if user_id is not None:
            conditions.append(SupportTicket.user_id == user_id)
        elif guest_email is not None:
            conditions.append(func.lower(SupportTicket.guest_email) == guest_email.lower())
        else:
            return None
        return await self.session.scalar(select(SupportTicket).where(*conditions).limit(1))
