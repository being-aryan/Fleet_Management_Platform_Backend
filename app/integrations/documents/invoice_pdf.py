from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


@dataclass(frozen=True)
class InvoicePdfLine:
    description: str
    amount: Decimal


@dataclass(frozen=True)
class InvoicePdfData:
    invoice_number: str
    issued_at: datetime
    booking_reference: str
    customer_name: str
    customer_email: str
    vehicle_description: str
    rental_type: str
    start_datetime: datetime
    end_datetime: datetime
    pickup_branch: str
    dropoff_branch: str
    currency: str
    lines: tuple[InvoicePdfLine, ...]
    subtotal: Decimal
    tax_amount: Decimal
    total_amount: Decimal
    security_deposit_amount: Decimal


def _money(currency: str, amount: Decimal) -> str:
    return f"{currency} {amount:,.2f}"


def _date(value: datetime) -> str:
    return value.strftime("%d %b %Y, %H:%M %Z")


def render_invoice_pdf(data: InvoicePdfData) -> bytes:
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=f"Invoice {data.invoice_number}",
        author="Vehicle Rental Platform",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "InvoiceTitle",
        parent=styles["Title"],
        alignment=TA_RIGHT,
        textColor=colors.HexColor("#21466f"),
    )
    label_style = ParagraphStyle("InvoiceLabel", parent=styles["BodyText"], leading=14)
    elements = [
        Table(
            [[Paragraph("VEHICLE RENTAL", styles["Heading2"]), Paragraph("INVOICE", title_style)]],
            colWidths=[90 * mm, 90 * mm],
            style=TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 12),
                ]
            ),
        ),
        Paragraph(f"Invoice number: {escape(data.invoice_number)}", label_style),
        Paragraph(f"Issued: {_date(data.issued_at)}", label_style),
        Spacer(1, 8 * mm),
        Paragraph("Bill to", styles["Heading3"]),
        Paragraph(escape(data.customer_name), label_style),
        Paragraph(escape(data.customer_email), label_style),
        Spacer(1, 5 * mm),
        Paragraph("Rental details", styles["Heading3"]),
        Paragraph(f"Booking: {escape(data.booking_reference)}", label_style),
        Paragraph(f"Vehicle: {escape(data.vehicle_description)}", label_style),
        Paragraph(
            f"Rental type: {escape(data.rental_type.replace('_', ' ').title())}", label_style
        ),
        Paragraph(f"Start: {_date(data.start_datetime)}", label_style),
        Paragraph(f"End: {_date(data.end_datetime)}", label_style),
        Paragraph(f"Pickup branch: {escape(data.pickup_branch)}", label_style),
        Paragraph(f"Drop-off branch: {escape(data.dropoff_branch)}", label_style),
        Spacer(1, 8 * mm),
    ]
    rows: list[list[object]] = [["Description", "Amount"]]
    amount_style = ParagraphStyle("InvoiceAmount", parent=styles["BodyText"], alignment=TA_RIGHT)
    for line in data.lines:
        rows.append(
            [
                Paragraph(escape(line.description), label_style),
                Paragraph(escape(_money(data.currency, line.amount)), amount_style),
            ]
        )
    rows.extend(
        [
            ["Subtotal", Paragraph(escape(_money(data.currency, data.subtotal)), amount_style)],
            ["Tax", Paragraph(escape(_money(data.currency, data.tax_amount)), amount_style)],
            [
                "Invoice total",
                Paragraph(escape(_money(data.currency, data.total_amount)), amount_style),
            ],
            [
                "Refundable security deposit (excluded from invoice total)",
                Paragraph(
                    escape(_money(data.currency, data.security_deposit_amount)), amount_style
                ),
            ],
        ]
    )
    table = Table(rows, colWidths=[125 * mm, 55 * mm], repeatRows=1, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#21466f")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#b7c5d6")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ("FONTNAME", (0, -2), (-1, -2), "Helvetica-Bold"),
            ]
        )
    )
    elements.append(table)
    document.build(elements)
    return buffer.getvalue()
