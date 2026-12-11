from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261202_02"
down_revision: str | None = "20261202_01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

vehicle_status = postgresql.ENUM(
    "AVAILABLE", "IN_SERVICE", "INACTIVE", name="vehicle_operational_status", create_type=False
)


def upgrade() -> None:
    bind = op.get_bind()
    vehicle_status.create(bind, checkfirst=True)

    op.create_table(
        "branches",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("city", sa.String(length=120), nullable=False),
        sa.Column("state", sa.String(length=120), nullable=False),
        sa.Column("country", sa.String(length=120), nullable=False),
        sa.Column("address", sa.String(length=500), nullable=False),
        sa.Column("postal_code", sa.String(length=32), nullable=False),
        sa.Column("latitude", sa.Numeric(precision=9, scale=6)),
        sa.Column("longitude", sa.Numeric(precision=9, scale=6)),
        sa.Column(
            "turnaround_buffer_minutes", sa.Integer(), server_default=sa.text("30"), nullable=False
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "latitude IS NULL OR latitude BETWEEN -90 AND 90",
            name="latitude_range",
        ),
        sa.CheckConstraint(
            "longitude IS NULL OR longitude BETWEEN -180 AND 180",
            name="longitude_range",
        ),
        sa.CheckConstraint("turnaround_buffer_minutes >= 0", name="turnaround_buffer_nonnegative"),
        sa.PrimaryKeyConstraint("id", name="pk_branches"),
    )
    op.create_index("ix_branches_city_is_active", "branches", ["city", "is_active"])

    op.create_table(
        "vehicle_categories",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=500)),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_vehicle_categories"),
        sa.UniqueConstraint("name", name="uq_vehicle_categories_name"),
    )

    op.create_table(
        "vehicles",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("branch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("category_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("registration_number", sa.String(length=32), nullable=False),
        sa.Column("vin", sa.String(length=32)),
        sa.Column("brand", sa.String(length=100), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("manufacturing_year", sa.Integer(), nullable=False),
        sa.Column("fuel_type", sa.String(length=40), nullable=False),
        sa.Column("transmission", sa.String(length=40), nullable=False),
        sa.Column("seating_capacity", sa.Integer(), nullable=False),
        sa.Column("price_per_hour", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("price_per_day", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("security_deposit", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "operational_status",
            vehicle_status,
            server_default="AVAILABLE",
            nullable=False,
        ),
        sa.Column("odometer_reading", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("manufacturing_year >= 1886", name="manufacturing_year_valid"),
        sa.CheckConstraint("seating_capacity > 0", name="seating_capacity_positive"),
        sa.CheckConstraint("price_per_hour >= 0", name="price_per_hour_nonnegative"),
        sa.CheckConstraint("price_per_day >= 0", name="price_per_day_nonnegative"),
        sa.CheckConstraint("security_deposit >= 0", name="security_deposit_nonnegative"),
        sa.CheckConstraint("odometer_reading >= 0", name="odometer_nonnegative"),
        sa.ForeignKeyConstraint(
            ["branch_id"],
            ["branches.id"],
            name="fk_vehicles_branch_id_branches",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["vehicle_categories.id"],
            name="fk_vehicles_category_id_vehicle_categories",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_vehicles"),
    )
    op.create_index(
        "uq_vehicles_registration_number_active",
        "vehicles",
        ["registration_number"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_vehicles_vin_active",
        "vehicles",
        ["vin"],
        unique=True,
        postgresql_where=sa.text("vin IS NOT NULL AND deleted_at IS NULL"),
    )
    op.create_index("ix_vehicles_branch_status", "vehicles", ["branch_id", "operational_status"])
    op.create_index(
        "ix_vehicles_category_status", "vehicles", ["category_id", "operational_status"]
    )


def downgrade() -> None:
    op.drop_index("ix_vehicles_category_status", table_name="vehicles")
    op.drop_index("ix_vehicles_branch_status", table_name="vehicles")
    op.drop_index("uq_vehicles_vin_active", table_name="vehicles")
    op.drop_index("uq_vehicles_registration_number_active", table_name="vehicles")
    op.drop_table("vehicles")
    op.drop_table("vehicle_categories")
    op.drop_index("ix_branches_city_is_active", table_name="branches")
    op.drop_table("branches")
    vehicle_status.drop(op.get_bind(), checkfirst=True)
