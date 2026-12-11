from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import require_permission
from app.database.session import get_db
from app.managers.payment_method_manager import PaymentMethodManager
from app.schemas.payment_method_schema import (
    PaymentMethodCreate,
    PaymentMethodResponse,
    PaymentMethodStatusUpdate,
    PaymentMethodUpdate,
)

router = APIRouter(prefix="/payment-methods", tags=["payments"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CanManagePaymentMethods = Depends(require_permission("payments:manage"))


@router.get("", response_model=list[PaymentMethodResponse])
async def list_payment_methods(
    session: DatabaseSession,
    search: Annotated[str | None, Query(max_length=120)] = None,
) -> list[PaymentMethodResponse]:
    methods = await PaymentMethodManager(session).list_active(search=search)
    return [PaymentMethodResponse.model_validate(method) for method in methods]


@router.get("/{method_id}", response_model=PaymentMethodResponse)
async def get_payment_method(method_id: UUID, session: DatabaseSession) -> PaymentMethodResponse:
    method = await PaymentMethodManager(session).get_active(method_id)
    return PaymentMethodResponse.model_validate(method)


@router.post(
    "",
    response_model=PaymentMethodResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[CanManagePaymentMethods],
)
async def create_payment_method(
    data: PaymentMethodCreate, session: DatabaseSession
) -> PaymentMethodResponse:
    method = await PaymentMethodManager(session).create(data)
    return PaymentMethodResponse.model_validate(method)


@router.patch(
    "/{method_id}",
    response_model=PaymentMethodResponse,
    dependencies=[CanManagePaymentMethods],
)
async def update_payment_method(
    method_id: UUID,
    data: PaymentMethodUpdate,
    session: DatabaseSession,
) -> PaymentMethodResponse:
    method = await PaymentMethodManager(session).update(method_id, data)
    return PaymentMethodResponse.model_validate(method)


@router.patch(
    "/{method_id}/status",
    response_model=PaymentMethodResponse,
    dependencies=[CanManagePaymentMethods],
)
async def update_payment_method_status(
    method_id: UUID,
    data: PaymentMethodStatusUpdate,
    session: DatabaseSession,
) -> PaymentMethodResponse:
    method = await PaymentMethodManager(session).update_status(method_id, is_active=data.is_active)
    return PaymentMethodResponse.model_validate(method)
