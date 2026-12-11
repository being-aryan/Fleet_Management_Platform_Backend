from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.pii import hash_pii_identifier

revision: str = "20261203_13"
down_revision: str | None = "20261203_12"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
_sensitive_markers = (
    "password",
    "token",
    "otp",
    "secret",
    "signature",
    "authorization",
    "email",
    "phone",
    "license",
    "document_number",
    "address",
    "first_name",
    "last_name",
    "ip_address",
)


def _redact(value: object) -> object:
    if isinstance(value, dict):
        return {
            str(key): (
                "[REDACTED]"
                if any(marker in str(key).casefold() for marker in _sensitive_markers)
                else _redact(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _redact_historical_audit_values() -> None:
    connection = op.get_bind()
    connection.execute(sa.text("DROP TRIGGER trg_audit_logs_append_only ON audit_logs"))
    update_statement = sa.text(
        "UPDATE audit_logs SET old_values = :old_values, new_values = :new_values WHERE id = :id"
    ).bindparams(
        sa.bindparam("old_values", type_=postgresql.JSONB()),
        sa.bindparam("new_values", type_=postgresql.JSONB()),
    )
    last_id = None
    while True:
        if last_id is None:
            rows = connection.execute(
                sa.text("SELECT id, old_values, new_values FROM audit_logs ORDER BY id LIMIT 500")
            ).all()
        else:
            rows = connection.execute(
                sa.text(
                    "SELECT id, old_values, new_values FROM audit_logs "
                    "WHERE id > :last_id ORDER BY id LIMIT 500"
                ),
                {"last_id": last_id},
            ).all()
        if not rows:
            break
        updates = []
        for row_id, old_values, new_values in rows:
            clean_old = _redact(old_values)
            clean_new = _redact(new_values)
            if clean_old != old_values or clean_new != new_values:
                updates.append({"id": row_id, "old_values": clean_old, "new_values": clean_new})
        if updates:
            connection.execute(update_statement, updates)
        last_id = rows[-1][0]
    connection.execute(
        sa.text(
            "CREATE TRIGGER trg_audit_logs_append_only BEFORE UPDATE OR DELETE ON audit_logs "
            "FOR EACH ROW EXECUTE FUNCTION reject_audit_log_mutation()"
        )
    )


def upgrade() -> None:
    op.add_column(
        "user_sessions",
        sa.Column("access_token_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_unique_constraint(
        "uq_user_sessions_access_token_id", "user_sessions", ["access_token_id"]
    )
    _redact_historical_audit_values()
    connection = op.get_bind()
    for table_name, column_name in (
        ("users", "driving_license_number"),
        ("drivers", "license_number"),
        ("vehicle_documents", "document_number"),
    ):
        rows = connection.execute(
            sa.text(f"SELECT id, {column_name} FROM {table_name} WHERE {column_name} IS NOT NULL")
        ).all()
        for row_id, raw_value in rows:
            connection.execute(
                sa.text(f"UPDATE {table_name} SET {column_name} = :value WHERE id = :id"),
                {"id": row_id, "value": hash_pii_identifier(str(raw_value))},
            )


def downgrade() -> None:
    op.drop_constraint("uq_user_sessions_access_token_id", "user_sessions", type_="unique")
    op.drop_column("user_sessions", "access_token_id")
