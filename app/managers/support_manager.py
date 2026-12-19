from __future__ import annotations

import secrets
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import set_audit_actor
from app.core.authorization import AuthenticatedPrincipal
from app.core.exceptions import (
    AuthorizationException,
    ConflictException,
    ResourceNotFoundException,
)
from app.models.notification_model import OutboxEvent
from app.models.support_model import (
    FaqItem,
    StaticContent,
    SupportTicket,
    SupportTicketMessage,
    TicketCategory,
    TicketPriority,
    TicketStatus,
)
from app.repositories.support_repository import SupportRepository
from app.schemas.support_schema import (
    FaqCreate,
    FaqPage,
    FaqResponse,
    FaqUpdate,
    StaticContentCreate,
    StaticContentPage,
    StaticContentResponse,
    StaticContentUpdate,
    SupportTicketCreate,
    SupportTicketDetailResponse,
    SupportTicketMessageCreate,
    SupportTicketMessageResponse,
    SupportTicketPage,
    SupportTicketResponse,
    SupportTicketUpdate,
)


def _has_permission(principal: AuthenticatedPrincipal | None, permission: str) -> bool:
    if principal is None:
        return False
    return "*:*" in principal.permissions or permission in principal.permissions


def can_manage_support(principal: AuthenticatedPrincipal | None) -> bool:
    """Return True if the principal can triage and reply as support staff."""
    return _has_permission(principal, "support:manage")


def can_manage_content(principal: AuthenticatedPrincipal | None) -> bool:
    """Return True if the principal can create, edit, and view unpublished FAQs/content."""
    return _has_permission(principal, "content:manage")


def _generate_ticket_number() -> str:
    return f"TKT-{secrets.token_hex(4).upper()}"


