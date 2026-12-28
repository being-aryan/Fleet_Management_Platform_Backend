from datetime import UTC, datetime
from decimal import Decimal

from app.core.file_validation import validate_pdf
from app.integrations.documents.invoice_pdf import (
    InvoicePdfData,
    InvoicePdfLine,
    render_invoice_pdf,
)


def test_invoice_pdf_is_a_complete_pdf_document() -> None:
    data = InvoicePdfData(
        invoice_number="INV-2026-000001",
        issued_at=datetime(2026, 12, 3, 12, tzinfo=UTC),
        booking_reference="VR-TEST-0001",
        customer_name="Ariya (Tiwari)",
        customer_email="ariya@example.com",
        vehicle_description="2026 Test Sedan (TEST-1234)",
        rental_type="SELF_DRIVE",
        start_datetime=datetime(2026, 12, 1, 10, tzinfo=UTC),
        end_datetime=datetime(2026, 12, 2, 10, tzinfo=UTC),
        pickup_branch="Central, Main Road, Mumbai",
        dropoff_branch="Central, Main Road, Mumbai",
        currency="INR",
        lines=(InvoicePdfLine(description="Base rental", amount=Decimal("1000.00")),),
        subtotal=Decimal("1000.00"),
        tax_amount=Decimal("180.00"),
        total_amount=Decimal("1180.00"),
        security_deposit_amount=Decimal("5000.00"),
    )

    result = render_invoice_pdf(data)

    assert result.startswith(b"%PDF-1.4")
    assert b"xref" in result
    assert b"%%EOF" in result
    assert b"INV-2026-000001" in result
    assert b"Ariya \\(Tiwari\\)" in result
    validate_pdf(result, content_type="application/pdf")
