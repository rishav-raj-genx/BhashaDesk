"""Counted multipart uploads and parser-validated, server-owned receipt storage."""

from __future__ import annotations

import asyncio
import hashlib
import io
import math
import os
import re
import stat
import struct
import unicodedata
import warnings
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast
from urllib.parse import unquote
from uuid import uuid4

from PIL import Image, UnidentifiedImageError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import Request

from bhashadesk.errors import DomainError
from bhashadesk.models import DocumentRecord, OperatorPrincipal, Principal
from bhashadesk.ocr import (
    _PDF_LOCK,
    MAX_BYTES,
    MAX_DOCUMENT_PIXELS,
    MAX_PAGE_PIXELS,
    MediaType,
    _pdf_module,
)

if TYPE_CHECKING:
    from bhashadesk.app import Services

MAX_MULTIPART = 10_100_000


def failure(code: str, message: str) -> DomainError:
    return DomainError(code, message)


def operator_actor(operator: OperatorPrincipal) -> Principal:
    return Principal(
        subject=str(operator.operator_id),
        workspace_id=operator.workspace_id,
        client_id="operator-console",
        scopes=frozenset({"mcp:read", "mcp:write"}),
    )


class ReceiptParser(MultiPartParser):
    def __init__(self, request: Request, stream: AsyncGenerator[bytes, None]) -> None:
        super().__init__(request.headers, stream, max_files=1, max_fields=0, max_part_size=1024)
        self.file_bytes = 0
        self.header_bytes = 0
        self.ended = False

    def on_part_begin(self) -> None:
        super().on_part_begin()
        self.file_bytes = 0
        self.header_bytes = 0

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._current_part.file is not None:
            self.file_bytes += end - start
            if self.file_bytes > MAX_BYTES:
                raise failure("UPLOAD_TOO_LARGE", "File exceeds 10,000,000 bytes.")
        super().on_part_data(data, start, end)

    def _header_limit(self, count: int) -> None:
        self.header_bytes += count
        if self.header_bytes > 8192:
            raise MultiPartException("Multipart headers exceed the allowed size.")

    def on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._header_limit(end - start)
        super().on_header_field(data, start, end)

    def on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._header_limit(end - start)
        super().on_header_value(data, start, end)

    def on_end(self) -> None:
        self.ended = True


async def document_part(request: Request) -> UploadFile:
    async def chunks() -> AsyncGenerator[bytes, None]:
        async for chunk in request.stream():
            for offset in range(0, len(chunk), 65_536):
                yield chunk[offset : offset + 65_536]

    parser = ReceiptParser(request, chunks())
    try:
        async with asyncio.timeout(30):
            form = await parser.parse()
        values = form.multi_items()
        if (
            not parser.ended
            or len(values) != 1
            or values[0][0] != "file"
            or not isinstance(values[0][1], UploadFile)
        ):
            await form.close()
            raise failure("INVALID_UPLOAD", "Supply exactly one complete file part named file.")
        return values[0][1]
    except (MultiPartException, ValueError):
        raise failure("INVALID_UPLOAD", "Malformed multipart upload.") from None
    finally:
        # Also close partially-created spools on cancellation and incomplete final boundaries.
        if not parser.ended:
            for spool in parser._files_to_close_on_error:
                await asyncio.to_thread(spool.close)


class _Rect(Protocol):
    width: float
    height: float


class _Page(Protocol):
    rect: _Rect

    def get_text(self, option: str) -> str: ...


class _Pdf(Protocol):
    page_count: int
    needs_pass: bool
    is_repaired: bool

    def load_page(self, number: int) -> _Page: ...
    def xref_length(self) -> int: ...
    def xref_object(self, number: int) -> str: ...
    def close(self) -> None: ...


class _PdfLibrary(Protocol):
    def open(self, *, stream: bytes, filetype: str) -> _Pdf: ...


@contextmanager
def _open_pdf(data: bytes) -> Iterator[_Pdf]:
    module = _pdf_module()
    library = cast(_PdfLibrary, cast(object, module))
    with _PDF_LOCK:
        errors = module.TOOLS.mupdf_display_errors()
        diagnostic_warnings = module.TOOLS.mupdf_display_warnings()
        pdf: _Pdf | None = None
        try:
            module.TOOLS.mupdf_display_errors(False)
            module.TOOLS.mupdf_display_warnings(False)
            pdf = library.open(stream=data, filetype="pdf")
            yield pdf
        finally:
            try:
                if pdf is not None:
                    pdf.close()
            finally:
                module.TOOLS.mupdf_warnings(True)
                module.TOOLS.mupdf_display_errors(errors)
                module.TOOLS.mupdf_display_warnings(diagnostic_warnings)


