from collections.abc import Sequence

from alembic import op

revision: str = "20261208_14"
down_revision: str | None = "20261203_13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TYPE otp_purpose ADD VALUE IF NOT EXISTS 'LOGIN_2FA'")


def downgrade() -> None:
    # PostgreSQL does not support dropping individual enum values in place.
    pass
