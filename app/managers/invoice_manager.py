import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictException, ResourceNotFoundException
from app.integrations.documents import InvoicePdfData, InvoicePdfLine, render_invoice_pdf
from app.integrations.storage import ObjectStorage, create_object_storage
from app.models.booking_model import BookingStatus, PaymentStatus, PricingItemType
from app.models.invoice_model import Invoice
from app.repositories.invoice_repository import InvoiceRepository, InvoiceSource
from app.schemas.invoice_schema import InvoiceResponse


class InvoiceManager:
    def __init__(self, session: AsyncSession, storage: ObjectStorage | None = None) -> None:
        self.session = session
        self.repository = InvoiceRepository(session)
        self.storage = storage

    async def get(self, invoice_id: UUID, *, customer_id: UUID | None) -> Invoice:
        invoice = await self.repository.get_by_id(invoice_id, customer_id=customer_id)
        if invoice is None:
            raise ResourceNotFoundException("Invoice was not found")
        return invoice

    async def get_or_issue_for_booking(
        self, booking_id: UUID, *, customer_id: UUID | None
    ) -> Invoice:
        async with self.session.begin():
            existing = await self.repository.get_by_booking(booking_id)
            if existing is not None:
                self._require_owner(existing.customer_id, customer_id)
                return existing
            source = await self.repository.get_source(booking_id, lock=True)
            if source is None:
                raise ResourceNotFoundException("Booking was not found")
            self._require_owner(source.booking.customer_id, customer_id)
            if source.booking.booking_status != BookingStatus.COMPLETED:
                raise ConflictException(
                    "An invoice is available only after the booking is complete"
                )
            if not (
                source.booking.payment_status == PaymentStatus.PAID
                or (
                    source.booking.payment_status == PaymentStatus.PARTIALLY_REFUNDED
                    and getattr(source.booking, "deposit_settled_at", None) is not None
                )
            ):
                raise ConflictException("An invoice is available only after payment is settled")
            issued_at = datetime.now(UTC)
            sequence = await self.repository.next_sequence_value()
            invoice_number = f"INV-{issued_at.year}-{sequence:06d}"
            invoice_id = uuid4()
            storage_key = f"invoices/{issued_at.year}/{invoice_number}.pdf"
            subtotal = (
                source.booking.total_amount
                - source.booking.tax_amount
                - source.booking.security_deposit_amount
            )
            total_amount = subtotal + source.booking.tax_amount
            if subtotal < Decimal("0.00"):
                raise ConflictException("Booking totals cannot produce a valid invoice")
            invoice_data = InvoicePdfData(
                invoice_number=invoice_number,
                issued_at=issued_at,
                booking_reference=source.booking.booking_reference,
                customer_name=f"{source.customer.first_name} {source.customer.last_name}",
                customer_email=source.customer.email,
                vehicle_description=(
                    f"{source.vehicle.manufacturing_year} {source.vehicle.brand} "
                    f"{source.vehicle.model} ({source.vehicle.registration_number})"
                ),
                rental_type=source.booking.rental_type.value,
                start_datetime=source.booking.start_datetime,
                end_datetime=source.booking.end_datetime,
                pickup_branch=(
                    f"{source.pickup_branch.name}, {source.pickup_branch.address}, "
                    f"{source.pickup_branch.city}"
                ),
                dropoff_branch=(
                    f"{source.dropoff_branch.name}, {source.dropoff_branch.address}, "
                    f"{source.dropoff_branch.city}"
                ),
                currency=source.booking.currency,
                lines=self._invoice_lines(source, subtotal),
                subtotal=subtotal,
                tax_amount=source.booking.tax_amount,
                total_amount=total_amount,
                security_deposit_amount=source.booking.security_deposit_amount,
            )
        pdf_content = await asyncio.to_thread(render_invoice_pdf, invoice_data)
        storage = self.storage or create_object_storage()
        await storage.save(
            key=storage_key,
            content=pdf_content,
            content_type="application/pdf",
        )
        invoice = Invoice(
            id=invoice_id,
            invoice_number=invoice_number,
            booking_id=booking_id,
            customer_id=source.booking.customer_id,
            subtotal=subtotal,
            tax_amount=source.booking.tax_amount,
            total_amount=total_amount,
            security_deposit_amount=source.booking.security_deposit_amount,
            currency=source.booking.currency,
            storage_key=storage_key,
            invoice_pdf_url=f"/api/v1/invoices/{invoice_id}/download",
            issued_at=issued_at,
        )
        try:
            async with self.session.begin():
                self.session.add(invoice)
                await self.session.flush()
        except IntegrityError as error:
            await storage.delete(key=storage_key)
            existing = await self.repository.get_by_booking(booking_id)
            if existing is not None:
                self._require_owner(existing.customer_id, customer_id)
                return existing
            raise ConflictException("Invoice could not be recorded") from error
        except Exception:
            await storage.delete(key=storage_key)
            raise
        return invoice

    async def download(self, invoice: Invoice) -> bytes:
        storage = self.storage or create_object_storage()
        return await storage.read(key=invoice.storage_key)

    @staticmethod
    def response(invoice: Invoice) -> InvoiceResponse:
        return InvoiceResponse.model_validate(invoice)

    @staticmethod
    def _require_owner(invoice_customer_id: UUID, customer_id: UUID | None) -> None:
        if customer_id is not None and invoice_customer_id != customer_id:
            raise ResourceNotFoundException("Invoice was not found")

    @staticmethod
    def _invoice_lines(source: InvoiceSource, subtotal: Decimal) -> tuple[InvoicePdfLine, ...]:
        lines: list[InvoicePdfLine] = []
        for item in source.pricing_items:
            if item.item_type in {
                PricingItemType.TAX,
                PricingItemType.DEPOSIT,
                PricingItemType.ADDON,
            }:
                continue
            amount = -item.amount if item.item_type == PricingItemType.DISCOUNT else item.amount
            lines.append(InvoicePdfLine(description=item.description, amount=amount))
        lines.extend(
            InvoicePdfLine(
                description=f"{addon.addon_name} × {addon.quantity}",
                amount=addon.total_price,
            )
            for addon in source.addons
        )
        if not lines and subtotal != Decimal("0.00"):
            lines.append(InvoicePdfLine(description="Settled booking charges", amount=subtotal))
        else:
            line_total = sum((line.amount for line in lines), Decimal("0.00"))
            adjustment = subtotal - line_total
            if adjustment:
                lines.append(InvoicePdfLine(description="Other booking charges", amount=adjustment))
        return tuple(lines)
