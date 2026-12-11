from __future__ import annotations

import enum
from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class InspectionType(enum.StrEnum):
    PRE_PICKUP = "PRE_PICKUP"
    POST_RETURN = "POST_RETURN"


class VehicleInspection(Base):
    __tablename__ = "vehicle_inspections"
    __table_args__ = (
        CheckConstraint("fuel_level BETWEEN 0 AND 100", name="fuel_level_range"),
        CheckConstraint("odometer_reading >= 0", name="odometer_nonnegative"),
        CheckConstraint("damage_fee >= 0", name="damage_fee_nonnegative"),
        UniqueConstraint("booking_id", "inspection_type", name="uq_inspection_booking_type"),
        Index("ix_vehicle_inspections_vehicle_created_at", "vehicle_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    booking_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("bookings.id", ondelete="RESTRICT"), nullable=False
    )
    vehicle_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("vehicles.id", ondelete="RESTRICT"), nullable=False
    )
    inspected_by: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    inspection_type: Mapped[InspectionType] = mapped_column(
        Enum(
            InspectionType,
            name="inspection_type",
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
    )
    fuel_level: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    odometer_reading: Mapped[int] = mapped_column(Integer, nullable=False)
    damage_description: Mapped[str | None] = mapped_column(Text)
    damage_fee: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    photos: Mapped[list[InspectionPhoto]] = relationship(
        back_populates="inspection", cascade="all, delete-orphan"
    )


class InspectionPhoto(Base):
    __tablename__ = "inspection_photos"
    __table_args__ = (Index("ix_inspection_photos_inspection_id", "inspection_id"),)

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    inspection_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("vehicle_inspections.id", ondelete="CASCADE"),
        nullable=False,
    )
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    image_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500))
    inspection: Mapped[VehicleInspection] = relationship(back_populates="photos")
