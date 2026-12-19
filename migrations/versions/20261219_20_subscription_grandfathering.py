from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261219_20"
down_revision: str | None = "20261216_19"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "customer_subscriptions",
        sa.Column("locked_price_amount", sa.Numeric(precision=12, scale=2), nullable=True),
    )
    op.add_column(
        "customer_subscriptions",
        sa.Column("locked_stripe_price_id", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "customer_subscriptions",
        sa.Column(
            "is_grandfathered",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "customer_subscriptions",
        sa.Column("pending_price_amount", sa.Numeric(precision=12, scale=2), nullable=True),
    )
    op.add_column(
        "customer_subscriptions",
        sa.Column("pending_stripe_price_id", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "customer_subscriptions",
        sa.Column("price_change_effective_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "customer_subscriptions",
        sa.Column("price_change_notified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_customer_subscriptions_plan_status",
        "customer_subscriptions",
        ["plan_id", "status"],
    )
    op.execute(
        """
        UPDATE customer_subscriptions AS cs
        SET locked_price_amount = sp.price_amount,
            locked_stripe_price_id = sp.stripe_price_id
        FROM subscription_plans AS sp
        WHERE sp.id = cs.plan_id
          AND cs.locked_price_amount IS NULL
        """
    )


def downgrade() -> None:
    op.drop_index("ix_customer_subscriptions_plan_status", table_name="customer_subscriptions")
    op.drop_column("customer_subscriptions", "price_change_notified_at")
    op.drop_column("customer_subscriptions", "price_change_effective_at")
    op.drop_column("customer_subscriptions", "pending_stripe_price_id")
    op.drop_column("customer_subscriptions", "pending_price_amount")
    op.drop_column("customer_subscriptions", "is_grandfathered")
    op.drop_column("customer_subscriptions", "locked_stripe_price_id")
    op.drop_column("customer_subscriptions", "locked_price_amount")
