from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.inspection_model import InspectionType


class InspectionCreate(BaseModel):
    booking_id: UUID
    inspection_type: InspectionType
    fuel_level: Decimal = Field(ge=0, le=100, max_digits=5, decimal_places=2)
    odometer_reading: int = Field(ge=0)
    damage_description: str | None = Field(default=None, max_length=4000)
    damage_fee: Decimal = Field(default=Decimal("0.00"), ge=0, max_digits=12, decimal_places=2)


class InspectionPhotoResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    inspection_id: UUID
    image_url: str
    description: str | None


class InspectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    booking_id: UUID
    vehicle_id: UUID
    inspected_by: UUID
    inspection_type: InspectionType
    fuel_level: Decimal
    odometer_reading: int
    damage_description: str | None
    damage_fee: Decimal
    created_at: datetime


class InspectionDetailResponse(InspectionResponse):
    photos: list[InspectionPhotoResponse]
