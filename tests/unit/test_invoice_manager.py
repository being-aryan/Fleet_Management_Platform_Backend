from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.core.exceptions import ConflictException
from app.managers.invoice_manager import InvoiceManager
from app.models.booking_model import BookingStatus, PaymentStatus, PricingItemType, RentalType
from app.models.invoice_model import Invoice
from app.repositories.invoice_repository import InvoiceSource


class AsyncTransaction:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> bool:
        return False


class MemoryStorage:
    def __init__(self) -> None:
        self.saved: dict[str, bytes] = {}
        self.deleted: list[str] = []

    async def save(self, *, key: str, content: bytes, content_type: str) -> None:
        assert content_type == "application/pdf"
        self.saved[key] = content

    async def read(self, *, key: str) -> bytes:
        return self.saved[key]

    async def delete(self, *, key: str) -> None:
        self.deleted.append(key)
        self.saved.pop(key, None)


def make_source(
    *,
    payment_status: PaymentStatus,
    booking_status: BookingStatus = BookingStatus.COMPLETED,
) -> InvoiceSource:
    customer_id = uuid4()
    booking = SimpleNamespace(
        id=uuid4(),
        customer_id=customer_id,
        booking_status=booking_status,
        payment_status=payment_status,
        total_amount=Decimal("250.00"),
        tax_amount=Decimal("10.00"),
        security_deposit_amount=Decimal("50.00"),
        currency="INR",
        booking_reference="VR-TEST-0001",
        rental_type=RentalType.SELF_DRIVE,
        start_datetime=datetime(2026, 12, 1, 10, tzinfo=UTC),
        end_datetime=datetime(2026, 12, 2, 10, tzinfo=UTC),
    )
    customer = SimpleNamespace(first_name="Ariya", last_name="Tiwari", email="ariya@example.com")
    vehicle = SimpleNamespace(
        manufacturing_year=2026,
        brand="Test",
        model="Sedan",
        registration_number="TEST-1234",
    )
    branch = SimpleNamespace(name="Central", address="Main Road", city="Mumbai")
    pricing_item = SimpleNamespace(
        item_type=PricingItemType.RENTAL,
        description="Vehicle rental",
        amount=Decimal("190.00"),
    )
    return InvoiceSource(
        booking=booking,
        customer=customer,
        vehicle=vehicle,
        pickup_branch=branch,
        dropoff_branch=branch,
        pricing_items=(pricing_item,),
        addons=(),
    )


def make_manager(source: InvoiceSource) -> tuple[InvoiceManager, Mock, MemoryStorage]:
    session = Mock()
    session.begin.return_value = AsyncTransaction()
    session.add = Mock()
    session.flush = AsyncMock()
    storage = MemoryStorage()
    manager = InvoiceManager(session, storage=storage)
    manager.repository = Mock()
    manager.repository.get_by_booking = AsyncMock(return_value=None)
    manager.repository.get_source = AsyncMock(return_value=source)
    manager.repository.next_sequence_value = AsyncMock(return_value=42)
    return manager, session, storage


@pytest.mark.asyncio
async def test_invoice_uses_stored_amounts_and_excludes_refundable_deposit() -> None:
    source = make_source(payment_status=PaymentStatus.PAID)
    manager, session, storage = make_manager(source)

    invoice = await manager.get_or_issue_for_booking(source.booking.id, customer_id=None)

    assert isinstance(invoice, Invoice)
    assert invoice.invoice_number.endswith("-000042")
    assert invoice.subtotal == Decimal("190.00")
    assert invoice.tax_amount == Decimal("10.00")
    assert invoice.total_amount == Decimal("200.00")
    assert invoice.security_deposit_amount == Decimal("50.00")
    assert len(storage.saved) == 1
    assert (await manager.download(invoice)).startswith(b"%PDF-")
    session.add.assert_called_once_with(invoice)


@pytest.mark.asyncio
async def test_invoice_requires_completed_payment_to_be_settled() -> None:
    source = make_source(payment_status=PaymentStatus.UNPAID)
    manager, _, storage = make_manager(source)

    with pytest.raises(ConflictException, match="payment is settled"):
        await manager.get_or_issue_for_booking(source.booking.id, customer_id=None)

    assert storage.saved == {}


@pytest.mark.asyncio
async def test_invoice_requires_booking_to_be_completed() -> None:
    source = make_source(
        payment_status=PaymentStatus.PAID,
        booking_status=BookingStatus.ACTIVE,
    )
    manager, _, storage = make_manager(source)

    with pytest.raises(ConflictException, match="booking is complete"):
        await manager.get_or_issue_for_booking(source.booking.id, customer_id=None)

    assert storage.saved == {}
