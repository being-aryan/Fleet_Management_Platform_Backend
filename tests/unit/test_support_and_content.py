from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.authorization import (
    AuthenticatedPrincipal,
    get_current_principal,
    get_optional_principal,
)
from app.core.exceptions import AuthorizationException, ConflictException, ResourceNotFoundException
from app.database.session import get_db
from app.main import app
from app.managers.support_manager import FaqManager, StaticContentManager, SupportTicketManager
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
from app.schemas.support_schema import (
    FaqCreate,
    FaqUpdate,
    StaticContentCreate,
    StaticContentUpdate,
    SupportTicketCreate,
    SupportTicketMessageCreate,
    SupportTicketUpdate,
)
from scripts.seed_content import INITIAL_FAQS, INITIAL_STATIC_CONTENTS, seed_content
from scripts.seed_rbac import ROLE_PERMISSIONS


class _ResultRows:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def all(self) -> list[object]:
        return self._rows


def _backfill_model_defaults(obj: Any, now: datetime) -> None:
    if obj.id is None:
        obj.id = uuid4()
    if hasattr(obj, "created_at") and obj.created_at is None:
        obj.created_at = now
    if hasattr(obj, "updated_at") and obj.updated_at is None:
        obj.updated_at = now


def _make_session(
    *,
    scalar_results: list[object] | None = None,
    scalars_results: list[list[object]] | None = None,
) -> Mock:
    session = Mock()
    session.sync_session = SimpleNamespace(info={})
    session.added: list[object] = []

    def _add(obj: object) -> None:
        session.added.append(obj)

    async def _flush() -> None:
        now = datetime.now(UTC)
        for obj in session.added:
            _backfill_model_defaults(obj, now)

    async def _refresh(obj: object) -> None:
        _backfill_model_defaults(obj, datetime.now(UTC))

    session.add = Mock(side_effect=_add)
    session.flush = AsyncMock(side_effect=_flush)
    session.refresh = AsyncMock(side_effect=_refresh)
    session.commit = AsyncMock()
    session.delete = AsyncMock()
    session.scalar = AsyncMock(side_effect=scalar_results or [])
    session.scalars = AsyncMock(side_effect=[_ResultRows(rows) for rows in (scalars_results or [])])
    return session


def _customer_principal() -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(
        user_id=uuid4(),
        permissions=frozenset({"support:create_own", "support:read_own"}),
        roles=frozenset({"CUSTOMER"}),
    )


def _support_principal() -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(
        user_id=uuid4(),
        permissions=frozenset({"support:manage"}),
        roles=frozenset({"CUSTOMER_SUPPORT"}),
    )


def _content_admin_principal() -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(
        user_id=uuid4(),
        permissions=frozenset({"content:manage", "support:manage"}),
        roles=frozenset({"ADMIN"}),
    )


def test_rbac_permissions_for_support_and_content() -> None:
    assert "support:create_own" in ROLE_PERMISSIONS["CUSTOMER"]
    assert "support:read_own" in ROLE_PERMISSIONS["CUSTOMER"]
    assert "support:manage" not in ROLE_PERMISSIONS["CUSTOMER"]
    assert "content:manage" not in ROLE_PERMISSIONS["CUSTOMER"]

    assert "support:manage" in ROLE_PERMISSIONS["CUSTOMER_SUPPORT"]
    assert "content:manage" not in ROLE_PERMISSIONS["CUSTOMER_SUPPORT"]

    assert "support:manage" in ROLE_PERMISSIONS["ADMIN"]
    assert "content:manage" in ROLE_PERMISSIONS["ADMIN"]


def test_schemas_enforce_validation_rules() -> None:
    with pytest.raises(ValidationError):
        SupportTicketCreate(subject="   ", description="Valid issue description")
    with pytest.raises(ValidationError):
        SupportTicketUpdate()
    with pytest.raises(ValidationError):
        StaticContentCreate(slug="Invalid Slug!", title="Terms", content="Body")

    created = StaticContentCreate(
        slug=" Terms-And-Conditions ",
        title=" Terms ",
        summary="  ",
        content="Legal body",
    )
    assert created.slug == "terms-and-conditions"
    assert created.title == "Terms"
    assert created.summary is None

    cleared_summary = StaticContentUpdate(summary="   ")
    assert cleared_summary.summary is None


