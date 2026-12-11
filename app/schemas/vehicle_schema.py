from datetime import datetime
from decimal import Decimal
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.booking_model import VehicleBlockType
from app.models.fleet_model import VehicleOperationalStatus


class VehicleCategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Category name cannot be blank")
        return normalized


class VehicleCategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    is_active: bool | None = None

    @model_validator(mode="after")
    def reject_null_required_fields(self) -> Self:
        for field in self.model_fields_set & {"name", "is_active"}:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class VehicleCategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    is_active: bool


class VehicleCreate(BaseModel):
    branch_id: UUID
    category_id: UUID
    registration_number: str = Field(min_length=1, max_length=32)
    vin: str | None = Field(default=None, max_length=32)
    brand: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=120)
    manufacturing_year: int = Field(ge=1886, le=2100)
    fuel_type: str = Field(min_length=1, max_length=40)
    transmission: str = Field(min_length=1, max_length=40)
    seating_capacity: int = Field(gt=0, le=100)
    price_per_hour: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    price_per_day: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    security_deposit: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    operational_status: VehicleOperationalStatus = VehicleOperationalStatus.AVAILABLE
    odometer_reading: int = Field(default=0, ge=0)

    @field_validator("registration_number", "vin", "brand", "model", "fuel_type", "transmission")
    @classmethod
    def normalize_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Field cannot be blank")
        return normalized


class VehicleUpdate(BaseModel):
    branch_id: UUID | None = None
    category_id: UUID | None = None
    registration_number: str | None = Field(default=None, min_length=1, max_length=32)
    vin: str | None = Field(default=None, max_length=32)
    brand: str | None = Field(default=None, min_length=1, max_length=100)
    model: str | None = Field(default=None, min_length=1, max_length=120)
    manufacturing_year: int | None = Field(default=None, ge=1886, le=2100)
    fuel_type: str | None = Field(default=None, min_length=1, max_length=40)
    transmission: str | None = Field(default=None, min_length=1, max_length=40)
    seating_capacity: int | None = Field(default=None, gt=0, le=100)
    price_per_hour: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    price_per_day: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    security_deposit: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    operational_status: VehicleOperationalStatus | None = None
    odometer_reading: int | None = Field(default=None, ge=0)

    @field_validator("registration_number", "vin", "brand", "model", "fuel_type", "transmission")
    @classmethod
    def normalize_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Field cannot be blank")
        return normalized

    @model_validator(mode="after")
    def reject_null_required_fields(self) -> Self:
        nullable_fields = {"vin"}
        for field in self.model_fields_set - nullable_fields:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class VehicleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    branch_id: UUID
    category_id: UUID
    registration_number: str
    vin: str | None
    brand: str
    model: str
    manufacturing_year: int
    fuel_type: str
    transmission: str
    seating_capacity: int
    price_per_hour: Decimal
    price_per_day: Decimal
    security_deposit: Decimal
    operational_status: VehicleOperationalStatus
    odometer_reading: int


class VehiclePage(BaseModel):
    items: list[VehicleResponse]
    total: int
    page: int
    page_size: int


class VehicleTimeBlockCreate(BaseModel):
    start_datetime: datetime
    end_datetime: datetime

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if self.start_datetime.tzinfo is None or self.end_datetime.tzinfo is None:
            raise ValueError("Block times must include a timezone")
        if self.start_datetime >= self.end_datetime:
            raise ValueError("end_datetime must be after start_datetime")
        return self


class VehicleTimeBlockResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    vehicle_id: UUID
    booking_id: UUID | None
    maintenance_id: UUID | None
    block_type: VehicleBlockType
    start_datetime: datetime
    end_datetime: datetime
    is_active: bool
    created_at: datetime
