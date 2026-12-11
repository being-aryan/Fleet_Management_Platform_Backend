from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261203_08"
down_revision: str | None = "20261203_07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    maintenance_status = postgresql.ENUM(
        "SCHEDULED",
        "IN_PROGRESS",
        "COMPLETED",
        "CANCELLED",
        name="maintenance_status",
        create_type=False,
    )
    maintenance_status.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "maintenance_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vehicle_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("maintenance_type", sa.String(length=80), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("scheduled_end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("service_provider", sa.String(length=160)),
        sa.Column("cost", sa.Numeric(precision=12, scale=2)),
        sa.Column(
            "status",
            maintenance_status,
            server_default="SCHEDULED",
            nullable=False,
        ),
        sa.CheckConstraint(
            "scheduled_at < scheduled_end_at",
            name="scheduled_window_valid",
        ),
        sa.CheckConstraint(
            "cost IS NULL OR cost >= 0",
            name="cost_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id"],
            ["vehicles.id"],
            name="fk_maintenance_records_vehicle_id_vehicles",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_maintenance_records"),
    )
    op.create_index(
        "ix_maintenance_records_vehicle_status",
        "maintenance_records",
        ["vehicle_id", "status"],
    )
    op.create_index(
        "ix_maintenance_records_status_scheduled_at",
        "maintenance_records",
        ["status", "scheduled_at"],
    )
    op.create_foreign_key(
        "fk_vehicle_time_blocks_maintenance_id_maintenance_records",
        "vehicle_time_blocks",
        "maintenance_records",
        ["maintenance_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_vehicle_time_blocks_maintenance_id",
        "vehicle_time_blocks",
        ["maintenance_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_vehicle_time_blocks_maintenance_id", table_name="vehicle_time_blocks")
    op.drop_constraint(
        "fk_vehicle_time_blocks_maintenance_id_maintenance_records",
        "vehicle_time_blocks",
        type_="foreignkey",
    )
    op.drop_index("ix_maintenance_records_status_scheduled_at", table_name="maintenance_records")
    op.drop_index("ix_maintenance_records_vehicle_status", table_name="maintenance_records")
    op.drop_table("maintenance_records")
    postgresql.ENUM(name="maintenance_status").drop(op.get_bind(), checkfirst=True)
