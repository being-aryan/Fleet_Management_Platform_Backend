from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261216_18"
down_revision: str | None = "20261214_17"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

assistant_sender = postgresql.ENUM(
    "USER",
    "ASSISTANT",
    name="assistant_sender",
    create_type=False,
)


def upgrade() -> None:
    bind = op.get_bind()
    assistant_sender.create(bind, checkfirst=True)

    op.create_table(
        "assistant_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("channel", sa.String(length=32), nullable=False, server_default="WEB"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_assistant_sessions_user_created",
        "assistant_sessions",
        ["user_id", "created_at"],
    )

    op.create_table(
        "assistant_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sender", assistant_sender, nullable=False),
        sa.Column("action_code", sa.String(length=64), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "was_answered",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "matched_faq_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("escalated_ticket_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["session_id"], ["assistant_sessions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["escalated_ticket_id"],
            ["support_tickets.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_assistant_messages_session_created",
        "assistant_messages",
        ["session_id", "created_at"],
    )
    op.create_index(
        "ix_assistant_messages_answered_created",
        "assistant_messages",
        ["was_answered", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_assistant_messages_answered_created", table_name="assistant_messages")
    op.drop_index("ix_assistant_messages_session_created", table_name="assistant_messages")
    op.drop_table("assistant_messages")

    op.drop_index("ix_assistant_sessions_user_created", table_name="assistant_sessions")
    op.drop_table("assistant_sessions")

    bind = op.get_bind()
    assistant_sender.drop(bind, checkfirst=True)
