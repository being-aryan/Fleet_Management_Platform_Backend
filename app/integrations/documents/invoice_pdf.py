import textwrap
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

_PAGE_WIDTH = 595.28
_PAGE_HEIGHT = 841.89
_MARGIN = 51.0
_NAVY_RGB = (0.129, 0.275, 0.435)  # #21466f
_BORDER_RGB = (0.718, 0.773, 0.839)  # #b7c5d6
_DARK_RGB = (0.1, 0.1, 0.1)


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


def _pdf_escape(text: str) -> str:
    cleaned = " ".join(text.split())
    safe_latin = cleaned.encode("latin-1", "replace").decode("latin-1")
    return safe_latin.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


class _PdfCanvas:
    """Minimal dependency-free A4 PDF 1.4 canvas using standard Type 1 Helvetica fonts."""

    def __init__(self) -> None:
        self._ops: list[str] = []

    def draw_text(
        self,
        x: float,
        y: float,
        text: str,
        *,
        font: str = "F1",
        size: float = 10.0,
        rgb: tuple[float, float, float] = _DARK_RGB,
    ) -> None:
        r, g, b = rgb
        self._ops.append(
            f"BT /{font} {size:.2f} Tf {r:.3f} {g:.3f} {b:.3f} rg "
            f"1 0 0 1 {x:.2f} {y:.2f} Tm ({_pdf_escape(text)}) Tj ET"
        )

    def draw_right_text(
        self,
        right_x: float,
        y: float,
        text: str,
        *,
        font: str = "F1",
        size: float = 10.0,
        rgb: tuple[float, float, float] = _DARK_RGB,
    ) -> None:
        # Approximate average glyph advance in Helvetica to keep amounts right-aligned cleanly.
        approx_width = len(text) * size * 0.50
        self.draw_text(max(_MARGIN, right_x - approx_width), y, text, font=font, size=size, rgb=rgb)

    def fill_rect(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        *,
        rgb: tuple[float, float, float],
    ) -> None:
        r, g, b = rgb
        self._ops.append(
            f"q {r:.3f} {g:.3f} {b:.3f} rg {x:.2f} {y:.2f} {width:.2f} {height:.2f} re f Q"
        )

    def stroke_rect(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        *,
        rgb: tuple[float, float, float] = _BORDER_RGB,
        line_width: float = 0.5,
    ) -> None:
        r, g, b = rgb
        self._ops.append(
            f"q {line_width:.2f} w {r:.3f} {g:.3f} {b:.3f} RG "
            f"{x:.2f} {y:.2f} {width:.2f} {height:.2f} re S Q"
        )

    def build_pdf(self, *, title: str, author: str) -> bytes:
        stream_bytes = "\n".join(self._ops).encode("latin-1", "replace")
        objects: list[bytes] = [
            b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
            b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
            (
                f"3 0 obj\n<< /Type /Page /Parent 2 0 R "
                f"/MediaBox [0 0 {_PAGE_WIDTH:.2f} {_PAGE_HEIGHT:.2f}] "
                f"/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> "
                f"/Contents 6 0 R >>\nendobj\n"
            ).encode("ascii"),
            b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
            b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>\nendobj\n",
            (
                f"6 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
                + stream_bytes
                + b"\nendstream\nendobj\n"
            ),
            (
                f"7 0 obj\n<< /Title ({_pdf_escape(title)}) "
                f"/Author ({_pdf_escape(author)}) >>\nendobj\n"
            ).encode("latin-1", "replace"),
        ]

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = [0]
        for obj in objects:
            offsets.append(len(out))
            out.extend(obj)

        xref_offset = len(out)
        out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
        out.extend(b"0000000000 65535 f \n")
        for offset in offsets[1:]:
            out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
        out.extend(
            (
                f"trailer\n<< /Size {len(offsets)} /Root 1 0 R /Info 7 0 R >>\n"
                f"startxref\n{xref_offset}\n%%EOF\n"
            ).encode("ascii")
        )
        return bytes(out)


