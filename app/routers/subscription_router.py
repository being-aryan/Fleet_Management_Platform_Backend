from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import (
    AuthenticatedPrincipal,
    get_current_principal,
    get_optional_principal,
    require_any_permission,
)
from app.core.exceptions import AuthenticationException
from app.database.session import get_db
from app.managers.subscription_manager import SubscriptionManager
from app.models.payment_model import SubscriptionStatus
from app.schemas.payment_schema import (
    AdminSubscriptionCancelRequest,
    BillingPortalRequest,
    BillingPortalResponse,
    CustomerSubscriptionPage,
    CustomerSubscriptionResponse,
    SubscriptionCancelRequest,
    SubscriptionChangePlanRequest,
    SubscriptionCheckoutRequest,
    SubscriptionCheckoutResponse,
    SubscriptionPlanCreate,
    SubscriptionPlanResponse,
    SubscriptionPlanUpdate,
    SubscriptionRetryPaymentResponse,
)

router = APIRouter(prefix="/subscriptions", tags=["subscriptions"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CurrentPrincipal = Annotated[AuthenticatedPrincipal, Depends(get_current_principal)]
OptionalPrincipal = Annotated[AuthenticatedPrincipal | None, Depends(get_optional_principal)]


@router.get("/plans", response_model=list[SubscriptionPlanResponse])
async def list_subscription_plans(
    session: DatabaseSession,
    principal: OptionalPrincipal,
    active_only: bool = True,
    search: Annotated[str | None, Query(max_length=120)] = None,
) -> list[SubscriptionPlanResponse]:
    if not active_only:
        if principal is None:
            raise AuthenticationException("Authentication is required to view inactive plans")
        require_any_permission(principal, "subscriptions:manage", "payments:manage")
    plans = await SubscriptionManager(session).list_plans(active_only=active_only, search=search)
    return [SubscriptionPlanResponse.model_validate(plan) for plan in plans]


@router.post(
    "/plans",
    response_model=SubscriptionPlanResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_subscription_plan(
    data: SubscriptionPlanCreate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> SubscriptionPlanResponse:
    require_any_permission(principal, "subscriptions:manage", "payments:manage")
    plan = await SubscriptionManager(session).create_plan(actor_id=principal.user_id, data=data)
    return SubscriptionPlanResponse.model_validate(plan)


@router.patch("/plans/{plan_id}", response_model=SubscriptionPlanResponse)
async def update_subscription_plan(
    plan_id: UUID,
    data: SubscriptionPlanUpdate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> SubscriptionPlanResponse:
    require_any_permission(principal, "subscriptions:manage", "payments:manage")
    plan = await SubscriptionManager(session).update_plan(
        plan_id=plan_id, actor_id=principal.user_id, data=data
    )
    return SubscriptionPlanResponse.model_validate(plan)


@router.post(
    "/checkout",
    response_model=SubscriptionCheckoutResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_subscription_checkout(
    data: SubscriptionCheckoutRequest,
    session: DatabaseSession,
    principal: CurrentPrincipal,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)],
) -> SubscriptionCheckoutResponse:
    require_any_permission(
        principal, "payments:create_own", "subscriptions:manage", "payments:manage"
    )
    return await SubscriptionManager(session).create_checkout(
        user_id=principal.user_id,
        data=data,
        idempotency_key=idempotency_key,
    )


@router.get("/my", response_model=CustomerSubscriptionPage)
async def list_my_subscriptions(
    session: DatabaseSession,
    principal: CurrentPrincipal,
    sub_status: Annotated[SubscriptionStatus | None, Query(alias="status")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> CustomerSubscriptionPage:
    require_any_permission(
        principal, "payments:read_own", "subscriptions:manage", "payments:manage"
    )
    rows, total = await SubscriptionManager(session).list_subscriptions(
        user_id=principal.user_id,
        status=sub_status,
        page=page,
        page_size=page_size,
    )
    return CustomerSubscriptionPage(
        items=[CustomerSubscriptionResponse.model_validate(item) for item in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/my/cancel", response_model=CustomerSubscriptionResponse)
async def cancel_my_subscription(
    session: DatabaseSession,
    principal: CurrentPrincipal,
    data: SubscriptionCancelRequest | None = None,
) -> CustomerSubscriptionResponse:
    require_any_permission(
        principal, "payments:create_own", "subscriptions:manage", "payments:manage"
    )
    payload = data or SubscriptionCancelRequest()
    sub = await SubscriptionManager(session).cancel_my_subscription(
        user_id=principal.user_id,
        immediate=payload.immediate,
    )
    return CustomerSubscriptionResponse.model_validate(sub)


@router.post("/my/portal", response_model=BillingPortalResponse)
async def create_my_billing_portal(
    session: DatabaseSession,
    principal: CurrentPrincipal,
    data: BillingPortalRequest | None = None,
) -> BillingPortalResponse:
    require_any_permission(
        principal, "payments:create_own", "subscriptions:manage", "payments:manage"
    )
    return await SubscriptionManager(session).create_billing_portal(
        user_id=principal.user_id,
        data=data or BillingPortalRequest(),
    )


@router.get("", response_model=CustomerSubscriptionPage)
async def list_all_subscriptions(
    session: DatabaseSession,
    principal: CurrentPrincipal,
    sub_status: Annotated[SubscriptionStatus | None, Query(alias="status")] = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> CustomerSubscriptionPage:
    require_any_permission(principal, "subscriptions:manage", "payments:manage")
    rows, total = await SubscriptionManager(session).list_subscriptions(
        user_id=None,
        status=sub_status,
        search=search,
        page=page,
        page_size=page_size,
    )
    return CustomerSubscriptionPage(
        items=[CustomerSubscriptionResponse.model_validate(item) for item in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/my/change-plan", response_model=CustomerSubscriptionResponse)
async def change_my_subscription_plan(
    data: SubscriptionChangePlanRequest,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> CustomerSubscriptionResponse:
    require_any_permission(
        principal, "payments:create_own", "subscriptions:manage", "payments:manage"
    )
    sub = await SubscriptionManager(session).change_my_plan(user_id=principal.user_id, data=data)
    return CustomerSubscriptionResponse.model_validate(sub)


@router.post("/my/resume", response_model=CustomerSubscriptionResponse)
async def resume_my_subscription(
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> CustomerSubscriptionResponse:
    require_any_permission(
        principal, "payments:create_own", "subscriptions:manage", "payments:manage"
    )
    sub = await SubscriptionManager(session).resume_my_subscription(user_id=principal.user_id)
    return CustomerSubscriptionResponse.model_validate(sub)


@router.post("/my/retry-payment", response_model=SubscriptionRetryPaymentResponse)
async def retry_my_subscription_payment(
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> SubscriptionRetryPaymentResponse:
    require_any_permission(
        principal, "payments:create_own", "subscriptions:manage", "payments:manage"
    )
    return await SubscriptionManager(session).retry_my_subscription_payment(
        user_id=principal.user_id
    )


@router.post("/{subscription_id}/sync", response_model=CustomerSubscriptionResponse)
async def sync_subscription(
    subscription_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> CustomerSubscriptionResponse:
    require_any_permission(principal, "subscriptions:manage", "payments:manage")
    sub = await SubscriptionManager(session).sync_subscription(
        subscription_id=subscription_id, actor_id=principal.user_id
    )
    return CustomerSubscriptionResponse.model_validate(sub)


@router.post("/{subscription_id}/cancel", response_model=CustomerSubscriptionResponse)
async def admin_cancel_subscription(
    subscription_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
    data: AdminSubscriptionCancelRequest | None = None,
) -> CustomerSubscriptionResponse:
    require_any_permission(principal, "subscriptions:manage", "payments:manage")
    sub = await SubscriptionManager(session).admin_cancel_subscription(
        subscription_id=subscription_id,
        actor_id=principal.user_id,
        data=data or AdminSubscriptionCancelRequest(),
    )
    return CustomerSubscriptionResponse.model_validate(sub)
