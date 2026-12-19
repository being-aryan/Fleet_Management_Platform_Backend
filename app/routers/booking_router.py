from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.utils.pricing import BOOKING_ADDON_CATALOG
from app.core.authorization import AuthenticatedPrincipal, get_current_principal
from app.core.exceptions import AuthorizationException
from app.database.session import get_db
from app.managers.booking_manager import BookingManager
from app.managers.payment_manager import PaymentManager
from app.models.booking_model import BookingStatus
from app.schemas.booking_schema import (
    BookingAddonCatalogItem,
    BookingAddonQuoteItem,
    BookingAddonResponse,
    BookingCancelRequest,
    BookingCreateRequest,
    BookingExtendRequest,
    BookingListResponse,
    BookingQuoteRequest,
    BookingQuoteResponse,
    BookingResponse,
    BookingStatusHistoryResponse,
    DriverAssignmentRequest,
    DriverAssignmentResponse,
)
from app.schemas.payment_schema import BookingCheckoutRequest, RefundPreviewResponse

router = APIRouter(prefix="/bookings", tags=["bookings"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CurrentPrincipal = Annotated[AuthenticatedPrincipal, Depends(get_current_principal)]


def require_any_permission(principal: AuthenticatedPrincipal, *permissions: str) -> None:
    if "*:*" not in principal.permissions and not principal.permissions.intersection(permissions):
        raise AuthorizationException("You do not have permission to perform this action")


@router.get("/addons", response_model=list[BookingAddonCatalogItem])
async def list_booking_addon_catalog() -> list[BookingAddonCatalogItem]:
    return [
        BookingAddonCatalogItem(
            code=entry.code,
            name=entry.name,
            description=entry.description,
            unit_price=entry.unit_price,
        )
        for entry in BOOKING_ADDON_CATALOG.values()
    ]


@router.post("/quote", response_model=BookingQuoteResponse)
async def quote_booking(
    data: BookingQuoteRequest,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> BookingQuoteResponse:
    require_any_permission(principal, "bookings:create", "bookings:manage")
    price = await BookingManager(session).quote(data, customer_id=principal.user_id)
    return BookingQuoteResponse(
        vehicle_id=data.vehicle_id,
        rental_type=data.rental_type,
        start_datetime=data.start_datetime,
        end_datetime=data.end_datetime,
        billing_unit=price.billing_unit,
        billable_units=price.billable_units,
        rental_amount=price.rental_amount,
        addons_amount=price.addons_amount,
        addons=[
            BookingAddonQuoteItem(
                code=line.code,
                addon_name=line.name,
                quantity=line.quantity,
                unit_price=line.unit_price,
                total_price=line.total_price,
            )
            for line in price.addon_lines
        ],
        driver_fee_amount=price.driver_fee_amount,
        discount_amount=price.discount_amount,
        tax_amount=price.tax_amount,
        security_deposit_amount=price.security_deposit_amount,
        total_amount=price.total_amount,
        pricing_snapshot=price.snapshot,
    )


@router.post("", response_model=BookingResponse, status_code=status.HTTP_201_CREATED)
async def create_booking(
    data: BookingCreateRequest,
    session: DatabaseSession,
    principal: CurrentPrincipal,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)],
) -> BookingResponse:
    require_any_permission(principal, "bookings:create", "bookings:manage")
    if data.initiate_checkout:
        require_any_permission(principal, "payments:create_own", "payments:manage")
    booking, _ = await BookingManager(session).create(
        customer_id=principal.user_id,
        data=data,
        idempotency_key=idempotency_key,
    )
    response = BookingResponse.model_validate(booking)
    if data.initiate_checkout and booking.booking_status == BookingStatus.PENDING:
        checkout_key = sha256(f"booking:{idempotency_key}".encode()).hexdigest()
        can_manage = "payments:manage" in principal.permissions or "*:*" in principal.permissions
        response.checkout = await PaymentManager(session).create_booking_checkout(
            booking_id=booking.id,
            customer_id=None if can_manage else principal.user_id,
            actor_id=principal.user_id,
            data=BookingCheckoutRequest(
                success_url=data.checkout_success_url,
                cancel_url=data.checkout_cancel_url,
            ),
            idempotency_key=checkout_key,
        )
    return response


@router.get("/my", response_model=BookingListResponse)
async def list_my_bookings(
    session: DatabaseSession,
    principal: CurrentPrincipal,
    search: Annotated[str | None, Query(max_length=120)] = None,
    booking_status: BookingStatus | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> BookingListResponse:
    require_any_permission(
        principal, "bookings:read_own", "bookings:read_assigned", "bookings:manage"
    )
    can_read_own = bool(
        principal.permissions.intersection({"bookings:read_own", "bookings:manage", "*:*"})
    )
    bookings, total = await BookingManager(session).list_bookings(
        customer_id=principal.user_id if can_read_own else None,
        assigned_driver_user_id=None if can_read_own else principal.user_id,
        offset=(page - 1) * page_size,
        limit=page_size,
        search=search,
        booking_status=booking_status,
    )
    return BookingListResponse(
        items=[BookingResponse.model_validate(booking) for booking in bookings], total=total
    )


@router.get("", response_model=BookingListResponse)
async def list_all_bookings(
    session: DatabaseSession,
    principal: CurrentPrincipal,
    search: Annotated[str | None, Query(max_length=120)] = None,
    booking_status: BookingStatus | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> BookingListResponse:
    require_any_permission(principal, "bookings:read", "bookings:manage")
    bookings, total = await BookingManager(session).list_bookings(
        customer_id=None,
        offset=(page - 1) * page_size,
        limit=page_size,
        search=search,
        booking_status=booking_status,
    )
    return BookingListResponse(
        items=[BookingResponse.model_validate(booking) for booking in bookings], total=total
    )


@router.get("/{booking_id}", response_model=BookingResponse)
async def get_booking(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> BookingResponse:
    require_any_permission(
        principal, "bookings:read_own", "bookings:read_assigned", "bookings:read", "bookings:manage"
    )
    can_read_all = bool(
        principal.permissions.intersection({"bookings:read", "bookings:manage", "*:*"})
    )
    only_assigned = not can_read_all and "bookings:read_own" not in principal.permissions
    booking = await BookingManager(session).get_booking(
        booking_id=booking_id,
        customer_id=None if (can_read_all or only_assigned) else principal.user_id,
        assigned_driver_user_id=principal.user_id if only_assigned else None,
    )
    return BookingResponse.model_validate(booking)


@router.get("/{booking_id}/history", response_model=list[BookingStatusHistoryResponse])
async def get_booking_history(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> list[BookingStatusHistoryResponse]:
    require_any_permission(
        principal, "bookings:read_own", "bookings:read_assigned", "bookings:read", "bookings:manage"
    )
    can_read_all = bool(
        principal.permissions.intersection({"bookings:read", "bookings:manage", "*:*"})
    )
    only_assigned = not can_read_all and "bookings:read_own" not in principal.permissions
    history = await BookingManager(session).get_history(
        booking_id=booking_id,
        customer_id=None if (can_read_all or only_assigned) else principal.user_id,
        assigned_driver_user_id=principal.user_id if only_assigned else None,
    )
    return [BookingStatusHistoryResponse.model_validate(item) for item in history]


@router.get("/{booking_id}/addons", response_model=list[BookingAddonResponse])
async def get_booking_addons(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> list[BookingAddonResponse]:
    require_any_permission(principal, "bookings:read_own", "bookings:read", "bookings:manage")
    can_read_all = bool(
        principal.permissions.intersection({"bookings:read", "bookings:manage", "*:*"})
    )
    addons = await BookingManager(session).list_booking_addons(
        booking_id=booking_id,
        customer_id=None if can_read_all else principal.user_id,
    )
    return [BookingAddonResponse.model_validate(item) for item in addons]


@router.post("/{booking_id}/extend", response_model=BookingResponse)
async def extend_booking(
    booking_id: UUID,
    data: BookingExtendRequest,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> BookingResponse:
    require_any_permission(principal, "bookings:update_own", "bookings:manage")
    can_manage = "bookings:manage" in principal.permissions or "*:*" in principal.permissions
    booking = await BookingManager(session).extend(
        booking_id=booking_id,
        customer_id=None if can_manage else principal.user_id,
        actor_id=principal.user_id,
        new_end_datetime=data.new_end_datetime,
        reason=data.reason,
    )
    return BookingResponse.model_validate(booking)


@router.get("/{booking_id}/refund-preview", response_model=RefundPreviewResponse)
async def preview_booking_refund(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> RefundPreviewResponse:
    require_any_permission(principal, "bookings:read_own", "bookings:read", "bookings:manage")
    can_manage = bool(
        principal.permissions.intersection({"bookings:manage", "payments:manage", "*:*"})
    )
    can_read_all = can_manage or "bookings:read" in principal.permissions
    return await PaymentManager(session).get_refund_preview(
        booking_id=booking_id,
        customer_id=None if can_read_all else principal.user_id,
        is_admin=can_manage,
    )


@router.post("/{booking_id}/cancel", response_model=BookingResponse)
async def cancel_booking(
    booking_id: UUID,
    data: BookingCancelRequest,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> BookingResponse:
    require_any_permission(principal, "bookings:update_own", "bookings:manage")
    can_manage = "bookings:manage" in principal.permissions or "*:*" in principal.permissions
    booking = await PaymentManager(session).cancel_booking(
        booking_id=booking_id,
        customer_id=None if can_manage else principal.user_id,
        actor_id=principal.user_id,
        reason=data.reason,
    )
    return BookingResponse.model_validate(booking)


@router.post(
    "/{booking_id}/assign-driver",
    response_model=DriverAssignmentResponse,
)
async def assign_driver(
    booking_id: UUID,
    data: DriverAssignmentRequest,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> DriverAssignmentResponse:
    require_any_permission(principal, "bookings:manage")
    manager = BookingManager(session)
    assignment = await manager.assign_driver(booking_id=booking_id, driver_id=data.driver_id)
    return DriverAssignmentResponse.model_validate(assignment)


@router.post("/{booking_id}/pickup", response_model=BookingResponse)
async def record_booking_pickup(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> BookingResponse:
    require_any_permission(principal, "bookings:manage")
    booking = await BookingManager(session).pickup(
        booking_id=booking_id,
        actor_id=principal.user_id,
    )
    return BookingResponse.model_validate(booking)


@router.post("/{booking_id}/return", response_model=BookingResponse)
async def record_booking_return(
    booking_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> BookingResponse:
    require_any_permission(principal, "bookings:manage")
    booking = await BookingManager(session).return_vehicle(
        booking_id=booking_id,
        actor_id=principal.user_id,
    )
    return BookingResponse.model_validate(booking)