def render_invoice_pdf(data: InvoicePdfData) -> bytes:
    """Render an invoice PDF document without external C imaging dependencies."""
    canvas = _PdfCanvas()
    content_width = _PAGE_WIDTH - (2 * _MARGIN)
    y = _PAGE_HEIGHT - _MARGIN - 12.0

    canvas.draw_text(_MARGIN, y, "VEHICLE RENTAL", font="F2", size=14.0, rgb=_DARK_RGB)
    canvas.draw_right_text(_PAGE_WIDTH - _MARGIN, y, "INVOICE", font="F2", size=18.0, rgb=_NAVY_RGB)
    y -= 28.0

    for label in (
        f"Invoice number: {data.invoice_number}",
        f"Issued: {_date(data.issued_at)}",
    ):
        canvas.draw_text(_MARGIN, y, label, size=10.0)
        y -= 15.0

    y -= 10.0
    canvas.draw_text(_MARGIN, y, "Bill to", font="F2", size=11.0)
    y -= 15.0
    for line in (data.customer_name, data.customer_email):
        canvas.draw_text(_MARGIN, y, line, size=10.0)
        y -= 14.0

    y -= 10.0
    canvas.draw_text(_MARGIN, y, "Rental details", font="F2", size=11.0)
    y -= 15.0
    detail_lines = (
        f"Booking: {data.booking_reference}",
        f"Vehicle: {data.vehicle_description}",
        f"Rental type: {data.rental_type.replace('_', ' ').title()}",
        f"Start: {_date(data.start_datetime)}",
        f"End: {_date(data.end_datetime)}",
        f"Pickup branch: {data.pickup_branch}",
        f"Drop-off branch: {data.dropoff_branch}",
    )
    for detail in detail_lines:
        for wrapped in textwrap.wrap(detail, width=88) or [detail]:
            canvas.draw_text(_MARGIN, y, wrapped, size=10.0)
            y -= 14.0

    y -= 16.0
    desc_col_width = content_width * 0.70
    amt_col_width = content_width * 0.30
    row_height = 22.0

    # Table header
    canvas.fill_rect(_MARGIN, y - row_height, content_width, row_height, rgb=_NAVY_RGB)
    canvas.stroke_rect(_MARGIN, y - row_height, desc_col_width, row_height)
    canvas.stroke_rect(_MARGIN + desc_col_width, y - row_height, amt_col_width, row_height)
    canvas.draw_text(
        _MARGIN + 8.0, y - 15.0, "Description", font="F2", size=10.0, rgb=(1.0, 1.0, 1.0)
    )
    canvas.draw_right_text(
        _PAGE_WIDTH - _MARGIN - 8.0,
        y - 15.0,
        "Amount",
        font="F2",
        size=10.0,
        rgb=(1.0, 1.0, 1.0),
    )
    y -= row_height

    table_rows: list[tuple[str, str, bool]] = [
        (line.description, _money(data.currency, line.amount), False) for line in data.lines
    ]
    table_rows.extend(
        [
            ("Subtotal", _money(data.currency, data.subtotal), False),
            ("Tax", _money(data.currency, data.tax_amount), False),
            ("Invoice total", _money(data.currency, data.total_amount), True),
            (
                "Refundable security deposit (excluded from invoice total)",
                _money(data.currency, data.security_deposit_amount),
                False,
            ),
        ]
    )

    for desc, amount_str, is_bold in table_rows:
        if y - row_height < _MARGIN:
            break
        font = "F2" if is_bold else "F1"
        canvas.stroke_rect(_MARGIN, y - row_height, desc_col_width, row_height)
        canvas.stroke_rect(_MARGIN + desc_col_width, y - row_height, amt_col_width, row_height)
        canvas.draw_text(_MARGIN + 8.0, y - 15.0, desc[:82], font=font, size=9.5)
        canvas.draw_right_text(
            _PAGE_WIDTH - _MARGIN - 8.0, y - 15.0, amount_str, font=font, size=9.5
        )
        y -= row_height

    return canvas.build_pdf(
        title=f"Invoice {data.invoice_number}",
        author="Vehicle Rental Platform",
    )
