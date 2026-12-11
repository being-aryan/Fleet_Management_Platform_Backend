from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.managers.payment_manager import PaymentManager
from app.schemas.payment_schema import StripeWebhookAck

router = APIRouter(prefix="/webhooks", tags=["webhooks"], include_in_schema=False)
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]


@router.post("/stripe", response_model=StripeWebhookAck)
async def handle_stripe_webhook(
    request: Request,
    session: DatabaseSession,
    stripe_signature: Annotated[str | None, Header(alias="Stripe-Signature")] = None,
) -> StripeWebhookAck:
    payload = await request.body()
    return await PaymentManager(session).handle_webhook(
        payload=payload,
        signature_header=stripe_signature or "",
    )