def _validate_pdf(data: bytes) -> None:
    if (
        not data.startswith(b"%PDF-")
        or re.search(rb"startxref\s+[0-9]+\s+%%EOF\s*\Z", data) is None
    ):
        raise ValueError("Invalid PDF framing")
    active = (
        b"/JavaScript",
        b"/JS",
        b"/AA",
        b"/OpenAction",
        b"/Launch",
        b"/EmbeddedFile",
        b"/RichMedia",
        b"/URI",
        b"/GoToR",
        b"/XFA",
        b"/Encrypt",
    )
    if any(token in data for token in active):
        raise ValueError("Active PDF content")
    with _open_pdf(data) as pdf:
        if (
            pdf.needs_pass
            or pdf.is_repaired
            or not 1 <= pdf.page_count <= 20
            or not 1 <= pdf.xref_length() <= 10_000
        ):
            raise ValueError("Invalid PDF structure")
        for number in range(1, pdf.xref_length()):
            # Inspect decoded dictionaries for compressed or escaped active names.
            object_text = pdf.xref_object(number)
            decoded = re.sub(
                r"#([0-9a-fA-F]{2})", lambda match: chr(int(match[1], 16)), object_text
            ).encode("utf-8")
            if any(token in decoded for token in active):
                raise ValueError("Active PDF object")
        pixels = 0
        for number in range(pdf.page_count):
            page = pdf.load_page(number)
            width, height = page.rect.width, page.rect.height
            if not all(math.isfinite(value) and value > 0 for value in (width, height)):
                raise ValueError("Invalid page dimensions")
            count = math.ceil(width * 150 / 72) * math.ceil(height * 150 / 72)
            pixels += count
            if count > MAX_PAGE_PIXELS or pixels > MAX_DOCUMENT_PIXELS:
                raise ValueError("PDF exceeds pixel budget")
            page.get_text("text")


def _jpeg_end(data: bytes) -> int:
    offset = 2
    in_scan = False
    while offset < len(data):
        if in_scan:
            marker = data.find(b"\xff", offset)
            if marker < 0:
                break
            offset = marker
        if data[offset] != 255:
            raise ValueError("Invalid JPEG marker")
        while offset < len(data) and data[offset] == 255:
            offset += 1
        if offset >= len(data):
            break
        code = data[offset]
        offset += 1
        if (code == 0 and in_scan) or 208 <= code <= 215:
            continue
        if code == 217:
            return offset
        in_scan = False
        if offset + 2 > len(data):
            break
        size = int.from_bytes(data[offset : offset + 2], "big")
        if size < 2:
            break
        offset += size
        in_scan = code == 218
    raise ValueError("Incomplete JPEG")


