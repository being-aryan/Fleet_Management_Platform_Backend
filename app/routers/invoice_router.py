from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import AuthenticatedPrincipal, get_current_principal
from app.core.exceptions import AuthorizationException
from app.database.session import get_db
from app.managers.invoice_manager import InvoiceManager
from app.schemas.invoice_schema import InvoiceResponse

router = APIRouter(tags=["invoices"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CurrentPrincipal = Annotated[AuthenticatedPrincipal, Depends(get_current_principal)]


def require_invoice_access(principal: AuthenticatedPrincipal) -> UUID | None:
    if "*:*" in principal.permissions or "invoices:manage" in principal.permissions:
        return None
    if "invoices:read_own" not in principal.permissions:
        raise AuthorizationException("You do not have permission to access invoices")
    return principal.user_id


@router.get("/bookings/{booking_id}/invoice", response_model=InvoiceResponse)
async def get_booking_invoice(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> InvoiceResponse:
    customer_id = require_invoice_access(principal)
    invoice = await InvoiceManager(session).get_or_issue_for_booking(
        booking_id,
        customer_id=customer_id,
    )
    return InvoiceResponse.model_validate(invoice)


@router.get("/invoices/{invoice_id}", response_model=InvoiceResponse)
async def get_invoice(
    invoice_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> InvoiceResponse:
    customer_id = require_invoice_access(principal)
    invoice = await InvoiceManager(session).get(invoice_id, customer_id=customer_id)
    return InvoiceResponse.model_validate(invoice)


@router.get("/invoices/{invoice_id}/download")
async def download_invoice(
    invoice_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> Response:
    customer_id = require_invoice_access(principal)
    manager = InvoiceManager(session)
    invoice = await manager.get(invoice_id, customer_id=customer_id)
    content = await manager.download(invoice)
    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{invoice.invoice_number}.pdf"',
            "Cache-Control": "private, no-store",
        },
    )
