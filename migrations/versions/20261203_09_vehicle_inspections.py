from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261203_09"
down_revision: str | None = "20261203_08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspection_type = postgresql.ENUM(
        "PRE_PICKUP",
        "POST_RETURN",
        name="inspection_type",
        create_type=False,
    )
    inspection_type.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "vehicle_inspections",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("booking_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vehicle_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("inspected_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("inspection_type", inspection_type, nullable=False),
        sa.Column("fuel_level", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("odometer_reading", sa.Integer(), nullable=False),
        sa.Column("damage_description", sa.Text()),
        sa.Column(
            "damage_fee", sa.Numeric(precision=12, scale=2), server_default="0", nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("fuel_level BETWEEN 0 AND 100", name="fuel_level_range"),
        sa.CheckConstraint("odometer_reading >= 0", name="odometer_nonnegative"),
        sa.CheckConstraint("damage_fee >= 0", name="damage_fee_nonnegative"),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_vehicle_inspections_booking_id_bookings",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id"],
            ["vehicles.id"],
            name="fk_vehicle_inspections_vehicle_id_vehicles",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["inspected_by"],
            ["users.id"],
            name="fk_vehicle_inspections_inspected_by_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_vehicle_inspections"),
        sa.UniqueConstraint("booking_id", "inspection_type", name="uq_inspection_booking_type"),
    )
    op.create_index(
        "ix_vehicle_inspections_vehicle_created_at",
        "vehicle_inspections",
        ["vehicle_id", "created_at"],
    )
    op.create_table(
        "inspection_photos",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("inspection_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("image_url", sa.String(length=2048), nullable=False),
        sa.Column("description", sa.String(length=500)),
        sa.ForeignKeyConstraint(
            ["inspection_id"],
            ["vehicle_inspections.id"],
            name="fk_inspection_photos_inspection_id_vehicle_inspections",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_inspection_photos"),
    )
    op.create_index("ix_inspection_photos_inspection_id", "inspection_photos", ["inspection_id"])


def downgrade() -> None:
    op.drop_index("ix_inspection_photos_inspection_id", table_name="inspection_photos")
    op.drop_table("inspection_photos")
    op.drop_index("ix_vehicle_inspections_vehicle_created_at", table_name="vehicle_inspections")
    op.drop_table("vehicle_inspections")
    postgresql.ENUM(name="inspection_type").drop(op.get_bind(), checkfirst=True)
