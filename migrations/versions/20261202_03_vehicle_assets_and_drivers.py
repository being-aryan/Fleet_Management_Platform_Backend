from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261202_03"
down_revision: str | None = "20261202_02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

rental_mode = postgresql.ENUM(
    "SELF_DRIVE", "CHAUFFEUR", name="vehicle_rental_mode", create_type=False
)


def upgrade() -> None:
    bind = op.get_bind()
    rental_mode.create(bind, checkfirst=True)

    op.create_table(
        "vehicle_images",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vehicle_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("image_url", sa.String(length=2048), nullable=False),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("display_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint("display_order >= 0", name="display_order_nonnegative"),
        sa.ForeignKeyConstraint(
            ["vehicle_id"],
            ["vehicles.id"],
            name="fk_vehicle_images_vehicle_id_vehicles",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_vehicle_images"),
    )
    op.create_index(
        "uq_vehicle_images_primary_per_vehicle",
        "vehicle_images",
        ["vehicle_id"],
        unique=True,
        postgresql_where=sa.text("is_primary IS TRUE"),
    )
    op.create_index(
        "ix_vehicle_images_vehicle_display_order",
        "vehicle_images",
        ["vehicle_id", "display_order"],
    )

    op.create_table(
        "vehicle_documents",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vehicle_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_type", sa.String(length=80), nullable=False),
        sa.Column("document_number", sa.String(length=120)),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("file_url", sa.String(length=2048), nullable=False),
        sa.Column("issued_at", sa.Date()),
        sa.Column("expires_at", sa.Date()),
        sa.Column(
            "verification_status",
            sa.String(length=40),
            server_default="PENDING",
            nullable=False,
        ),
        sa.CheckConstraint(
            "issued_at IS NULL OR expires_at IS NULL OR expires_at >= issued_at",
            name="document_dates_ordered",
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id"],
            ["vehicles.id"],
            name="fk_vehicle_documents_vehicle_id_vehicles",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_vehicle_documents"),
    )
    op.create_index(
        "ix_vehicle_documents_vehicle_type", "vehicle_documents", ["vehicle_id", "document_type"]
    )

    op.create_table(
        "vehicle_rental_options",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vehicle_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rental_mode", rental_mode, nullable=False),
        sa.ForeignKeyConstraint(
            ["vehicle_id"],
            ["vehicles.id"],
            name="fk_vehicle_rental_options_vehicle_id_vehicles",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_vehicle_rental_options"),
        sa.UniqueConstraint("vehicle_id", "rental_mode", name="uq_vehicle_rental_mode"),
    )

    op.create_table(
        "drivers",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("branch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("license_number", sa.String(length=100), nullable=False),
        sa.Column("license_expiry_date", sa.Date(), nullable=False),
        sa.Column("experience_years", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "verification_status", sa.String(length=40), server_default="PENDING", nullable=False
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("experience_years >= 0", name="experience_years_nonnegative"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_drivers_user_id_users", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["branch_id"],
            ["branches.id"],
            name="fk_drivers_branch_id_branches",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_drivers"),
        sa.UniqueConstraint("user_id", name="uq_drivers_user_id"),
        sa.UniqueConstraint("license_number", name="uq_drivers_license_number"),
    )
    op.create_index("ix_drivers_branch_active", "drivers", ["branch_id", "is_active"])


def downgrade() -> None:
    op.drop_index("ix_drivers_branch_active", table_name="drivers")
    op.drop_table("drivers")
    op.drop_table("vehicle_rental_options")
    op.drop_index("ix_vehicle_documents_vehicle_type", table_name="vehicle_documents")
    op.drop_table("vehicle_documents")
    op.drop_index("ix_vehicle_images_vehicle_display_order", table_name="vehicle_images")
    op.drop_index("uq_vehicle_images_primary_per_vehicle", table_name="vehicle_images")
    op.drop_table("vehicle_images")
    rental_mode.drop(op.get_bind(), checkfirst=True)
