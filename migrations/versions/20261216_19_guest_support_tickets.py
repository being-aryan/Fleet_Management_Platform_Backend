from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261216_19"
down_revision: str | None = "20261216_18"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("support_tickets", "user_id", existing_type=sa.UUID(), nullable=True)
    op.add_column("support_tickets", sa.Column("guest_name", sa.String(length=120), nullable=True))
    op.add_column("support_tickets", sa.Column("guest_email", sa.String(length=320), nullable=True))
    op.create_check_constraint(
        "support_ticket_owner_present",
        "support_tickets",
        "user_id IS NOT NULL OR guest_email IS NOT NULL",
    )


def downgrade() -> None:
    op.drop_constraint("support_ticket_owner_present", "support_tickets", type_="check")
    op.drop_column("support_tickets", "guest_email")
    op.drop_column("support_tickets", "guest_name")
    op.alter_column("support_tickets", "user_id", existing_type=sa.UUID(), nullable=False)
