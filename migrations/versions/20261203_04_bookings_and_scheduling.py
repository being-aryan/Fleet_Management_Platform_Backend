from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261203_04"
down_revision: str | None = "20261202_03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

rental_type = postgresql.ENUM("SELF_DRIVE", "CHAUFFEUR", name="rental_type", create_type=False)
booking_status = postgresql.ENUM(
    "PENDING",
    "CONFIRMED",
    "READY_FOR_PICKUP",
    "ACTIVE",
    "COMPLETED",
    "CANCELLED",
    "EXPIRED",
    name="booking_status",
    create_type=False,
)
payment_status = postgresql.ENUM(
    "UNPAID",
    "PARTIALLY_PAID",
    "PAID",
    "REFUND_PENDING",
    "PARTIALLY_REFUNDED",
    "REFUNDED",
    "FAILED",
    name="payment_status",
    create_type=False,
)
pricing_item_type = postgresql.ENUM(
    "RENTAL",
    "ADDON",
    "CHAUFFEUR",
    "DISCOUNT",
    "TAX",
    "DEPOSIT",
    "EXTENSION",
    "LATE_FEE",
    name="booking_pricing_item_type",
    create_type=False,
)
vehicle_block_type = postgresql.ENUM(
    "BOOKING_PENDING",
    "BOOKING_CONFIRMED",
    "BOOKING_ACTIVE",
    "MAINTENANCE",
    "ADMIN_BLOCK",
    name="vehicle_block_type",
    create_type=False,
)
driver_assignment_status = postgresql.ENUM(
    "ASSIGNED", "RELEASED", "CANCELLED", name="driver_assignment_status", create_type=False
)


