from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261203_12"
down_revision: str | None = "20261203_11"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE SEQUENCE invoice_number_seq START WITH 1 INCREMENT BY 1 NO CYCLE")
    op.create_table(
        "invoices",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("invoice_number", sa.String(length=32), nullable=False),
        sa.Column("booking_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("subtotal", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("tax_amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("security_deposit_amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("invoice_pdf_url", sa.String(length=2048), nullable=False),
        sa.Column(
            "issued_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("subtotal >= 0", name="subtotal_nonnegative"),
        sa.CheckConstraint("tax_amount >= 0", name="tax_nonnegative"),
        sa.CheckConstraint("total_amount = subtotal + tax_amount", name="total_matches_breakdown"),
        sa.CheckConstraint("security_deposit_amount >= 0", name="deposit_nonnegative"),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_invoices_booking_id_bookings",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["users.id"],
            name="fk_invoices_customer_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_invoices"),
        sa.UniqueConstraint("booking_id", name="uq_invoices_booking_id"),
        sa.UniqueConstraint("invoice_number", name="uq_invoices_invoice_number"),
    )
    op.create_index(
        "ix_invoices_customer_issued_at",
        "invoices",
        ["customer_id", "issued_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_invoices_customer_issued_at", table_name="invoices")
    op.drop_table("invoices")
    op.execute("DROP SEQUENCE invoice_number_seq")
