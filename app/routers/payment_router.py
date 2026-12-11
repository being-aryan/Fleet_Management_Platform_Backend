from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import (
    AuthenticatedPrincipal,
    get_current_principal,
    require_any_permission,
    require_permission,
)
from app.database.session import get_db
from app.managers.payment_manager import PaymentManager
from app.models.payment_model import PaymentTransactionStatus, PaymentType
from app.schemas.payment_schema import (
    AnomalyResolveRequest,
    BookingCheckoutRequest,
    CheckoutSessionResponse,
    CheckoutStatusResponse,
    DepositSettlementRequest,
    DepositSettlementResponse,
    OfflinePaymentRequest,
    OfflineRefundRequest,
    PaymentTransactionPage,
    PaymentTransactionResponse,
    RefundRequest,
)

router = APIRouter(prefix="/payments", tags=["payments"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CurrentPrincipal = Annotated[AuthenticatedPrincipal, Depends(get_current_principal)]
CanManagePayments = Depends(require_permission("payments:manage"))


def _can_manage_payments(principal: AuthenticatedPrincipal) -> bool:
    return "*:*" in principal.permissions or "payments:manage" in principal.permissions


@router.post(
    "/bookings/{booking_id}/checkout",
    response_model=CheckoutSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_booking_checkout(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)],
    data: BookingCheckoutRequest | None = None,
) -> CheckoutSessionResponse:
    require_any_permission(principal, "payments:create_own", "payments:manage")
    return await PaymentManager(session).create_booking_checkout(
        booking_id=booking_id,
        customer_id=None if _can_manage_payments(principal) else principal.user_id,
        actor_id=principal.user_id,
        data=data or BookingCheckoutRequest(),
        idempotency_key=idempotency_key,
    )


@router.post(
    "/bookings/{booking_id}/retry",
    response_model=CheckoutSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def retry_booking_checkout(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
    data: BookingCheckoutRequest | None = None,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=8, max_length=128)
    ] = None,
) -> CheckoutSessionResponse:
    require_any_permission(principal, "payments:create_own", "payments:manage")
    return await PaymentManager(session).retry_booking_checkout(
        booking_id=booking_id,
        customer_id=None if _can_manage_payments(principal) else principal.user_id,
        actor_id=principal.user_id,
        data=data or BookingCheckoutRequest(),
        idempotency_key=idempotency_key,
    )


@router.post(
    "/bookings/{booking_id}/balance-checkout",
    response_model=CheckoutSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_balance_checkout(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)],
    data: BookingCheckoutRequest | None = None,
) -> CheckoutSessionResponse:
    require_any_permission(principal, "payments:create_own", "payments:manage")
    return await PaymentManager(session).create_balance_checkout(
        booking_id=booking_id,
        customer_id=None if _can_manage_payments(principal) else principal.user_id,
        actor_id=principal.user_id,
        data=data or BookingCheckoutRequest(),
        idempotency_key=idempotency_key,
    )


@router.post(
    "/bookings/{booking_id}/offline",
    response_model=PaymentTransactionResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[CanManagePayments],
)
async def record_offline_booking_payment(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
    data: OfflinePaymentRequest | None = None,
) -> PaymentTransactionResponse:
    tx = await PaymentManager(session).record_offline_payment(
        booking_id=booking_id,
        actor_id=principal.user_id,
        data=data or OfflinePaymentRequest(),
    )
    return PaymentTransactionResponse.model_validate(tx)


@router.post(
    "/bookings/{booking_id}/deposit-settlement",
    response_model=DepositSettlementResponse,
    dependencies=[CanManagePayments],
)
async def settle_booking_deposit(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
    data: DepositSettlementRequest | None = None,
) -> DepositSettlementResponse:
    return await PaymentManager(session).settle_booking_deposit(
        booking_id=booking_id,
        actor_id=principal.user_id,
        data=data or DepositSettlementRequest(),
    )


