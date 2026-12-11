from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class VehicleOperationalStatus(enum.StrEnum):
    AVAILABLE = "AVAILABLE"
    IN_SERVICE = "IN_SERVICE"
    INACTIVE = "INACTIVE"


class RentalMode(enum.StrEnum):
    SELF_DRIVE = "SELF_DRIVE"
    CHAUFFEUR = "CHAUFFEUR"


class Branch(Base):
    __tablename__ = "branches"
    __table_args__ = (
        CheckConstraint("latitude IS NULL OR latitude BETWEEN -90 AND 90", name="latitude_range"),
        CheckConstraint(
            "longitude IS NULL OR longitude BETWEEN -180 AND 180", name="longitude_range"
        ),
        CheckConstraint("turnaround_buffer_minutes >= 0", name="turnaround_buffer_nonnegative"),
        Index("ix_branches_city_is_active", "city", "is_active"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    city: Mapped[str] = mapped_column(String(120), nullable=False)
    state: Mapped[str] = mapped_column(String(120), nullable=False)
    country: Mapped[str] = mapped_column(String(120), nullable=False)
    address: Mapped[str] = mapped_column(String(500), nullable=False)
    postal_code: Mapped[str] = mapped_column(String(32), nullable=False)
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    turnaround_buffer_minutes: Mapped[int] = mapped_column(
        nullable=False, default=30, server_default=text("30")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    vehicles: Mapped[list[Vehicle]] = relationship(back_populates="branch")
    drivers: Mapped[list[Driver]] = relationship(back_populates="branch")


class VehicleCategory(Base):
    __tablename__ = "vehicle_categories"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(String(500))
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    vehicles: Mapped[list[Vehicle]] = relationship(back_populates="category")


class Vehicle(Base):
    __tablename__ = "vehicles"
    __table_args__ = (
        CheckConstraint("manufacturing_year >= 1886", name="manufacturing_year_valid"),
        CheckConstraint("seating_capacity > 0", name="seating_capacity_positive"),
        CheckConstraint("price_per_hour >= 0", name="price_per_hour_nonnegative"),
        CheckConstraint("price_per_day >= 0", name="price_per_day_nonnegative"),
        CheckConstraint("security_deposit >= 0", name="security_deposit_nonnegative"),
        CheckConstraint("odometer_reading >= 0", name="odometer_nonnegative"),
        Index(
            "uq_vehicles_registration_number_active",
            "registration_number",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "uq_vehicles_vin_active",
            "vin",
            unique=True,
            postgresql_where=text("vin IS NOT NULL AND deleted_at IS NULL"),
        ),
        Index("ix_vehicles_branch_status", "branch_id", "operational_status"),
        Index("ix_vehicles_category_status", "category_id", "operational_status"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    branch_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    category_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("vehicle_categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    registration_number: Mapped[str] = mapped_column(String(32), nullable=False)
    vin: Mapped[str | None] = mapped_column(String(32))
    brand: Mapped[str] = mapped_column(String(100), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    manufacturing_year: Mapped[int] = mapped_column(nullable=False)
    fuel_type: Mapped[str] = mapped_column(String(40), nullable=False)
    transmission: Mapped[str] = mapped_column(String(40), nullable=False)
    seating_capacity: Mapped[int] = mapped_column(nullable=False)
    price_per_hour: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    price_per_day: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    security_deposit: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    operational_status: Mapped[VehicleOperationalStatus] = mapped_column(
        Enum(
            VehicleOperationalStatus,
            name="vehicle_operational_status",
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=VehicleOperationalStatus.AVAILABLE,
        server_default=VehicleOperationalStatus.AVAILABLE.value,
    )
    odometer_reading: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default=text("0")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    branch: Mapped[Branch] = relationship(back_populates="vehicles")
    category: Mapped[VehicleCategory] = relationship(back_populates="vehicles")
    images: Mapped[list[VehicleImage]] = relationship(
        back_populates="vehicle", cascade="all, delete-orphan"
    )
    documents: Mapped[list[VehicleDocument]] = relationship(
        back_populates="vehicle", cascade="all, delete-orphan"
    )
    rental_options: Mapped[list[VehicleRentalOption]] = relationship(
        back_populates="vehicle", cascade="all, delete-orphan"
    )


class VehicleImage(Base):
    __tablename__ = "vehicle_images"
    __table_args__ = (
        CheckConstraint("display_order >= 0", name="display_order_nonnegative"),
        Index(
            "uq_vehicle_images_primary_per_vehicle",
            "vehicle_id",
            unique=True,
            postgresql_where=text("is_primary IS TRUE"),
        ),
        Index("ix_vehicle_images_vehicle_display_order", "vehicle_id", "display_order"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    vehicle_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("vehicles.id", ondelete="CASCADE"), nullable=False
    )
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    image_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    is_primary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    display_order: Mapped[int] = mapped_column(nullable=False, default=0, server_default=text("0"))
    vehicle: Mapped[Vehicle] = relationship(back_populates="images")


class VehicleDocument(Base):
    __tablename__ = "vehicle_documents"
    __table_args__ = (
        CheckConstraint(
            "issued_at IS NULL OR expires_at IS NULL OR expires_at >= issued_at",
            name="document_dates_ordered",
        ),
        Index("ix_vehicle_documents_vehicle_type", "vehicle_id", "document_type"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    vehicle_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("vehicles.id", ondelete="CASCADE"), nullable=False
    )
    document_type: Mapped[str] = mapped_column(String(80), nullable=False)
    document_number: Mapped[str | None] = mapped_column(String(120))
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    file_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    issued_at: Mapped[date | None] = mapped_column(Date)
    expires_at: Mapped[date | None] = mapped_column(Date)
    verification_status: Mapped[str] = mapped_column(
        String(40), nullable=False, default="PENDING", server_default="PENDING"
    )
    vehicle: Mapped[Vehicle] = relationship(back_populates="documents")


class VehicleRentalOption(Base):
    __tablename__ = "vehicle_rental_options"
    __table_args__ = (UniqueConstraint("vehicle_id", "rental_mode", name="uq_vehicle_rental_mode"),)

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    vehicle_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("vehicles.id", ondelete="CASCADE"), nullable=False
    )
    rental_mode: Mapped[RentalMode] = mapped_column(
        Enum(
            RentalMode,
            name="vehicle_rental_mode",
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
    )
    vehicle: Mapped[Vehicle] = relationship(back_populates="rental_options")


class Driver(Base):
    __tablename__ = "drivers"
    __table_args__ = (
        CheckConstraint("experience_years >= 0", name="experience_years_nonnegative"),
        Index("ix_drivers_branch_active", "branch_id", "is_active"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    branch_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    license_number: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    license_expiry_date: Mapped[date] = mapped_column(Date, nullable=False)
    experience_years: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default=text("0")
    )
    verification_status: Mapped[str] = mapped_column(
        String(40), nullable=False, default="PENDING", server_default="PENDING"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    branch: Mapped[Branch] = relationship(back_populates="drivers")