@pytest.mark.asyncio
async def test_customer_can_create_ticket_for_owned_booking_and_queues_outbox() -> None:
    customer = _customer_principal()
    booking = SimpleNamespace(id=uuid4(), customer_id=customer.user_id)
    session = _make_session(scalar_results=[booking])
    manager = SupportTicketManager(session)

    detail = await manager.create_ticket(
        principal=customer,
        payload=SupportTicketCreate(
            booking_id=booking.id,
            category=TicketCategory.BOOKING,
            priority=TicketPriority.HIGH,
            subject="Pickup delay at branch",
            description="Vehicle handover was delayed by 30 minutes.",
        ),
    )

    assert detail.ticket_number.startswith("TKT-")
    assert detail.user_id == customer.user_id
    assert detail.booking_id == booking.id
    assert detail.status == TicketStatus.OPEN
    assert detail.messages == []
    outbox_events = [obj for obj in session.added if isinstance(obj, OutboxEvent)]
    assert len(outbox_events) == 1
    assert outbox_events[0].event_type == "SUPPORT_TICKET_CREATED"


@pytest.mark.asyncio
async def test_customer_cannot_create_ticket_for_another_users_booking() -> None:
    customer = _customer_principal()
    booking = SimpleNamespace(id=uuid4(), customer_id=uuid4())
    session = _make_session(scalar_results=[booking])
    manager = SupportTicketManager(session)

    with pytest.raises(AuthorizationException, match="own bookings"):
        await manager.create_ticket(
            principal=customer,
            payload=SupportTicketCreate(
                booking_id=booking.id,
                subject="Wrong booking access",
                description="Trying to attach someone else's booking.",
            ),
        )