@router.delete("/sessions/{session_id}", response_model=CheckoutStatusResponse)
async def abandon_checkout_session(
    session_id: str,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> CheckoutStatusResponse:
    require_any_permission(principal, "payments:create_own", "payments:manage")
    return await PaymentManager(session).abandon_checkout_session(
        session_id=session_id,
        user_id=None if _can_manage_payments(principal) else principal.user_id,
        actor_id=principal.user_id,
    )


@router.get("/checkout-status/{session_id}", response_model=CheckoutStatusResponse)
async def get_checkout_status(
    session_id: str,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> CheckoutStatusResponse:
    require_any_permission(principal, "payments:read_own", "payments:manage")
    return await PaymentManager(session).get_checkout_status(
        session_id=session_id,
        user_id=None if _can_manage_payments(principal) else principal.user_id,
    )


@router.post("/checkout-status/{session_id}/sync", response_model=CheckoutStatusResponse)
async def sync_checkout_status(
    session_id: str,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> CheckoutStatusResponse:
    require_any_permission(principal, "payments:read_own", "payments:create_own", "payments:manage")
    return await PaymentManager(session).sync_checkout_session(
        session_id=session_id,
        user_id=None if _can_manage_payments(principal) else principal.user_id,
    )


@router.get("/my", response_model=PaymentTransactionPage)
async def list_my_payments(
    session: DatabaseSession,
    principal: CurrentPrincipal,
    search: Annotated[str | None, Query(max_length=120)] = None,
    tx_status: Annotated[PaymentTransactionStatus | None, Query(alias="status")] = None,
    payment_type: PaymentType | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaymentTransactionPage:
    require_any_permission(principal, "payments:read_own", "payments:manage")
    rows, total = await PaymentManager(session).list_transactions(
        user_id=principal.user_id,
        search=search,
        status=tx_status,
        payment_type=payment_type,
        page=page,
        page_size=page_size,
    )
    return PaymentTransactionPage(
        items=[PaymentTransactionResponse.model_validate(item) for item in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("", response_model=PaymentTransactionPage, dependencies=[CanManagePayments])
async def list_all_payments(
    session: DatabaseSession,
    search: Annotated[str | None, Query(max_length=120)] = None,
    tx_status: Annotated[PaymentTransactionStatus | None, Query(alias="status")] = None,
    payment_type: PaymentType | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaymentTransactionPage:
    rows, total = await PaymentManager(session).list_transactions(
        user_id=None,
        search=search,
        status=tx_status,
        payment_type=payment_type,
        page=page,
        page_size=page_size,
    )
    return PaymentTransactionPage(
        items=[PaymentTransactionResponse.model_validate(item) for item in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/anomalies",
    response_model=PaymentTransactionPage,
    dependencies=[CanManagePayments],
)
async def list_payment_anomalies(
    session: DatabaseSession,
    include_resolved: bool = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaymentTransactionPage:
    rows, total = await PaymentManager(session).list_anomalies(
        include_resolved=include_resolved,
        page=page,
        page_size=page_size,
    )
    return PaymentTransactionPage(
        items=[PaymentTransactionResponse.model_validate(item) for item in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{transaction_id}", response_model=PaymentTransactionResponse)
async def get_payment_transaction(
    transaction_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> PaymentTransactionResponse:
    require_any_permission(principal, "payments:read_own", "payments:manage")
    tx = await PaymentManager(session).get_transaction(
        transaction_id, user_id=None if _can_manage_payments(principal) else principal.user_id
    )
    return PaymentTransactionResponse.model_validate(tx)


@router.post(
    "/{transaction_id}/refund",
    response_model=PaymentTransactionResponse,
    dependencies=[CanManagePayments],
)
async def refund_payment_transaction(
    transaction_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
    data: RefundRequest | None = None,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=8, max_length=128)
    ] = None,
) -> PaymentTransactionResponse:
    tx = await PaymentManager(session).refund_transaction(
        transaction_id=transaction_id,
        actor_id=principal.user_id,
        data=data or RefundRequest(),
        idempotency_key=idempotency_key,
    )
    return PaymentTransactionResponse.model_validate(tx)


@router.post(
    "/{transaction_id}/offline-refund",
    response_model=PaymentTransactionResponse,
    dependencies=[CanManagePayments],
)
async def record_offline_refund(
    transaction_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
    data: OfflineRefundRequest | None = None,
) -> PaymentTransactionResponse:
    tx = await PaymentManager(session).record_offline_refund(
        transaction_id=transaction_id,
        actor_id=principal.user_id,
        data=data or OfflineRefundRequest(),
    )
    return PaymentTransactionResponse.model_validate(tx)


@router.post(
    "/{transaction_id}/sync",
    response_model=PaymentTransactionResponse,
    dependencies=[CanManagePayments],
)
async def sync_payment_transaction(
    transaction_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> PaymentTransactionResponse:
    tx = await PaymentManager(session).sync_transaction(
        transaction_id=transaction_id,
        actor_id=principal.user_id,
    )
    return PaymentTransactionResponse.model_validate(tx)


@router.post(
    "/{transaction_id}/resolve-anomaly",
    response_model=PaymentTransactionResponse,
    dependencies=[CanManagePayments],
)
async def resolve_payment_anomaly(
    transaction_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
    data: AnomalyResolveRequest | None = None,
) -> PaymentTransactionResponse:
    tx = await PaymentManager(session).resolve_anomaly(
        transaction_id=transaction_id,
        actor_id=principal.user_id,
        data=data or AnomalyResolveRequest(),
    )
    return PaymentTransactionResponse.model_validate(tx)
