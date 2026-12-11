from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class InvoiceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    invoice_number: str
    booking_id: UUID
    customer_id: UUID
    subtotal: Decimal
    tax_amount: Decimal
    total_amount: Decimal
    security_deposit_amount: Decimal
    currency: str
    invoice_pdf_url: str
    issued_at: datetime
