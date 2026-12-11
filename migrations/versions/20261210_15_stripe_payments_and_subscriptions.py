from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261210_15"
down_revision: str | None = "20261208_14"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

payment_type = postgresql.ENUM(
    "ONE_TIME_BOOKING",
    "BOOKING_EXTENSION",
    "SUBSCRIPTION_INVOICE",
    name="payment_type",
    create_type=False,
)
payment_transaction_status = postgresql.ENUM(
    "PENDING",
    "SUCCEEDED",
    "FAILED",
    "REFUND_PENDING",
    "PARTIALLY_REFUNDED",
    "REFUNDED",
    "EXPIRED",
    name="payment_transaction_status",
    create_type=False,
)
subscription_interval = postgresql.ENUM(
    "DAY",
    "WEEK",
    "MONTH",
    "YEAR",
    name="subscription_interval",
    create_type=False,
)
subscription_status = postgresql.ENUM(
    "INCOMPLETE",
    "TRIALING",
    "ACTIVE",
    "PAST_DUE",
    "CANCELLED",
    "EXPIRED",
    name="subscription_status",
    create_type=False,
)


def upgrade() -> None:
    bind = op.get_bind()
    payment_type.create(bind, checkfirst=True)
    payment_transaction_status.create(bind, checkfirst=True)
    subscription_interval.create(bind, checkfirst=True)
    subscription_status.create(bind, checkfirst=True)

    op.add_column("users", sa.Column("stripe_customer_id", sa.String(length=120), nullable=True))
    op.create_index(
        "uq_users_stripe_customer_id",
        "users",
        ["stripe_customer_id"],
        unique=True,
        postgresql_where=sa.text("stripe_customer_id IS NOT NULL"),
    )

    op.create_table(
        "subscription_plans",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("interval", subscription_interval, nullable=False),
        sa.Column("interval_count", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("price_amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), server_default="INR", nullable=False),
        sa.Column(
            "discount_percent",
            sa.Numeric(precision=5, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column(
            "waive_security_deposit", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("stripe_product_id", sa.String(length=120), nullable=True),
        sa.Column("stripe_price_id", sa.String(length=120), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            DateTimeTz := sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("updated_at", DateTimeTz, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("interval_count >= 1", name="subscription_interval_count_positive"),
        sa.CheckConstraint("price_amount >= 0", name="subscription_price_nonnegative"),
        sa.CheckConstraint(
            "discount_percent >= 0 AND discount_percent <= 100",
            name="subscription_discount_percent_range",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_subscription_plans"),
        sa.UniqueConstraint("code", name="uq_subscription_plans_code"),
    )
    op.create_index("ix_subscription_plans_is_active", "subscription_plans", ["is_active"])

    op.create_table(
        "customer_subscriptions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", subscription_status, server_default="INCOMPLETE", nullable=False),
        sa.Column("stripe_customer_id", sa.String(length=120), nullable=True),
        sa.Column("stripe_subscription_id", sa.String(length=120), nullable=True),
        sa.Column("stripe_latest_checkout_session_id", sa.String(length=120), nullable=True),
        sa.Column("current_period_start", DateTimeTz, nullable=True),
        sa.Column("current_period_end", DateTimeTz, nullable=True),
        sa.Column(
            "cancel_at_period_end",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("cancelled_at", DateTimeTz, nullable=True),
        sa.Column("created_at", DateTimeTz, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", DateTimeTz, server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_customer_subscriptions_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["subscription_plans.id"],
            name="fk_customer_subscriptions_plan_id_subscription_plans",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_customer_subscriptions"),
    )
    op.create_index(
        "ix_customer_subscriptions_user_created",
        "customer_subscriptions",
        ["user_id", "created_at"],
    )
    op.create_index(
        "uq_customer_subscriptions_user_live",
        "customer_subscriptions",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('INCOMPLETE', 'TRIALING', 'ACTIVE', 'PAST_DUE')"),
    )
    op.create_index(
        "uq_customer_subscriptions_stripe_sub_id",
        "customer_subscriptions",
        ["stripe_subscription_id"],
        unique=True,
        postgresql_where=sa.text("stripe_subscription_id IS NOT NULL"),
    )

    op.create_table(
        "payment_transactions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("booking_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("subscription_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("payment_type", payment_type, nullable=False),
        sa.Column("provider", sa.String(length=32), server_default="STRIPE", nullable=False),
        sa.Column("status", payment_transaction_status, server_default="PENDING", nullable=False),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "refunded_amount",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column("currency", sa.String(length=3), server_default="INR", nullable=False),
        sa.Column("stripe_checkout_session_id", sa.String(length=120), nullable=True),
        sa.Column("stripe_payment_intent_id", sa.String(length=120), nullable=True),
        sa.Column("stripe_charge_id", sa.String(length=120), nullable=True),
        sa.Column("stripe_refund_id", sa.String(length=120), nullable=True),
        sa.Column("stripe_invoice_id", sa.String(length=120), nullable=True),
        sa.Column("checkout_url", sa.String(length=2048), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("failure_reason", sa.String(length=500), nullable=True),
        sa.Column("extra_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", DateTimeTz, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", DateTimeTz, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("amount >= 0", name="payment_tx_amount_nonnegative"),
        sa.CheckConstraint("refunded_amount >= 0", name="payment_tx_refunded_nonnegative"),
        sa.CheckConstraint("refunded_amount <= amount", name="payment_tx_refunded_within_amount"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_payment_transactions_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_payment_transactions_booking_id_bookings",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["subscription_id"],
            ["customer_subscriptions.id"],
            name="fk_payment_transactions_subscription_id_customer_subscriptions",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_payment_transactions"),
    )
    op.create_index(
        "ix_payment_transactions_user_created",
        "payment_transactions",
        ["user_id", "created_at"],
    )
    op.create_index("ix_payment_transactions_booking_id", "payment_transactions", ["booking_id"])
    op.create_index(
        "ix_payment_transactions_subscription_id", "payment_transactions", ["subscription_id"]
    )
    op.create_index(
        "ix_payment_transactions_payment_intent",
        "payment_transactions",
        ["stripe_payment_intent_id"],
    )
    op.create_index(
        "uq_payment_transactions_checkout_session",
        "payment_transactions",
        ["stripe_checkout_session_id"],
        unique=True,
        postgresql_where=sa.text("stripe_checkout_session_id IS NOT NULL"),
    )
    op.create_index(
        "uq_payment_transactions_stripe_invoice",
        "payment_transactions",
        ["stripe_invoice_id"],
        unique=True,
        postgresql_where=sa.text("stripe_invoice_id IS NOT NULL"),
    )
    op.create_index(
        "uq_payment_transactions_user_idempotency",
        "payment_transactions",
        ["user_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    op.create_table(
        "stripe_webhook_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("stripe_event_id", sa.String(length=120), nullable=False),
        sa.Column("event_type", sa.String(length=120), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("processed_at", DateTimeTz, server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_stripe_webhook_events"),
        sa.UniqueConstraint("stripe_event_id", name="uq_stripe_webhook_events_stripe_event_id"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    op.drop_table("stripe_webhook_events")
    op.drop_index("uq_payment_transactions_user_idempotency", table_name="payment_transactions")
    op.drop_index("uq_payment_transactions_stripe_invoice", table_name="payment_transactions")
    op.drop_index("uq_payment_transactions_checkout_session", table_name="payment_transactions")
    op.drop_index("ix_payment_transactions_payment_intent", table_name="payment_transactions")
    op.drop_index("ix_payment_transactions_subscription_id", table_name="payment_transactions")
    op.drop_index("ix_payment_transactions_booking_id", table_name="payment_transactions")
    op.drop_index("ix_payment_transactions_user_created", table_name="payment_transactions")
    op.drop_table("payment_transactions")

    op.drop_index("uq_customer_subscriptions_stripe_sub_id", table_name="customer_subscriptions")
    op.drop_index("uq_customer_subscriptions_user_live", table_name="customer_subscriptions")
    op.drop_index("ix_customer_subscriptions_user_created", table_name="customer_subscriptions")
    op.drop_table("customer_subscriptions")

    op.drop_index("ix_subscription_plans_is_active", table_name="subscription_plans")
    op.drop_table("subscription_plans")

    op.drop_index("uq_users_stripe_customer_id", table_name="users")
    op.drop_column("users", "stripe_customer_id")

    subscription_status.drop(bind, checkfirst=True)
    subscription_interval.drop(bind, checkfirst=True)
    payment_transaction_status.drop(bind, checkfirst=True)
    payment_type.drop(bind, checkfirst=True)
