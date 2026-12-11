from app.database.base import Base
from app.models.invoice_model import Invoice


def test_invoice_table_is_registered_with_one_invoice_per_booking() -> None:
    assert Invoice.__tablename__ == "invoices"
    assert "invoices" in Base.metadata.tables
    unique_fields = {
        tuple(constraint.columns.keys())
        for constraint in Invoice.__table__.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert ("booking_id",) in unique_fields
    assert ("invoice_number",) in unique_fields
    assert Invoice.__table__.c.security_deposit_amount.nullable is False
    assert Invoice.__table__.c.currency.nullable is False
