import enum
from datetime import date
from typing import Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from app.models.fleet_model import RentalMode


class VehicleImageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    vehicle_id: UUID
    image_url: str
    is_primary: bool
    display_order: int


class VehicleDocumentStatus(enum.StrEnum):
    PENDING = "PENDING"
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"


class VehicleDocumentStatusUpdate(BaseModel):
    verification_status: VehicleDocumentStatus


class VehicleDocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    vehicle_id: UUID
    document_type: str
    document_number: str | None
    file_url: str
    issued_at: date | None
    expires_at: date | None
    verification_status: str

    @field_serializer("document_number")
    def mask_document_number(self, value: str | None) -> str | None:
        return "••••" if value else None


class VehicleRentalOptionReplace(BaseModel):
    modes: list[RentalMode] = Field(min_length=1, max_length=2)

    @field_validator("modes")
    @classmethod
    def unique_modes(cls, value: list[RentalMode]) -> list[RentalMode]:
        if len(set(value)) != len(value):
            raise ValueError("Rental modes must be unique")
        return value


class VehicleRentalOptionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    vehicle_id: UUID
    rental_mode: RentalMode


class DriverVerificationStatus(enum.StrEnum):
    PENDING = "PENDING"
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"


class DriverCreate(BaseModel):
    user_id: UUID
    branch_id: UUID
    license_number: str = Field(min_length=1, max_length=100)
    license_expiry_date: date
    experience_years: int = Field(default=0, ge=0, le=80)

    @field_validator("license_number")
    @classmethod
    def normalize_license(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("License number cannot be blank")
        return normalized


class DriverUpdate(BaseModel):
    branch_id: UUID | None = None
    license_number: str | None = Field(default=None, min_length=1, max_length=100)
    license_expiry_date: date | None = None
    experience_years: int | None = Field(default=None, ge=0, le=80)
    is_active: bool | None = None

    @field_validator("license_number")
    @classmethod
    def normalize_optional_license(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("License number cannot be blank")
        return normalized

    @model_validator(mode="after")
    def reject_null_required_fields(self) -> Self:
        required = {
            "branch_id",
            "license_number",
            "license_expiry_date",
            "experience_years",
            "is_active",
        }
        for field in self.model_fields_set & required:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class DriverVerificationUpdate(BaseModel):
    verification_status: DriverVerificationStatus


class DriverResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    branch_id: UUID
    license_number: str
    license_expiry_date: date
    experience_years: int
    verification_status: DriverVerificationStatus
    is_active: bool

    @field_serializer("license_number")
    def mask_license_number(self, value: str) -> str:
        return "••••"


class DriverPage(BaseModel):
    items: list[DriverResponse]
    total: int
    page: int
    page_size: int
