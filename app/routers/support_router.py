from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import (
    AuthenticatedPrincipal,
    get_current_principal,
    require_any_permission,
    require_permission,
)
from app.database.session import get_db
from app.managers.support_manager import SupportTicketManager
from app.models.support_model import TicketCategory, TicketPriority, TicketStatus
from app.schemas.support_schema import (
    SupportTicketCreate,
    SupportTicketDetailResponse,
    SupportTicketMessageCreate,
    SupportTicketMessageResponse,
    SupportTicketPage,
    SupportTicketResponse,
    SupportTicketUpdate,
)

router = APIRouter(prefix="/support/tickets", tags=["support"])

DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CurrentPrincipal = Annotated[AuthenticatedPrincipal, Depends(get_current_principal)]
CanManageSupport = Depends(require_permission("support:manage"))


@router.post("", status_code=status.HTTP_201_CREATED, response_model=SupportTicketDetailResponse)
async def create_support_ticket(
    payload: SupportTicketCreate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> SupportTicketDetailResponse:
    require_any_permission(principal, "support:create_own", "support:manage")
    return await SupportTicketManager(session).create_ticket(
        principal=principal,
        payload=payload,
    )


@router.get("/my", response_model=SupportTicketPage)
async def list_my_support_tickets(
    session: DatabaseSession,
    principal: CurrentPrincipal,
    search: Annotated[str | None, Query(max_length=120)] = None,
    status_filter: Annotated[TicketStatus | None, Query(alias="status")] = None,
    category: TicketCategory | None = None,
    priority: TicketPriority | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SupportTicketPage:
    require_any_permission(principal, "support:read_own", "support:manage")
    return await SupportTicketManager(session).list_tickets(
        user_id=principal.user_id,
        search=search,
        status=status_filter,
        category=category,
        priority=priority,
        page=page,
        page_size=page_size,
    )


@router.get("", response_model=SupportTicketPage, dependencies=[CanManageSupport])
async def list_all_support_tickets(
    session: DatabaseSession,
    search: Annotated[str | None, Query(max_length=120)] = None,
    status_filter: Annotated[TicketStatus | None, Query(alias="status")] = None,
    category: TicketCategory | None = None,
    priority: TicketPriority | None = None,
    assigned_to: UUID | None = None,
    user_id: UUID | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SupportTicketPage:
    return await SupportTicketManager(session).list_tickets(
        user_id=user_id,
        search=search,
        status=status_filter,
        category=category,
        priority=priority,
        assigned_to=assigned_to,
        page=page,
        page_size=page_size,
    )


@router.get("/{ticket_id}", response_model=SupportTicketDetailResponse)
async def get_support_ticket_detail(
    ticket_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> SupportTicketDetailResponse:
    require_any_permission(principal, "support:read_own", "support:manage")
    return await SupportTicketManager(session).get_ticket_detail(
        ticket_id=ticket_id,
        principal=principal,
    )


@router.post(
    "/{ticket_id}/messages",
    status_code=status.HTTP_201_CREATED,
    response_model=SupportTicketMessageResponse,
)
async def add_support_ticket_message(
    ticket_id: UUID,
    payload: SupportTicketMessageCreate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> SupportTicketMessageResponse:
    require_any_permission(principal, "support:read_own", "support:create_own", "support:manage")
    return await SupportTicketManager(session).add_message(
        ticket_id=ticket_id,
        principal=principal,
        payload=payload,
    )


@router.patch("/{ticket_id}", response_model=SupportTicketResponse, dependencies=[CanManageSupport])
async def update_support_ticket(
    ticket_id: UUID,
    payload: SupportTicketUpdate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> SupportTicketResponse:
    return await SupportTicketManager(session).update_ticket(
        ticket_id=ticket_id,
        principal=principal,
        payload=payload,
    )
