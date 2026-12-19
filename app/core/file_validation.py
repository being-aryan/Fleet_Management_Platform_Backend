import re
import zlib

from app.core.exceptions import ApplicationException

PDF_ACTIVE_CONTENT_PATTERN = re.compile(
    rb"/(?:JavaScript|JS|Launch|OpenAction|AA|RichMedia|EmbeddedFile|SubmitForm)\b"
)
_PDF_HEX_ESCAPE = re.compile(rb"#([0-9a-fA-F]{2})")


class InvalidFileException(ApplicationException):
    status_code = 422
    code = "invalid_file"


def sanitize_image(content: bytes, *, content_type: str) -> tuple[bytes, str]:
    if content_type == "image/jpeg" and content.startswith(b"\xff\xd8\xff"):
        return _strip_jpeg_metadata(content), ".jpg"
    if content_type == "image/png" and content.startswith(b"\x89PNG\r\n\x1a\n"):
        return _strip_png_metadata(content), ".png"
    raise InvalidFileException("Only valid JPEG and PNG images are accepted")


def validate_pdf(content: bytes, *, content_type: str) -> None:
    if content_type != "application/pdf" or not content.startswith(b"%PDF-"):
        raise InvalidFileException("Only PDF documents are accepted")
    normalized = _PDF_HEX_ESCAPE.sub(
        lambda match: bytes.fromhex(match.group(1).decode("ascii")), content
    )
    if PDF_ACTIVE_CONTENT_PATTERN.search(normalized):
        raise InvalidFileException("PDF documents with embedded scripts or actions are rejected")


def _strip_jpeg_metadata(content: bytes) -> bytes:
    output = bytearray(content[:2])
    position = 2
    found_image_data = False
    found_frame = False
    while position < len(content):
        if content[position] != 0xFF:
            raise InvalidFileException("JPEG image structure is invalid")
        marker_start = position
        while position < len(content) and content[position] == 0xFF:
            position += 1
        if position >= len(content):
            break
        marker = content[position]
        position += 1
        if marker == 0xDA:
            eoi_pos = content.find(b"\xff\xd9", marker_start + 2)
            if eoi_pos == -1:
                raise InvalidFileException("JPEG image is missing end-of-image marker")
            output.extend(content[marker_start : eoi_pos + 2])
            found_image_data = True
            break
        if marker in {0xD8, 0xD9, 0x01, *range(0xD0, 0xD8)}:
            output.extend(content[marker_start:position])
            if marker == 0xD9:
                break
            continue
        if position + 2 > len(content):
            raise InvalidFileException("JPEG image structure is truncated")
        segment_length = int.from_bytes(content[position : position + 2], "big")
        segment_end = position + segment_length
        if segment_length < 2 or segment_end > len(content):
            raise InvalidFileException("JPEG image structure is invalid")
        if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
            frame_start = position + 2
            if segment_length < 7:
                raise InvalidFileException("JPEG frame header is invalid")
            height = int.from_bytes(content[frame_start + 1 : frame_start + 3], "big")
            width = int.from_bytes(content[frame_start + 3 : frame_start + 5], "big")
            if width < 1 or height < 1 or width * height > 25_000_000:
                raise InvalidFileException("JPEG image dimensions exceed the allowed limit")
            found_frame = True
        if marker not in {0xFE, *range(0xE1, 0xF0)}:
            output.extend(content[marker_start:segment_end])
        position = segment_end
    if not found_image_data or not found_frame or len(output) < 4:
        raise InvalidFileException("JPEG image is incomplete")
    return bytes(output)


def _strip_png_metadata(content: bytes) -> bytes:
    signature = content[:8]
    output = bytearray(signature)
    position = 8
    saw_header = False
    saw_end = False
    while position + 12 <= len(content):
        chunk_start = position
        chunk_size = int.from_bytes(content[position : position + 4], "big")
        chunk_type = content[position + 4 : position + 8]
        chunk_end = position + 12 + chunk_size
        if chunk_end > len(content):
            raise InvalidFileException("PNG image structure is truncated")
        chunk_crc = int.from_bytes(content[chunk_end - 4 : chunk_end], "big")
        computed_crc = zlib.crc32(content[position + 4 : chunk_end - 4]) & 0xFFFFFFFF
        if chunk_crc != computed_crc:
            raise InvalidFileException("PNG image chunk checksum is invalid")
        if chunk_type == b"IHDR":
            if chunk_size != 13:
                raise InvalidFileException("PNG image header is invalid")
            width = int.from_bytes(content[position + 8 : position + 12], "big")
            height = int.from_bytes(content[position + 12 : position + 16], "big")
            if width < 1 or height < 1 or width * height > 25_000_000:
                raise InvalidFileException("PNG image dimensions exceed the allowed limit")
            saw_header = True
        if chunk_type not in {b"eXIf", b"tEXt", b"zTXt", b"iTXt"}:
            output.extend(content[chunk_start:chunk_end])
        position = chunk_end
        if chunk_type == b"IEND":
            saw_end = True
            break
    if not saw_header or not saw_end:
        raise InvalidFileException("PNG image is incomplete")
    return bytes(output)
