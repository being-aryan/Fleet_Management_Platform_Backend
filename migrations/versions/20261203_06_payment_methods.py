from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261203_06"
down_revision: str | None = "20261203_05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "payment_methods",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=500)),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_payment_methods"),
        sa.UniqueConstraint("code", name="uq_payment_methods_code"),
    )
    op.create_index("ix_payment_methods_is_active", "payment_methods", ["is_active"])
    op.add_column("bookings", sa.Column("payment_method_id", postgresql.UUID(as_uuid=True)))
    op.create_foreign_key(
        "fk_bookings_payment_method_id_payment_methods",
        "bookings",
        "payment_methods",
        ["payment_method_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_bookings_payment_method_id_payment_methods", "bookings", type_="foreignkey"
    )
    op.drop_column("bookings", "payment_method_id")
    op.drop_index("ix_payment_methods_is_active", table_name="payment_methods")
    op.drop_table("payment_methods")
