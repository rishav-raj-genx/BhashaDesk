"""Bounded local OCR. Scan text needs review: bundled PP-OCR has no Devanagari.

Digital boxes use unrotated PDF points, scan boxes use rendered PDF points;
image boxes use oriented pixels. RapidOCR/PaddleOCR code is Apache-2.0;
PyMuPDF uses AGPL/commercial licensing. No runtime model provisioning runs.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import importlib.util
import math
import threading
import warnings
from functools import cache
from io import BytesIO
from pathlib import Path
from typing import Literal, Protocol, cast
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, RootModel, ValidationError

from bhashadesk.errors import DependencyError, DomainError
from bhashadesk.models import (
    ExtractionMethod,
    OcrLine,
    OcrResult,
    OcrReview,
    OcrReviewCode,
)
from bhashadesk.settings import Settings

MediaType = Literal["application/pdf", "image/png", "image/jpeg", "image/webp"]
MAX_BYTES = 10_000_000
MAX_PAGE_PIXELS = 20_000_000
MAX_DOCUMENT_PIXELS = 100_000_000
SCALE = 150 / 72
# MuPDF is not thread safe. Serialize its complete document lifecycle.
_PDF_LOCK = threading.Lock()
ASSETS = {
    "det": (
        "ch_PP-OCRv4_det_infer.onnx",
        "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9",
    ),
    "rec": (
        "ch_PP-OCRv4_rec_infer.onnx",
        "48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b",
    ),
    "cls": (
        "ch_ppocr_mobile_v2.0_cls_infer.onnx",
        "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    ),
}


class OcrBusyError(DomainError):
    def __init__(self) -> None:
        super().__init__("OCR_BUSY", "Both OCR workers are occupied; retry later.", True)


class OcrTimeoutError(DomainError):
    def __init__(self) -> None:
        super().__init__("OCR_TIMEOUT", "Local OCR exceeded its response deadline.", True)


class OcrInvalidDocumentError(DomainError):
    def __init__(self) -> None:
        super().__init__("OCR_INVALID_DOCUMENT", "Document is invalid or exceeds local OCR limits.")


class _Rect(Protocol):
    width: float
    height: float


class _Pixmap(Protocol):
    def tobytes(self, output: str) -> bytes: ...


class _Page(Protocol):
    rect: _Rect

    def get_text(self, option: str, *, sort: bool, flags: int) -> object: ...
    def get_pixmap(self, *, dpi: int, alpha: bool) -> _Pixmap: ...


class _Document(Protocol):
    page_count: int
    is_encrypted: bool
    is_repaired: bool

    def load_page(self, number: int) -> _Page: ...
    def close(self) -> None: ...


class _PdfModule(Protocol):
    TOOLS: _PdfTools

    def open(self, *, stream: bytes, filetype: str) -> _Document: ...


class _PdfTools(Protocol):
    def mupdf_display_errors(self, value: bool | None = None) -> bool: ...
    def mupdf_display_warnings(self, value: bool | None = None) -> bool: ...
    def mupdf_warnings(self, reset: bool) -> str: ...


class _Recognizer(Protocol):
    def __call__(self, image: bytes) -> object: ...


class _RecognizerFactory(Protocol):
    def __call__(
        self,
        *,
        det_model_path: str,
        rec_model_path: str,
        cls_model_path: str,
        intra_op_num_threads: int,
        inter_op_num_threads: int,
        text_score: float,
    ) -> _Recognizer: ...


class _Span(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str


class _TextLine(BaseModel):
    model_config = ConfigDict(extra="ignore")
    bbox: tuple[float, float, float, float]
    spans: list[_Span]


class _Block(BaseModel):
    model_config = ConfigDict(extra="ignore")
    lines: list[_TextLine] = Field(default_factory=list)


class _PageText(BaseModel):
    model_config = ConfigDict(extra="ignore")
    blocks: list[_Block]


class _Rows(RootModel[list[tuple[list[tuple[float, float]], str, float]]]):
    """Validate native OCR output before building domain evidence."""


@cache
def _pdf_module() -> _PdfModule:
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                r"builtin type (SwigPyPacked|SwigPyObject|swigvarlink) has no __module__ attribute",
                DeprecationWarning,
            )
            module = cast(_PdfModule, importlib.import_module("pymupdf"))
        return module
    except Exception:
        raise DependencyError() from None


def _pixels(width: float, height: float, dpi: int = 72) -> int:
    if not math.isfinite(width) or not math.isfinite(height) or width <= 0 or height <= 0:
        raise OcrInvalidDocumentError()
    pixels = math.ceil(width * dpi / 72) * math.ceil(height * dpi / 72)
    if pixels > MAX_PAGE_PIXELS:
        raise OcrInvalidDocumentError()
    return pixels


class OcrEngine:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._slots = threading.BoundedSemaphore(2)
        self._model_lock = threading.Lock()
        self._models: list[_Recognizer] = []
        self._initialized = False
        self._tasks: set[asyncio.Task[OcrResult]] = set()

    def warmup(self) -> None:
        """Synchronous provisioning check; async startup must offload this call."""
        with self._model_lock:
            self._warmup()

    def _warmup(self) -> None:
        try:
            spec = importlib.util.find_spec("rapidocr_onnxruntime")
            if spec is None or spec.origin is None:
                raise DependencyError()
            directory = self._settings.ocr_model_dir or Path(spec.origin).parent / "models"
            paths: dict[str, str] = {}
            for kind, (filename, digest) in ASSETS.items():
                path = directory / filename
                if (
                    not path.is_file()
                    or path.stat().st_size > 20_000_000
                    or hashlib.sha256(path.read_bytes()).hexdigest() != digest
                ):
                    raise DependencyError()
                paths[kind] = str(path.absolute())
            if self._initialized:
                return
            module = importlib.import_module("rapidocr_onnxruntime")
            factory = cast(_RecognizerFactory, module.RapidOCR)
            self._models = [
                factory(
                    det_model_path=paths["det"],
                    rec_model_path=paths["rec"],
                    cls_model_path=paths["cls"],
                    intra_op_num_threads=2,
                    inter_op_num_threads=1,
                    text_score=0.0,
                )
                for _ in range(2)
            ]
            self._initialized = True
        except DomainError:
            raise
        except Exception:
            # Native/library failures cross a fixed public dependency boundary.
            raise DependencyError() from None

    def _recognize(self, image: bytes, page: int, *, pdf: bool) -> list[OcrLine]:
        self.warmup()
        with self._model_lock:
            recognizer = self._models.pop()
        try:
            output: object = recognizer(image)
            if not isinstance(output, tuple) or len(output) != 2:
                raise DependencyError()
            raw: object = output[0]
            rows = _Rows.model_validate([] if raw is None else raw).root
            lines: list[OcrLine] = []
            for box, text, confidence in rows:
                if not text.strip():
                    continue
                if len(box) != 4:
                    raise DependencyError()
                divisor = SCALE if pdf else 1
                lines.append(
                    OcrLine(
                        page=page,
                        line=len(lines) + 1,
                        text=text,
                        bounding_box=(
                            min(p[0] for p in box) / divisor,
                            min(p[1] for p in box) / divisor,
                            max(p[0] for p in box) / divisor,
                            max(p[1] for p in box) / divisor,
                        ),
                        coordinate_space="rendered_pdf_points" if pdf else "image_pixels",
                        confidence=confidence,
                        method=ExtractionMethod.OCR,
                    )
                )
            return lines
        except DomainError:
            raise
        except Exception:
            raise DependencyError() from None
        finally:
            with self._model_lock:
                self._models.append(recognizer)

    def _pdf(self, data: bytes) -> tuple[list[OcrLine], int, list[int]]:
        module = _pdf_module()
        document: _Document | None = None
        errors = module.TOOLS.mupdf_display_errors()
        warning_output = module.TOOLS.mupdf_display_warnings()
        module.TOOLS.mupdf_display_errors(False)
        module.TOOLS.mupdf_display_warnings(False)
        try:
            document = module.open(stream=data, filetype="pdf")
            if document.is_encrypted or document.is_repaired or not 1 <= document.page_count <= 20:
                raise OcrInvalidDocumentError()
            budget = 0
            for index in range(document.page_count):
                page = document.load_page(index)
                budget += _pixels(page.rect.width, page.rect.height, 150)
                if budget > MAX_DOCUMENT_PIXELS:
                    raise OcrInvalidDocumentError()
            lines: list[OcrLine] = []
            scans: list[int] = []
            for index in range(document.page_count):
                page = document.load_page(index)
                parsed = _PageText.model_validate(page.get_text("dict", sort=True, flags=3))
                page_lines = [
                    OcrLine(
                        page=index + 1,
                        line=number + 1,
                        text="".join(span.text for span in line.spans),
                        bounding_box=line.bbox,
                        method=ExtractionMethod.PDF_TEXT,
                    )
                    for number, line in enumerate(
                        line for block in parsed.blocks for line in block.lines
                    )
                ]
                count = sum(not char.isspace() for line in page_lines for char in line.text)
                lines.extend(page_lines)
                if count < 30:
                    scans.append(index + 1)
                    pixmap = page.get_pixmap(dpi=150, alpha=False)
                    recognized = self._recognize(pixmap.tobytes("png"), index + 1, pdf=True)
                    lines.extend(
                        line.model_copy(update={"line": len(page_lines) + n + 1})
                        for n, line in enumerate(recognized)
                    )
            return lines, document.page_count, scans
        except DomainError:
            raise
        except Exception:
            raise OcrInvalidDocumentError() from None
        finally:
            try:
                if document is not None:
                    document.close()
            finally:
                module.TOOLS.mupdf_warnings(reset=True)
                module.TOOLS.mupdf_display_errors(errors)
                module.TOOLS.mupdf_display_warnings(warning_output)

    def _image(self, data: bytes, media_type: MediaType) -> list[OcrLine]:
        expected = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}
        signatures = {
            "image/png": data.startswith(b"\x89PNG\r\n\x1a\n"),
            "image/jpeg": data.startswith(b"\xff\xd8\xff"),
            "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP",
        }
        if not signatures.get(media_type, False):
            raise OcrInvalidDocumentError()
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(BytesIO(data)) as image:
                    if image.format != expected[media_type] or getattr(image, "n_frames", 1) != 1:
                        raise OcrInvalidDocumentError()
                    _pixels(*image.size)
                    image.verify()
                with (
                    Image.open(BytesIO(data)) as image,
                    ImageOps.exif_transpose(image) as oriented,
                    oriented.convert("RGB") as rgb,
                    BytesIO() as buffer,
                ):
                    _pixels(*rgb.size)
                    rgb.save(buffer, format="PNG")
                    image_data = buffer.getvalue()
        except (
            OSError,
            ValueError,
            KeyError,
            SyntaxError,
            EOFError,
            OverflowError,
            UnidentifiedImageError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
        ):
            raise OcrInvalidDocumentError() from None
        return self._recognize(image_data, 1, pdf=False)

    def _extract(self, path: Path, media_type: MediaType) -> OcrResult:
        try:
            with path.open("rb") as stream:
                data = stream.read(MAX_BYTES + 1)
            if not data or len(data) > MAX_BYTES:
                raise OcrInvalidDocumentError()
            if media_type == "application/pdf":
                if not data.startswith(b"%PDF-"):
                    raise OcrInvalidDocumentError()
                with _PDF_LOCK:
                    lines, pages, scans = self._pdf(data)
            else:
                lines, pages, scans = self._image(data, media_type), 1, [1]
            reasons = [
                OcrReview(page=page, code=OcrReviewCode.SCRIPT_SUPPORT_LIMITED) for page in scans
            ]
            for page in range(1, pages + 1):
                page_lines = [line for line in lines if line.page == page and line.text.strip()]
                if not page_lines:
                    reasons.append(OcrReview(page=page, code=OcrReviewCode.NO_TEXT))
                if any(
                    line.confidence is not None and line.confidence < 0.8 for line in page_lines
                ):
                    reasons.append(OcrReview(page=page, code=OcrReviewCode.LOW_CONFIDENCE))
            methods = {line.method for line in lines}
            method = (
                ExtractionMethod.MIXED
                if len(methods) > 1
                else next(iter(methods), ExtractionMethod.OCR)
            )
            return OcrResult(
                document_id=uuid4(),
                lines=tuple(lines),
                extraction_method=method,
                total_pages=pages,
                review_reasons=tuple(reasons),
            )
        except DomainError:
            raise
        except (OSError, ValidationError):
            raise OcrInvalidDocumentError() from None

    def _worker(self, path: Path, media_type: MediaType) -> OcrResult:
        try:
            return self._extract(path, media_type)
        finally:
            self._slots.release()

    def extract_sync(self, path: Path, media_type: MediaType) -> OcrResult:
        if not self._slots.acquire(blocking=False):
            raise OcrBusyError()
        return self._worker(path, media_type)

    def _completed(self, task: asyncio.Task[OcrResult]) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            task.exception()

    async def extract(self, path: Path, media_type: MediaType) -> OcrResult:
        if not self._slots.acquire(blocking=False):
            raise OcrBusyError()
        task = asyncio.create_task(asyncio.to_thread(self._worker, path, media_type))
        self._tasks.add(task)
        task.add_done_callback(self._completed)
        try:
            return await asyncio.wait_for(asyncio.shield(task), self._settings.ocr_timeout_seconds)
        except TimeoutError:
            raise OcrTimeoutError() from None