def validate_document(data: bytes, declared: str | None) -> MediaType:
    detected: MediaType
    if data.startswith(b"%PDF-"):
        detected = "application/pdf"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        detected = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        detected = "image/jpeg"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        detected = "image/webp"
    else:
        raise failure("UNSUPPORTED_MEDIA_TYPE", "Use a PDF, PNG, JPEG or WebP receipt.")
    if declared != detected:
        raise failure("UNSUPPORTED_MEDIA_TYPE", "Declared MIME type must match the file content.")
    try:
        if detected == "application/pdf":
            _validate_pdf(data)
        else:
            if detected == "image/webp" and int.from_bytes(data[4:8], "little") + 8 != len(data):
                raise ValueError("Trailing WebP data")
            if detected == "image/jpeg" and _jpeg_end(data) != len(data):
                raise ValueError("Trailing JPEG data")
            if detected == "image/png":
                offset = 8
                kind = b""
                while offset + 12 <= len(data):
                    size = struct.unpack(">I", data[offset : offset + 4])[0]
                    kind = data[offset + 4 : offset + 8]
                    offset += size + 12
                    if kind == b"IEND":
                        break
                if offset != len(data) or kind != b"IEND":
                    raise ValueError("Trailing or incomplete PNG data")
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(data)) as image:
                    frames: object = getattr(image, "n_frames", 1)
                    if image.width * image.height > MAX_PAGE_PIXELS or frames != 1:
                        raise ValueError("Image resource limit")
                    image.verify()
                with Image.open(io.BytesIO(data)) as image:
                    image.load()
    except (
        ValueError,
        RuntimeError,
        OSError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        raise failure(
            "INVALID_DOCUMENT", "Receipt is corrupt, active or exceeds parser limits."
        ) from None
    return detected


def display_name(value: str | None) -> str:
    name = (
        unicodedata.normalize("NFKC", unquote(value or "receipt")).replace("\\", "/").split("/")[-1]
    )
    name = "".join(char for char in name if not unicodedata.category(char).startswith("C"))
    return name.strip(" .")[:180] or "receipt"


def _directory(root: Path) -> tuple[Path, int]:
    absolute = root.absolute()
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for segment in (*absolute.parts[1:], "uploads"):
            with suppress(FileExistsError):
                os.mkdir(segment, mode=0o700, dir_fd=descriptor)
            child = os.open(
                segment, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor
            )
            os.close(descriptor)
            descriptor = child
        return absolute / "uploads", descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _save(upload: UploadFile, operator: OperatorPrincipal, services: Services) -> DocumentRecord:
    directory, descriptor = _directory(services.settings.data_dir)
    name = uuid4().hex
    created = False
    try:
        descriptor_file = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=descriptor
        )
        created = True
        digest, count = hashlib.sha256(), 0
        data = bytearray()
        upload.file.seek(0)
        with os.fdopen(descriptor_file, "wb") as target:
            while chunk := upload.file.read(65_536):
                count += len(chunk)
                if count > MAX_BYTES:
                    raise failure("UPLOAD_TOO_LARGE", "File exceeds 10,000,000 bytes.")
                digest.update(chunk)
                data.extend(chunk)
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
        if count == 0:
            raise failure("INVALID_DOCUMENT", "Receipt must not be empty.")
        media = validate_document(bytes(data), upload.content_type)
        actor = operator_actor(operator)
        return DocumentRecord(
            document_id=uuid4(),
            workspace_id=actor.workspace_id,
            subject=actor.subject,
            client_id=actor.client_id,
            file_hash=digest.hexdigest(),
            filename=display_name(upload.filename),
            media_type=media,
            stored_path=directory / name,
            size_bytes=count,
            created_at=datetime.now(UTC).replace(microsecond=0),
        )
    except BaseException:
        if created:
            os.unlink(name, dir_fd=descriptor)
        raise
    finally:
        os.close(descriptor)


async def receive_document(
    upload: UploadFile, principal: OperatorPrincipal, services: Services
) -> DocumentRecord:
    task = asyncio.create_task(asyncio.to_thread(_save, upload, principal, services))
    document: DocumentRecord | None = None
    try:
        try:
            document = await asyncio.shield(task)
        except asyncio.CancelledError:
            document = await task
            raise
        persist = asyncio.create_task(asyncio.to_thread(services.store.persist_document, document))
        try:
            await asyncio.shield(persist)
        except asyncio.CancelledError:
            await persist
            # A completed durable operation remains available to the authenticated owner.
            document = None
            raise
        return document
    except OSError:
        if document is not None:
            await asyncio.to_thread(document.stored_path.unlink, missing_ok=True)
        raise failure("STORAGE_UNHEALTHY", "Upload storage is unavailable.") from None
    except BaseException:
        if document is not None:
            await asyncio.to_thread(document.stored_path.unlink, missing_ok=True)
        raise


def read_document(document: DocumentRecord, services: Services) -> bytes:
    directory, descriptor = _directory(services.settings.data_dir)
    try:
        if document.stored_path.parent != directory:
            raise failure("DOCUMENT_NOT_FOUND", "The document is not available.")
        fd = os.open(
            document.stored_path.name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=descriptor,
        )
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise failure("DOCUMENT_NOT_FOUND", "The document is not available.")
            data = stream.read(MAX_BYTES + 1)
        if (
            len(data) != document.size_bytes
            or hashlib.sha256(data).hexdigest() != document.file_hash
        ):
            raise failure("DOCUMENT_NOT_FOUND", "The document is not available.")
        return data
    except OSError:
        raise failure("DOCUMENT_NOT_FOUND", "The document is not available.") from None
    finally:
        os.close(descriptor)