def upgrade() -> None:
    bind = op.get_bind()
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    for enum_type in (
        rental_type,
        booking_status,
        payment_status,
        pricing_item_type,
        vehicle_block_type,
        driver_assignment_status,
    ):
        enum_type.create(bind, checkfirst=True)

    op.create_table(
        "bookings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("booking_reference", sa.String(length=32), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vehicle_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("pickup_branch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dropoff_branch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rental_type", rental_type, nullable=False),
        sa.Column("start_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actual_pickup_at", sa.DateTime(timezone=True)),
        sa.Column("actual_return_at", sa.DateTime(timezone=True)),
        sa.Column("currency", sa.String(length=3), server_default="INR", nullable=False),
        sa.Column("rental_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("addons_amount", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("driver_fee_amount", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("discount_amount", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("tax_amount", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("security_deposit_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("total_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("pricing_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("booking_status", booking_status, server_default="PENDING", nullable=False),
        sa.Column("payment_status", payment_status, server_default="UNPAID", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("cancelled_at", sa.DateTime(timezone=True)),
        sa.Column("cancellation_reason", sa.String(length=500)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("start_datetime < end_datetime", name="booking_window_valid"),
        sa.CheckConstraint("rental_amount >= 0", name="rental_amount_nonnegative"),
        sa.CheckConstraint("addons_amount >= 0", name="addons_amount_nonnegative"),
        sa.CheckConstraint("driver_fee_amount >= 0", name="driver_fee_nonnegative"),
        sa.CheckConstraint("discount_amount >= 0", name="discount_amount_nonnegative"),
        sa.CheckConstraint("tax_amount >= 0", name="tax_amount_nonnegative"),
        sa.CheckConstraint("security_deposit_amount >= 0", name="deposit_amount_nonnegative"),
        sa.CheckConstraint("total_amount >= 0", name="total_amount_nonnegative"),
        sa.ForeignKeyConstraint(
            ["customer_id"], ["users.id"], name="fk_bookings_customer_id_users", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id"],
            ["vehicles.id"],
            name="fk_bookings_vehicle_id_vehicles",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["pickup_branch_id"],
            ["branches.id"],
            name="fk_bookings_pickup_branch_id_branches",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["dropoff_branch_id"],
            ["branches.id"],
            name="fk_bookings_dropoff_branch_id_branches",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_bookings"),
        sa.UniqueConstraint("booking_reference", name="uq_bookings_booking_reference"),
    )
    op.create_index("ix_bookings_customer_created_at", "bookings", ["customer_id", "created_at"])
    op.create_index(
        "ix_bookings_vehicle_window", "bookings", ["vehicle_id", "start_datetime", "end_datetime"]
    )
    op.create_index("ix_bookings_status_expires_at", "bookings", ["booking_status", "expires_at"])

    op.create_table(
        "booking_status_history",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("booking_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("old_status", booking_status),
        sa.Column("new_status", booking_status, nullable=False),
        sa.Column("changed_by", postgresql.UUID(as_uuid=True)),
        sa.Column("reason", sa.String(length=500)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_booking_status_history_booking_id_bookings",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["changed_by"],
            ["users.id"],
            name="fk_booking_status_history_changed_by_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_booking_status_history"),
    )
    op.create_index(
        "ix_booking_status_history_booking_created",
        "booking_status_history",
        ["booking_id", "created_at"],
    )

    op.create_table(
        "booking_addons",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("booking_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("addon_name", sa.String(length=120), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Numeric(12, 2), nullable=False),
        sa.Column("total_price", sa.Numeric(12, 2), nullable=False),
        sa.CheckConstraint("quantity > 0", name="quantity_positive"),
        sa.CheckConstraint("unit_price >= 0", name="unit_price_nonnegative"),
        sa.CheckConstraint("total_price >= 0", name="total_price_nonnegative"),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_booking_addons_booking_id_bookings",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_booking_addons"),
    )
    op.create_index("ix_booking_addons_booking_id", "booking_addons", ["booking_id"])

    op.create_table(
        "booking_pricing_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("booking_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=False),
        sa.Column("item_type", pricing_item_type, nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.CheckConstraint("amount >= 0", name="amount_nonnegative"),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_booking_pricing_items_booking_id_bookings",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_booking_pricing_items"),
    )
    op.create_index("ix_booking_pricing_items_booking_id", "booking_pricing_items", ["booking_id"])

    op.create_table(
        "vehicle_time_blocks",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vehicle_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("booking_id", postgresql.UUID(as_uuid=True)),
        sa.Column("maintenance_id", postgresql.UUID(as_uuid=True)),
        sa.Column("block_type", vehicle_block_type, nullable=False),
        sa.Column("start_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("start_datetime < end_datetime", name="time_window_valid"),
        sa.ForeignKeyConstraint(
            ["vehicle_id"],
            ["vehicles.id"],
            name="fk_vehicle_time_blocks_vehicle_id_vehicles",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_vehicle_time_blocks_booking_id_bookings",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_vehicle_time_blocks"),
        postgresql.ExcludeConstraint(
            ("vehicle_id", "="),
            (sa.text("tstzrange(start_datetime, end_datetime, '[)')"), "&&"),
            using="gist",
            where=sa.text("is_active IS TRUE"),
            name="vehicle_time_blocks_no_overlap",
        ),
    )
    op.create_index("ix_vehicle_time_blocks_booking_id", "vehicle_time_blocks", ["booking_id"])

    op.create_table(
        "driver_assignments",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("booking_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("driver_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "assigned_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column(
            "assignment_status", driver_assignment_status, server_default="ASSIGNED", nullable=False
        ),
        sa.CheckConstraint(
            "released_at IS NULL OR released_at >= assigned_at", name="assignment_dates_ordered"
        ),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_driver_assignments_booking_id_bookings",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"],
            ["drivers.id"],
            name="fk_driver_assignments_driver_id_drivers",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_driver_assignments"),
    )
    op.create_index(
        "ix_driver_assignments_booking_status",
        "driver_assignments",
        ["booking_id", "assignment_status"],
    )

    op.create_table(
        "driver_time_blocks",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("driver_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("booking_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("block_type", sa.String(length=40), nullable=False),
        sa.Column("start_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("start_datetime < end_datetime", name="time_window_valid"),
        sa.ForeignKeyConstraint(
            ["driver_id"],
            ["drivers.id"],
            name="fk_driver_time_blocks_driver_id_drivers",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_driver_time_blocks_booking_id_bookings",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_driver_time_blocks"),
        postgresql.ExcludeConstraint(
            ("driver_id", "="),
            (sa.text("tstzrange(start_datetime, end_datetime, '[)')"), "&&"),
            using="gist",
            where=sa.text("is_active IS TRUE"),
            name="driver_time_blocks_no_overlap",
        ),
    )
    op.create_index("ix_driver_time_blocks_booking_id", "driver_time_blocks", ["booking_id"])


def downgrade() -> None:
    op.drop_index("ix_driver_time_blocks_booking_id", table_name="driver_time_blocks")
    op.drop_table("driver_time_blocks")
    op.drop_index("ix_driver_assignments_booking_status", table_name="driver_assignments")
    op.drop_table("driver_assignments")
    op.drop_index("ix_vehicle_time_blocks_booking_id", table_name="vehicle_time_blocks")
    op.drop_table("vehicle_time_blocks")
    op.drop_index("ix_booking_pricing_items_booking_id", table_name="booking_pricing_items")
    op.drop_table("booking_pricing_items")
    op.drop_index("ix_booking_addons_booking_id", table_name="booking_addons")
    op.drop_table("booking_addons")
    op.drop_index("ix_booking_status_history_booking_created", table_name="booking_status_history")
    op.drop_table("booking_status_history")
    op.drop_index("ix_bookings_status_expires_at", table_name="bookings")
    op.drop_index("ix_bookings_vehicle_window", table_name="bookings")
    op.drop_index("ix_bookings_customer_created_at", table_name="bookings")
    op.drop_table("bookings")
    for enum_type in (
        driver_assignment_status,
        vehicle_block_type,
        pricing_item_type,
        payment_status,
        booking_status,
        rental_type,
    ):
        enum_type.drop(op.get_bind(), checkfirst=True)
