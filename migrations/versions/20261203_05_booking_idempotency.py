from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261203_05"
down_revision: str | None = "20261203_04"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("bookings", sa.Column("idempotency_key", sa.String(length=128)))
    op.add_column("bookings", sa.Column("request_hash", sa.String(length=64)))
    op.create_index(
        "uq_bookings_customer_idempotency_key",
        "bookings",
        ["customer_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.create_index(
        "uq_driver_assignments_one_active_per_booking",
        "driver_assignments",
        ["booking_id"],
        unique=True,
        postgresql_where=sa.text("assignment_status = 'ASSIGNED'"),
    )


def downgrade() -> None:
    op.drop_index("uq_driver_assignments_one_active_per_booking", table_name="driver_assignments")
    op.drop_index("uq_bookings_customer_idempotency_key", table_name="bookings")
    op.drop_column("bookings", "request_hash")
    op.drop_column("bookings", "idempotency_key")