@pytest.mark.asyncio
async def test_ticket_detail_hides_internal_notes_from_customer_only() -> None:
    customer = _customer_principal()
    staff = _support_principal()
    ticket = SupportTicket(
        id=uuid4(),
        ticket_number="TKT-1234ABCD",
        user_id=customer.user_id,
        booking_id=None,
        assigned_to=staff.user_id,
        category=TicketCategory.PAYMENT,
        priority=TicketPriority.MEDIUM,
        status=TicketStatus.WAITING_CUSTOMER,
        subject="Invoice check",
        description="Please verify GST line item.",
        resolution_note=None,
        resolved_at=None,
        closed_at=None,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    public_msg = SupportTicketMessage(
        id=uuid4(),
        ticket_id=ticket.id,
        sender_id=staff.user_id,
        sender_role="STAFF",
        message="We are reviewing your invoice.",
        is_internal_note=False,
        created_at=datetime.now(UTC),
    )
    internal_msg = SupportTicketMessage(
        id=uuid4(),
        ticket_id=ticket.id,
        sender_id=staff.user_id,
        sender_role="STAFF",
        message="Internal escalation to billing.",
        is_internal_note=True,
        created_at=datetime.now(UTC),
    )

    cust_session = _make_session(scalar_results=[ticket], scalars_results=[[public_msg]])
    cust_manager = SupportTicketManager(cust_session)
    cust_detail = await cust_manager.get_ticket_detail(ticket_id=ticket.id, principal=customer)
    assert len(cust_detail.messages) == 1
    assert cust_detail.messages[0].is_internal_note is False

    staff_session = _make_session(
        scalar_results=[ticket],
        scalars_results=[[public_msg, internal_msg]],
    )
    staff_manager = SupportTicketManager(staff_session)
    staff_detail = await staff_manager.get_ticket_detail(ticket_id=ticket.id, principal=staff)
    assert len(staff_detail.messages) == 2
    assert any(msg.is_internal_note for msg in staff_detail.messages)


@pytest.mark.asyncio
async def test_customer_reply_and_closed_ticket_guards() -> None:
    customer = _customer_principal()
    staff_id = uuid4()
    open_ticket = SupportTicket(
        id=uuid4(),
        ticket_number="TKT-AAAA1111",
        user_id=customer.user_id,
        assigned_to=staff_id,
        category=TicketCategory.GENERAL,
        priority=TicketPriority.MEDIUM,
        status=TicketStatus.WAITING_CUSTOMER,
        subject="Need callback",
        description="Please call back after 5 PM.",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    with pytest.raises(AuthorizationException, match="internal notes"):
        await SupportTicketManager(_make_session(scalar_results=[open_ticket])).add_message(
            ticket_id=open_ticket.id,
            principal=customer,
            payload=SupportTicketMessageCreate(message="Sneaky note", is_internal_note=True),
        )

    reply_session = _make_session(scalar_results=[open_ticket])
    reply = await SupportTicketManager(reply_session).add_message(
        ticket_id=open_ticket.id,
        principal=customer,
        payload=SupportTicketMessageCreate(message="Uploaded screenshot now."),
    )
    assert reply.sender_role == "CUSTOMER"
    assert open_ticket.status == TicketStatus.IN_PROGRESS
    assert any(
        isinstance(obj, OutboxEvent) and obj.event_type == "SUPPORT_TICKET_CUSTOMER_REPLY"
        for obj in reply_session.added
    )

    closed_ticket = SupportTicket(
        id=uuid4(),
        ticket_number="TKT-BBBB2222",
        user_id=customer.user_id,
        status=TicketStatus.CLOSED,
        category=TicketCategory.GENERAL,
        priority=TicketPriority.LOW,
        subject="Old issue",
        description="Already closed.",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    with pytest.raises(ConflictException, match="Closed tickets"):
        await SupportTicketManager(_make_session(scalar_results=[closed_ticket])).add_message(
            ticket_id=closed_ticket.id,
            principal=customer,
            payload=SupportTicketMessageCreate(message="Reopen please"),
        )


@pytest.mark.asyncio
async def test_staff_public_reply_and_ticket_resolution() -> None:
    customer_id = uuid4()
    staff = _support_principal()
    ticket = SupportTicket(
        id=uuid4(),
        ticket_number="TKT-CCCC3333",
        user_id=customer_id,
        assigned_to=None,
        category=TicketCategory.REFUND,
        priority=TicketPriority.HIGH,
        status=TicketStatus.OPEN,
        subject="Refund ETA",
        description="When will my deposit refund arrive?",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    reply_session = _make_session(scalar_results=[ticket])
    await SupportTicketManager(reply_session).add_message(
        ticket_id=ticket.id,
        principal=staff,
        payload=SupportTicketMessageCreate(message="Refund has been initiated."),
    )
    assert ticket.assigned_to == staff.user_id
    assert ticket.status == TicketStatus.WAITING_CUSTOMER

    update_session = _make_session(scalar_results=[ticket, SimpleNamespace(id=staff.user_id)])
    updated = await SupportTicketManager(update_session).update_ticket(
        ticket_id=ticket.id,
        principal=staff,
        payload=SupportTicketUpdate(
            status=TicketStatus.RESOLVED,
            assigned_to=staff.user_id,
            resolution_note="Refund processed and settled.",
        ),
    )
    assert updated.status == TicketStatus.RESOLVED
    assert updated.resolved_at is not None
    assert updated.resolution_note == "Refund processed and settled."


@pytest.mark.asyncio
async def test_static_content_duplicate_slug_and_version_bump() -> None:
    admin = _content_admin_principal()
    existing = StaticContent(
        id=uuid4(),
        slug="terms-of-service",
        title="Terms of Service",
        summary="Legal summary",
        content="Original body",
        version=1,
        is_published=True,
        updated_by=admin.user_id,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    with pytest.raises(ConflictException, match="already exists"):
        await StaticContentManager(_make_session(scalar_results=[existing])).create_content(
            principal=admin,
            payload=StaticContentCreate(
                slug="terms-of-service",
                title="Terms",
                content="Duplicate",
            ),
        )

    updated = await StaticContentManager(_make_session(scalar_results=[existing])).update_content(
        slug="terms-of-service",
        principal=admin,
        payload=StaticContentUpdate(content="Updated legal body", summary=None),
    )
    assert updated.version == 2
    assert updated.summary is None
    assert updated.content == "Updated legal body"

    with pytest.raises(ResourceNotFoundException):
        await StaticContentManager(_make_session(scalar_results=[None])).get_by_slug(
            slug="missing-page",
            principal=None,
        )


@pytest.mark.asyncio
async def test_faq_manager_crud_for_admin() -> None:
    admin = _content_admin_principal()
    created = await FaqManager(_make_session()).create_faq(
        principal=admin,
        payload=FaqCreate(
            category="billing",
            question="How do security deposits work?",
            answer="Deposits are refunded within 3 business days after inspection.",
            display_order=1,
            is_published=True,
        ),
    )
    assert created.category == "BILLING"
    assert created.is_published is True

    stored = FaqItem(
        id=created.id,
        category=created.category,
        question=created.question,
        answer=created.answer,
        display_order=1,
        is_published=True,
        created_by=admin.user_id,
        updated_by=admin.user_id,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    updated = await FaqManager(_make_session(scalar_results=[stored])).update_faq(
        faq_id=stored.id,
        principal=admin,
        payload=FaqUpdate(is_published=False, display_order=5),
    )
    assert updated.is_published is False
    assert updated.display_order == 5

    del_session = _make_session(scalar_results=[stored])
    await FaqManager(del_session).delete_faq(faq_id=stored.id, principal=admin)
    del_session.delete.assert_awaited_once_with(stored)


def test_content_endpoints_are_read_only_for_customers_and_public() -> None:
    customer = _customer_principal()
    admin = _content_admin_principal()
    faq_row = FaqItem(
        id=uuid4(),
        category="GENERAL",
        question="What documents do I need?",
        answer="A valid driving license and government ID.",
        display_order=0,
        is_published=True,
        created_by=admin.user_id,
        updated_by=admin.user_id,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    content_row = StaticContent(
        id=uuid4(),
        slug="privacy-policy",
        title="Privacy Policy",
        summary="How we handle data",
        content="Full policy text.",
        version=1,
        is_published=True,
        updated_by=admin.user_id,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    mock_session = _make_session(scalar_results=[1, 1], scalars_results=[[faq_row], [content_row]])

    def _override_db():
        yield mock_session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_optional_principal] = lambda: customer
    app.dependency_overrides[get_current_principal] = lambda: customer

    try:
        with TestClient(app) as client:
            faq_list = client.get("/api/v1/faqs?include_unpublished=true")
            assert faq_list.status_code == 200
            assert faq_list.json()["total"] == 1

            content_list = client.get("/api/v1/static-content?include_unpublished=true")
            assert content_list.status_code == 200
            assert content_list.json()["items"][0]["slug"] == "privacy-policy"

            assert (
                client.post(
                    "/api/v1/faqs",
                    json={"question": "Customer hack?", "answer": "Blocked"},
                ).status_code
                == 403
            )
            assert (
                client.patch(f"/api/v1/faqs/{faq_row.id}", json={"is_published": False}).status_code
                == 403
            )
            assert client.delete(f"/api/v1/faqs/{faq_row.id}").status_code == 403

            assert (
                client.post(
                    "/api/v1/static-content",
                    json={"slug": "hack", "title": "Hack", "content": "Blocked"},
                ).status_code
                == 403
            )
            assert (
                client.patch(
                    "/api/v1/static-content/privacy-policy",
                    json={"title": "Edited"},
                ).status_code
                == 403
            )
            assert client.delete("/api/v1/static-content/privacy-policy").status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_support_and_content_routes_registered_in_openapi() -> None:
    paths = app.openapi()["paths"]
    expected = {
        "/api/v1/support/tickets",
        "/api/v1/support/tickets/my",
        "/api/v1/support/tickets/{ticket_id}",
        "/api/v1/support/tickets/{ticket_id}/messages",
        "/api/v1/faqs",
        "/api/v1/faqs/{faq_id}",
        "/api/v1/static-content",
        "/api/v1/static-content/{slug}",
    }
    assert expected.issubset(set(paths))


@pytest.mark.asyncio
async def test_seed_content_validates_and_inserts_idempotently() -> None:
    for page in INITIAL_STATIC_CONTENTS:
        validated_page = StaticContentCreate(**page)
        assert validated_page.slug == page["slug"]
    for faq in INITIAL_FAQS:
        validated_faq = FaqCreate(**faq)
        assert validated_faq.category == faq["category"]

    empty_session = _make_session(scalars_results=[[], []])
    created_pages, created_faqs = await seed_content(empty_session)
    assert created_pages == len(INITIAL_STATIC_CONTENTS)
    assert created_faqs == len(INITIAL_FAQS)

    existing_session = _make_session(
        scalars_results=[
            [INITIAL_STATIC_CONTENTS[0]["slug"]],
            [INITIAL_FAQS[0]["question"], INITIAL_FAQS[1]["question"]],
        ]
    )
    pages_added, faqs_added = await seed_content(existing_session)
    assert pages_added == len(INITIAL_STATIC_CONTENTS) - 1
    assert faqs_added == len(INITIAL_FAQS) - 2
