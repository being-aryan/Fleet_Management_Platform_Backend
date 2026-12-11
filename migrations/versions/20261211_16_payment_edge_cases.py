from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261211_16"
down_revision: str | None = "20261210_15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "payment_transactions",
        sa.Column("receipt_reference", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "payment_transactions",
        sa.Column("is_anomaly", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "payment_transactions",
        sa.Column("anomaly_reason", sa.String(length=500), nullable=True),
    )
    op.create_index(
        "ix_payment_transactions_anomaly",
        "payment_transactions",
        ["is_anomaly", "created_at"],
    )

    op.add_column(
        "bookings",
        sa.Column(
            "deposit_refunded_amount",
            sa.Numeric(12, 2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
    )
    op.add_column(
        "bookings",
        sa.Column("deposit_settled_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("bookings", "deposit_settled_at")
    op.drop_column("bookings", "deposit_refunded_amount")
    op.drop_index("ix_payment_transactions_anomaly", table_name="payment_transactions")
    op.drop_column("payment_transactions", "anomaly_reason")
    op.drop_column("payment_transactions", "is_anomaly")
    op.drop_column("payment_transactions", "receipt_reference")
