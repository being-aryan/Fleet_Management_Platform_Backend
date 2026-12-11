from datetime import datetime
from decimal import Decimal
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.booking_model import (
    BookingStatus,
    DriverAssignmentStatus,
    PaymentStatus,
    RentalType,
)
from app.schemas.payment_schema import CheckoutSessionResponse, _validate_redirect_url


class BookingAddonSelection(BaseModel):
    addon_code: str = Field(min_length=2, max_length=64)
    quantity: int = Field(default=1, ge=1, le=20)


class BookingAddonCatalogItem(BaseModel):
    code: str
    name: str
    description: str
    unit_price: Decimal


class BookingAddonQuoteItem(BaseModel):
    code: str
    addon_name: str
    quantity: int
    unit_price: Decimal
    total_price: Decimal


class BookingAddonResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    booking_id: UUID
    addon_name: str
    quantity: int
    unit_price: Decimal
    total_price: Decimal


class BookingQuoteRequest(BaseModel):
    vehicle_id: UUID
    pickup_branch_id: UUID
    dropoff_branch_id: UUID
    rental_type: RentalType
    start_datetime: datetime
    end_datetime: datetime
    addons: list[BookingAddonSelection] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if self.start_datetime.tzinfo is None or self.end_datetime.tzinfo is None:
            raise ValueError("Booking times must include a timezone")
        if self.start_datetime >= self.end_datetime:
            raise ValueError("end_datetime must be after start_datetime")
        seen_codes: set[str] = set()
        for addon in self.addons:
            normalized = addon.addon_code.strip().upper()
            if normalized in seen_codes:
                raise ValueError(f"Duplicate add-on code: {normalized}")
            seen_codes.add(normalized)
        return self


class BookingQuoteResponse(BaseModel):
    vehicle_id: UUID
    currency: str = "INR"
    rental_type: RentalType
    start_datetime: datetime
    end_datetime: datetime
    billing_unit: str
    billable_units: int
    rental_amount: Decimal
    addons_amount: Decimal
    addons: list[BookingAddonQuoteItem] = Field(default_factory=list)
    driver_fee_amount: Decimal
    discount_amount: Decimal
    tax_amount: Decimal
    security_deposit_amount: Decimal
    total_amount: Decimal
    pricing_snapshot: dict[str, object]


class BookingExtendRequest(BaseModel):
    new_end_datetime: datetime
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_extension(self) -> Self:
        if self.new_end_datetime.tzinfo is None:
            raise ValueError("Extension time must include a timezone")
        return self


class BookingCreateRequest(BookingQuoteRequest):
    payment_method_id: UUID
    initiate_checkout: bool = False
    checkout_success_url: str | None = None
    checkout_cancel_url: str | None = None

    @field_validator("checkout_success_url", "checkout_cancel_url")
    @classmethod
    def validate_checkout_urls(cls, value: str | None) -> str | None:
        return _validate_redirect_url(value)


class BookingCancelRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class DriverAssignmentRequest(BaseModel):
    driver_id: UUID


class DriverAssignmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    booking_id: UUID
    driver_id: UUID
    assigned_at: datetime
    released_at: datetime | None
    assignment_status: DriverAssignmentStatus


class BookingStatusHistoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    booking_id: UUID
    old_status: BookingStatus | None
    new_status: BookingStatus
    changed_by: UUID | None
    reason: str | None
    created_at: datetime


class BookingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    booking_reference: str
    customer_id: UUID
    vehicle_id: UUID
    pickup_branch_id: UUID
    dropoff_branch_id: UUID
    payment_method_id: UUID | None
    rental_type: RentalType
    start_datetime: datetime
    end_datetime: datetime
    actual_pickup_at: datetime | None
    actual_return_at: datetime | None
    currency: str
    rental_amount: Decimal
    addons_amount: Decimal
    driver_fee_amount: Decimal
    discount_amount: Decimal
    tax_amount: Decimal
    security_deposit_amount: Decimal
    total_amount: Decimal
    booking_status: BookingStatus
    payment_status: PaymentStatus
    expires_at: datetime | None
    cancelled_at: datetime | None
    cancellation_reason: str | None
    created_at: datetime
    updated_at: datetime
    checkout: CheckoutSessionResponse | None = None


class BookingListResponse(BaseModel):
    items: list[BookingResponse]
    total: int