class SupportTicketManager:
    """Business logic for customer support tickets and staff triage."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = SupportRepository(session)

    async def _get_accessible_ticket(
        self,
        *,
        ticket_id: UUID,
        principal: AuthenticatedPrincipal,
        lock: bool = False,
    ) -> tuple[SupportTicket, bool]:
        ticket = await self.repo.get_ticket(ticket_id, lock=lock)
        if ticket is None:
            raise ResourceNotFoundException("Support ticket not found")
        is_staff = can_manage_support(principal)
        if not is_staff and ticket.user_id != principal.user_id:
            raise AuthorizationException("You do not have access to this support ticket")
        return ticket, is_staff

    def _queue_notification(
        self,
        *,
        recipient_id: UUID,
        ticket_id: UUID,
        event_type: str,
        title: str,
        message: str,
    ) -> None:
        self.session.add(
            OutboxEvent(
                aggregate_type="support_ticket",
                aggregate_id=ticket_id,
                event_type=event_type,
                payload={
                    "user_ids": [str(recipient_id)],
                    "admin_channels": [],
                    "title": title,
                    "message": message,
                    "notification_type": event_type,
                    "reference_id": str(ticket_id),
                },
            )
        )

    async def create_ticket(
        self,
        *,
        principal: AuthenticatedPrincipal | None,
        payload: SupportTicketCreate,
        guest_name: str | None = None,
        guest_email: str | None = None,
    ) -> SupportTicketDetailResponse:
        if principal is None:
            if payload.booking_id is not None:
                raise AuthorizationException("Sign in to attach a booking to a support ticket")
            if not guest_email:
                raise AuthorizationException("Guest email is required for unauthenticated tickets")
        elif payload.booking_id is not None:
            booking = await self.repo.get_booking(payload.booking_id)
            if booking is None:
                raise ResourceNotFoundException("Booking not found")
            if booking.customer_id != principal.user_id and not can_manage_support(principal):
                raise AuthorizationException("You can only open tickets for your own bookings")

        if principal is not None:
            set_audit_actor(self.session, principal.user_id)
        ticket = SupportTicket(
            ticket_number=_generate_ticket_number(),
            user_id=principal.user_id if principal is not None else None,
            guest_name=guest_name if principal is None else None,
            guest_email=guest_email if principal is None else None,
            booking_id=payload.booking_id,
            category=payload.category,
            priority=payload.priority,
            status=TicketStatus.OPEN,
            subject=payload.subject,
            description=payload.description,
        )
        self.session.add(ticket)
        await self.session.flush()
        if ticket.user_id is not None:
            self._queue_notification(
                recipient_id=ticket.user_id,
                ticket_id=ticket.id,
                event_type="SUPPORT_TICKET_CREATED",
                title=f"Support ticket {ticket.ticket_number} created",
                message=f"Your support request '{ticket.subject}' has been logged.",
            )
        await self.session.commit()
        await self.session.refresh(ticket)
        base = SupportTicketResponse.model_validate(ticket).model_dump()
        return SupportTicketDetailResponse(**base, messages=[])

    async def list_tickets(
        self,
        *,
        user_id: UUID | None = None,
        search: str | None = None,
        status: TicketStatus | None = None,
        category: TicketCategory | None = None,
        priority: TicketPriority | None = None,
        assigned_to: UUID | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> SupportTicketPage:
        items, total = await self.repo.list_tickets(
            user_id=user_id,
            search=search,
            status=status,
            category=category,
            priority=priority,
            assigned_to=assigned_to,
            offset=(page - 1) * page_size,
            limit=page_size,
        )
        return SupportTicketPage(
            items=[SupportTicketResponse.model_validate(item) for item in items],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def get_ticket_detail(
        self,
        *,
        ticket_id: UUID,
        principal: AuthenticatedPrincipal,
    ) -> SupportTicketDetailResponse:
        ticket, is_staff = await self._get_accessible_ticket(
            ticket_id=ticket_id,
            principal=principal,
        )
        messages = await self.repo.get_ticket_messages(ticket.id, include_internal=is_staff)
        base = SupportTicketResponse.model_validate(ticket).model_dump()
        return SupportTicketDetailResponse(
            **base,
            messages=[SupportTicketMessageResponse.model_validate(msg) for msg in messages],
        )

    async def add_message(
        self,
        *,
        ticket_id: UUID,
        principal: AuthenticatedPrincipal,
        payload: SupportTicketMessageCreate,
    ) -> SupportTicketMessageResponse:
        ticket, is_staff = await self._get_accessible_ticket(
            ticket_id=ticket_id,
            principal=principal,
            lock=True,
        )
        if payload.is_internal_note and not is_staff:
            raise AuthorizationException("Only support staff can add internal notes")
        if ticket.status == TicketStatus.CLOSED and not is_staff:
            raise ConflictException("Closed tickets cannot receive customer replies")

        set_audit_actor(self.session, principal.user_id)
        entry = SupportTicketMessage(
            ticket_id=ticket.id,
            sender_id=principal.user_id,
            sender_role="STAFF" if is_staff else "CUSTOMER",
            message=payload.message,
            is_internal_note=payload.is_internal_note,
        )
        self.session.add(entry)

        if is_staff and not payload.is_internal_note:
            if ticket.assigned_to is None:
                ticket.assigned_to = principal.user_id
            if ticket.status == TicketStatus.OPEN:
                ticket.status = TicketStatus.WAITING_CUSTOMER
            if ticket.user_id is not None:
                self._queue_notification(
                    recipient_id=ticket.user_id,
                    ticket_id=ticket.id,
                    event_type="SUPPORT_TICKET_REPLY",
                    title=f"Reply on ticket {ticket.ticket_number}",
                    message="Support replied to your ticket.",
                )
        elif not is_staff:
            if ticket.status in {TicketStatus.WAITING_CUSTOMER, TicketStatus.RESOLVED}:
                ticket.status = (
                    TicketStatus.IN_PROGRESS if ticket.assigned_to else TicketStatus.OPEN
                )
            if ticket.assigned_to is not None:
                self._queue_notification(
                    recipient_id=ticket.assigned_to,
                    ticket_id=ticket.id,
                    event_type="SUPPORT_TICKET_CUSTOMER_REPLY",
                    title=f"Customer replied on {ticket.ticket_number}",
                    message=f"Customer sent a new message on '{ticket.subject}'.",
                )

        await self.session.commit()
        await self.session.refresh(entry)
        return SupportTicketMessageResponse.model_validate(entry)

    async def update_ticket(
        self,
        *,
        ticket_id: UUID,
        principal: AuthenticatedPrincipal,
        payload: SupportTicketUpdate,
    ) -> SupportTicketResponse:
        if not can_manage_support(principal):
            raise AuthorizationException("Missing required permission: support:manage")
        ticket = await self.repo.get_ticket(ticket_id, lock=True)
        if ticket is None:
            raise ResourceNotFoundException("Support ticket not found")

        set_audit_actor(self.session, principal.user_id)
        if "assigned_to" in payload.model_fields_set:
            if payload.assigned_to is not None:
                assignee = await self.repo.get_active_user(payload.assigned_to)
                if assignee is None:
                    raise ResourceNotFoundException("Assigned staff user not found")
            ticket.assigned_to = payload.assigned_to

        if payload.priority is not None:
            ticket.priority = payload.priority
        if "resolution_note" in payload.model_fields_set:
            ticket.resolution_note = payload.resolution_note

        previous_status = ticket.status
        if payload.status is not None:
            now = datetime.now(UTC)
            ticket.status = payload.status
            if payload.status == TicketStatus.RESOLVED:
                ticket.resolved_at = ticket.resolved_at or now
            elif payload.status == TicketStatus.CLOSED:
                ticket.closed_at = ticket.closed_at or now
                ticket.resolved_at = ticket.resolved_at or now
            else:
                ticket.closed_at = None

        if (
            payload.status is not None
            and payload.status != previous_status
            and ticket.user_id is not None
        ):
            self._queue_notification(
                recipient_id=ticket.user_id,
                ticket_id=ticket.id,
                event_type="SUPPORT_TICKET_UPDATED",
                title=f"Ticket {ticket.ticket_number} is now {ticket.status.value}",
                message=ticket.resolution_note
                or f"Your ticket status changed to {ticket.status.value}.",
            )

        await self.session.commit()
        await self.session.refresh(ticket)
        return SupportTicketResponse.model_validate(ticket)


class FaqManager:
    """Business logic for FAQ administration (CRUD) and customer read-only access."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = SupportRepository(session)

    async def list_faqs(
        self,
        *,
        principal: AuthenticatedPrincipal | None,
        search: str | None = None,
        category: str | None = None,
        include_unpublished: bool = False,
        page: int = 1,
        page_size: int = 50,
    ) -> FaqPage:
        published_only = not (include_unpublished and can_manage_content(principal))
        items, total = await self.repo.list_faqs(
            search=search,
            category=category,
            published_only=published_only,
            offset=(page - 1) * page_size,
            limit=page_size,
        )
        return FaqPage(
            items=[FaqResponse.model_validate(item) for item in items],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def get_faq(
        self,
        *,
        faq_id: UUID,
        principal: AuthenticatedPrincipal | None,
    ) -> FaqResponse:
        published_only = not can_manage_content(principal)
        item = await self.repo.get_faq(faq_id, published_only=published_only)
        if item is None:
            raise ResourceNotFoundException("FAQ item not found")
        return FaqResponse.model_validate(item)

    async def create_faq(
        self,
        *,
        principal: AuthenticatedPrincipal,
        payload: FaqCreate,
    ) -> FaqResponse:
        set_audit_actor(self.session, principal.user_id)
        item = FaqItem(
            category=payload.category,
            question=payload.question,
            answer=payload.answer,
            display_order=payload.display_order,
            is_published=payload.is_published,
            created_by=principal.user_id,
            updated_by=principal.user_id,
        )
        self.session.add(item)
        try:
            await self.session.commit()
        except IntegrityError as error:
            await self.session.rollback()
            raise ConflictException("Static content with this slug already exists") from error
        await self.session.refresh(item)
        return FaqResponse.model_validate(item)

    async def update_faq(
        self,
        *,
        faq_id: UUID,
        principal: AuthenticatedPrincipal,
        payload: FaqUpdate,
    ) -> FaqResponse:
        item = await self.repo.get_faq(faq_id, published_only=False, lock=True)
        if item is None:
            raise ResourceNotFoundException("FAQ item not found")
        set_audit_actor(self.session, principal.user_id)
        for field_name in ("category", "question", "answer", "display_order", "is_published"):
            if field_name in payload.model_fields_set:
                setattr(item, field_name, getattr(payload, field_name))
        item.updated_by = principal.user_id
        await self.session.commit()
        await self.session.refresh(item)
        return FaqResponse.model_validate(item)

    async def delete_faq(
        self,
        *,
        faq_id: UUID,
        principal: AuthenticatedPrincipal,
    ) -> None:
        item = await self.repo.get_faq(faq_id, published_only=False, lock=True)
        if item is None:
            raise ResourceNotFoundException("FAQ item not found")
        set_audit_actor(self.session, principal.user_id)
        await self.repo.delete(item)
        await self.session.commit()


class StaticContentManager:
    """Business logic for static CMS content pages (admin CRUD, public read-only)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = SupportRepository(session)

    async def list_contents(
        self,
        *,
        principal: AuthenticatedPrincipal | None,
        search: str | None = None,
        include_unpublished: bool = False,
        page: int = 1,
        page_size: int = 50,
    ) -> StaticContentPage:
        published_only = not (include_unpublished and can_manage_content(principal))
        items, total = await self.repo.list_static_contents(
            search=search,
            published_only=published_only,
            offset=(page - 1) * page_size,
            limit=page_size,
        )
        return StaticContentPage(
            items=[StaticContentResponse.model_validate(item) for item in items],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def get_by_slug(
        self,
        *,
        slug: str,
        principal: AuthenticatedPrincipal | None,
    ) -> StaticContentResponse:
        published_only = not can_manage_content(principal)
        item = await self.repo.get_static_content_by_slug(
            slug.strip().lower(),
            published_only=published_only,
        )
        if item is None:
            raise ResourceNotFoundException("Static content not found")
        return StaticContentResponse.model_validate(item)

    async def create_content(
        self,
        *,
        principal: AuthenticatedPrincipal,
        payload: StaticContentCreate,
    ) -> StaticContentResponse:
        existing = await self.repo.get_static_content_by_slug(payload.slug, published_only=False)
        if existing is not None:
            raise ConflictException("Static content with this slug already exists")
        set_audit_actor(self.session, principal.user_id)
        item = StaticContent(
            slug=payload.slug,
            title=payload.title,
            summary=payload.summary,
            content=payload.content,
            version=1,
            is_published=payload.is_published,
            updated_by=principal.user_id,
        )
        self.session.add(item)
        try:
            await self.session.commit()
        except IntegrityError as error:
            await self.session.rollback()
            raise ConflictException("Static content with this slug already exists") from error
        await self.session.refresh(item)
        return StaticContentResponse.model_validate(item)

    async def update_content(
        self,
        *,
        slug: str,
        principal: AuthenticatedPrincipal,
        payload: StaticContentUpdate,
    ) -> StaticContentResponse:
        item = await self.repo.get_static_content_by_slug(
            slug.strip().lower(),
            published_only=False,
            lock=True,
        )
        if item is None:
            raise ResourceNotFoundException("Static content not found")
        set_audit_actor(self.session, principal.user_id)
        bump_version = False
        if payload.title is not None and payload.title != item.title:
            item.title = payload.title
            bump_version = True
        if "summary" in payload.model_fields_set:
            item.summary = payload.summary
        if payload.content is not None and payload.content != item.content:
            item.content = payload.content
            bump_version = True
        if payload.is_published is not None:
            item.is_published = payload.is_published
        if bump_version:
            item.version += 1
        item.updated_by = principal.user_id
        await self.session.commit()
        await self.session.refresh(item)
        return StaticContentResponse.model_validate(item)

    async def delete_content(
        self,
        *,
        slug: str,
        principal: AuthenticatedPrincipal,
    ) -> None:
        item = await self.repo.get_static_content_by_slug(
            slug.strip().lower(),
            published_only=False,
            lock=True,
        )
        if item is None:
            raise ResourceNotFoundException("Static content not found")
        set_audit_actor(self.session, principal.user_id)
        await self.repo.delete(item)
        await self.session.commit()
