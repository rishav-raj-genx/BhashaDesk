from __future__ import annotations

import asyncio
import importlib.util
import shutil
import struct
import threading
import warnings
import zlib
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from bhashadesk.errors import DependencyError
from bhashadesk.models import ExtractionMethod, OcrResult, OcrReviewCode
from bhashadesk.ocr import (
    ASSETS,
    MediaType,
    OcrBusyError,
    OcrEngine,
    OcrInvalidDocumentError,
    OcrTimeoutError,
)
from bhashadesk.settings import Settings

# SWIG lazily creates swigvarlink; -Werror can crash native module cleanup.
# https://github.com/pymupdf/PyMuPDF/issues/4392
pytestmark = pytest.mark.filterwarnings(
    "ignore:builtin type swigvarlink has no __module__ attribute:DeprecationWarning"
)

with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        r"builtin type (SwigPyPacked|SwigPyObject|swigvarlink) has no __module__ attribute",
        DeprecationWarning,
    )
    import pymupdf

TEXT = ("Invoice: SYN-2042", "Subtotal: 1200.00", "GST: 216.00", "Total: 1416.00")


def add_text(page: pymupdf.Page) -> None:
    for index, line in enumerate(TEXT):
        page.insert_text((40, 60 + index * 55), line, fontsize=24)


def receipt_image() -> Image.Image:
    with pymupdf.open() as document:
        page = document.new_page(width=600, height=350)
        add_text(page)
        pixmap = page.get_pixmap(dpi=150, alpha=False)
        return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def pdf(path: Path, kinds: tuple[str, ...]) -> Path:
    with pymupdf.open() as document:
        for kind in kinds:
            page = document.new_page(width=600, height=350)
            if kind == "digital":
                add_text(page)
            elif kind == "scan":
                with receipt_image() as image, BytesIO() as buffer:
                    image.save(buffer, format="PNG")
                    page.insert_image(page.rect, stream=buffer.getvalue())
            elif kind == "short":
                page.insert_text((40, 60), "Hi", fontsize=24)
        document.save(path)
    return path


@pytest.fixture(scope="module")
def engine() -> OcrEngine:
    return OcrEngine(Settings())


def assert_invoice(result: OcrResult) -> None:
    for value in ("SYN-2042", "1200.00", "216.00", "1416.00"):
        assert value in result.text
    assert all(line.bounding_box is not None for line in result.lines)


def test_real_ocr_with_network_disabled(engine: OcrEngine, tmp_path: Path) -> None:
    # pytest-socket disables internet for model initialization and actual inference.
    engine.warmup()
    result = engine.extract_sync(pdf(tmp_path / "scan.pdf", ("scan",)), "application/pdf")
    assert_invoice(result)
    assert result.extraction_method == ExtractionMethod.OCR
    assert all(
        line.confidence is not None and line.method == ExtractionMethod.OCR for line in result.lines
    )
    assert OcrReviewCode.SCRIPT_SUPPORT_LIMITED in {r.code for r in result.review_reasons}


def test_digital_text_does_not_need_models(tmp_path: Path) -> None:
    engine = OcrEngine(Settings(ocr_model_dir=tmp_path / "absent"))
    result = engine.extract_sync(pdf(tmp_path / "digital.pdf", ("digital",)), "application/pdf")
    assert result.text.splitlines() == list(TEXT)
    assert result.extraction_method == ExtractionMethod.PDF_TEXT
    assert result.review_reasons == ()
    assert result.page_count == 1


def test_exact_digital_text_threshold(tmp_path: Path) -> None:
    engine = OcrEngine(Settings(ocr_model_dir=tmp_path / "absent"))
    for count in (29, 30):
        path = tmp_path / f"threshold-{count}.pdf"
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((40, 60), "X" * count, fontsize=12)
            document.save(path)
        if count == 29:
            with pytest.raises(DependencyError):
                engine.extract_sync(path, "application/pdf")
        else:
            result = engine.extract_sync(path, "application/pdf")
            assert result.text == "X" * 30 and result.review_reasons == ()


def test_mixed_pdf_preserves_page_order(engine: OcrEngine, tmp_path: Path) -> None:
    result = engine.extract_sync(
        pdf(tmp_path / "mixed.pdf", ("digital", "scan", "digital")), "application/pdf"
    )
    assert result.page_count == 3 and result.extraction_method == ExtractionMethod.MIXED
    assert [line.page for line in result.lines] == sorted(line.page for line in result.lines)
    for page in (1, 2, 3):
        lines = [line for line in result.lines if line.page == page]
        assert "SYN-2042" in "\n".join(line.text for line in lines)
        assert [line.line for line in lines] == list(range(1, len(lines) + 1))
        assert all(
            line.method == (ExtractionMethod.OCR if page == 2 else ExtractionMethod.PDF_TEXT)
            for line in lines
        )


@pytest.mark.parametrize(
    ("suffix", "format_name", "media_type"),
    [
        ("png", "PNG", "image/png"),
        ("jpg", "JPEG", "image/jpeg"),
        ("webp", "WEBP", "image/webp"),
    ],
)
def test_real_image_formats(
    engine: OcrEngine,
    tmp_path: Path,
    suffix: str,
    format_name: str,
    media_type: MediaType,
) -> None:
    path = tmp_path / f"receipt.{suffix}"
    with receipt_image() as image:
        image.save(path, format=format_name)
    result = engine.extract_sync(path, media_type)
    assert_invoice(result)
    assert all(line.coordinate_space == "image_pixels" for line in result.lines)


def test_exif_rotation(engine: OcrEngine, tmp_path: Path) -> None:
    path = tmp_path / "rotated.jpg"
    with receipt_image() as image, image.transpose(Image.Transpose.ROTATE_90) as rotated:
        exif = Image.Exif()
        exif[274] = 6
        rotated.save(path, format="JPEG", exif=exif)
    assert_invoice(engine.extract_sync(path, "image/jpeg"))


def test_empty_pages_and_short_digital_text(engine: OcrEngine, tmp_path: Path) -> None:
    result = engine.extract_sync(pdf(tmp_path / "empty.pdf", ("blank", "blank")), "application/pdf")
    assert result.lines == () and result.page_count == 2
    assert {r.page for r in result.review_reasons if r.code == OcrReviewCode.NO_TEXT} == {1, 2}
    short = engine.extract_sync(pdf(tmp_path / "short.pdf", ("short",)), "application/pdf")
    assert any(
        line.text == "Hi" and line.method == ExtractionMethod.PDF_TEXT for line in short.lines
    )


@pytest.mark.parametrize("media_type", ["application/pdf", "image/png", "image/jpeg", "image/webp"])
def test_corrupt_documents_rejected(
    engine: OcrEngine, tmp_path: Path, media_type: MediaType
) -> None:
    path = tmp_path / "bad"
    path.write_bytes(
        b"%PDF-invalid" if media_type == "application/pdf" else b"\x89PNG\r\n\x1a\ninvalid"
    )
    with pytest.raises(OcrInvalidDocumentError):
        engine.extract_sync(path, media_type)


def test_signature_decoder_and_mime_must_agree(engine: OcrEngine, tmp_path: Path) -> None:
    path = tmp_path / "fake.pdf"
    with receipt_image() as image:
        image.save(path, format="PNG")
    for media_type in ("application/pdf", "image/jpeg", "image/webp"):
        with pytest.raises(OcrInvalidDocumentError):
            engine.extract_sync(path, media_type)


def test_png_with_corrupt_pixel_chunk_rejected(engine: OcrEngine, tmp_path: Path) -> None:
    path = tmp_path / "corrupt-pixels.png"
    with receipt_image() as image:
        image.save(path)
    data = bytearray(path.read_bytes())
    data[data.index(b"IDAT") + 4] ^= 1
    path.write_bytes(data)
    with pytest.raises(OcrInvalidDocumentError):
        engine.extract_sync(path, "image/png")


def test_encrypted_pdf_rejected(engine: OcrEngine, tmp_path: Path) -> None:
    path = tmp_path / "encrypted.pdf"
    with pymupdf.open() as document:
        add_text(document.new_page())
        document.save(
            path,
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw="synthetic-owner",
            user_pw="synthetic-reader",
        )
    with pytest.raises(OcrInvalidDocumentError):
        engine.extract_sync(path, "application/pdf")


@pytest.mark.parametrize(
    ("pages", "width", "height"), [(21, 100, 100), (1, 3000, 3000), (6, 2000, 2000)]
)
def test_parser_resource_limits(
    engine: OcrEngine,
    tmp_path: Path,
    pages: int,
    width: int,
    height: int,
) -> None:
    path = tmp_path / "oversized.pdf"
    with pymupdf.open() as document:
        for _ in range(pages):
            document.new_page(width=width, height=height)
        document.save(path)
    with pytest.raises(OcrInvalidDocumentError):
        engine.extract_sync(path, "application/pdf")


def test_image_dimensions_and_decompression_bomb(engine: OcrEngine, tmp_path: Path) -> None:
    path = tmp_path / "large.png"
    with Image.new("L", (5000, 4001)) as image:
        image.save(path)
    with pytest.raises(OcrInvalidDocumentError):
        engine.extract_sync(path, "image/png")
    with Image.new("L", (1, 1)) as image:
        image.save(path)
    data = bytearray(path.read_bytes())
    data[16:24] = struct.pack(">II", 10000, 10000)
    data[29:33] = struct.pack(">I", zlib.crc32(data[12:29]))
    path.write_bytes(data)
    with pytest.raises(OcrInvalidDocumentError):
        engine.extract_sync(path, "image/png")


def test_counted_byte_limit_missing_empty_and_invalid_type(
    engine: OcrEngine, tmp_path: Path
) -> None:
    path = tmp_path / "large"
    with path.open("wb") as stream:
        stream.truncate(10_000_001)
    with pytest.raises(OcrInvalidDocumentError):
        engine.extract_sync(path, "application/pdf")
    path.write_bytes(b"")
    with pytest.raises(OcrInvalidDocumentError):
        engine.extract_sync(path, "image/png")
    with pytest.raises(OcrInvalidDocumentError):
        engine.extract_sync(tmp_path / "missing", "image/png")


def test_missing_and_tampered_model_failure(tmp_path: Path) -> None:
    engine = OcrEngine(Settings(ocr_model_dir=tmp_path))
    with pytest.raises(DependencyError):
        engine.warmup()
    for filename, _ in ASSETS.values():
        (tmp_path / filename).write_bytes(b"not an installed model")
    with pytest.raises(DependencyError):
        engine.warmup()
    with pytest.raises(DependencyError):
        engine.extract_sync(pdf(tmp_path / "scan.pdf", ("scan",)), "application/pdf")


def test_warmup_rechecks_local_asset_provisioning(tmp_path: Path) -> None:
    spec = importlib.util.find_spec("rapidocr_onnxruntime")
    assert spec is not None and spec.origin is not None
    source = Path(spec.origin).parent / "models"
    for filename, _ in ASSETS.values():
        shutil.copyfile(source / filename, tmp_path / filename)
    engine = OcrEngine(Settings(ocr_model_dir=tmp_path))
    engine.warmup()
    (tmp_path / ASSETS["rec"][0]).unlink()
    with pytest.raises(DependencyError):
        engine.warmup()


def test_hindi_scan_explicitly_requires_review(engine: OcrEngine, tmp_path: Path) -> None:
    path = tmp_path / "hindi.png"
    with pymupdf.open() as document:
        page = document.new_page(width=600, height=350)
        add_text(page)
        page.insert_htmlbox(
            pymupdf.Rect(40, 0, 560, 40),
            "<p>नमस्ते हिन्दी चालान</p>",
            css="p {font-size:20px;}",
        )
        path.write_bytes(page.get_pixmap(dpi=150, alpha=False).tobytes("png"))
    result = engine.extract_sync(path, "image/png")
    assert_invoice(result)
    assert any(
        reason.code == OcrReviewCode.SCRIPT_SUPPORT_LIMITED and reason.page == 1
        for reason in result.review_reasons
    )


@pytest.mark.parametrize("pages", [5, 20])
def test_pdf_limits_are_inclusive(tmp_path: Path, pages: int) -> None:
    path = tmp_path / "boundary.pdf"
    with pymupdf.open() as document:
        for _ in range(pages):
            page = document.new_page(
                width=2400 if pages == 5 else 600, height=1920 if pages == 5 else 350
            )
            add_text(page)
        document.save(path)
    # Five 20 MP pages meet both pixel limits exactly, without raster allocation.
    result = OcrEngine(Settings()).extract_sync(path, "application/pdf")
    assert result.page_count == pages and result.review_reasons == ()


def test_invalid_pdf_never_logs_parser_content(
    engine: OcrEngine,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "invalid.pdf"
    path.write_bytes(b"%PDF-1.7\nSYNTHETIC_PRIVATE_TEXT\n%%EOF")
    with pytest.raises(OcrInvalidDocumentError):
        engine.extract_sync(path, "application/pdf")
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


@pytest.mark.asyncio
async def test_actual_async_ocr_two_documents(tmp_path: Path) -> None:
    path = tmp_path / "image.png"
    with receipt_image() as image:
        image.save(path)
    engine = OcrEngine(Settings())
    with pytest.raises(OcrInvalidDocumentError):
        await engine.extract(tmp_path / "missing", "image/png")
    results = await asyncio.gather(
        engine.extract(path, "image/png"), engine.extract(path, "image/png")
    )
    for result in results:
        assert_invoice(result)


def test_untrusted_pdf_links_are_not_followed(engine: OcrEngine, tmp_path: Path) -> None:
    path = tmp_path / "linked.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=600, height=350)
        add_text(page)
        page.insert_link(
            {
                "kind": pymupdf.LINK_URI,
                "from": pymupdf.Rect(0, 0, 100, 100),
                "uri": "https://external.invalid/receipt",
            }
        )
        document.save(path)
    assert_invoice(engine.extract_sync(path, "application/pdf"))


@pytest.fixture
def blocked_engine(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Iterator[tuple[OcrEngine, Path, threading.Event, threading.Event]]:
    engine = OcrEngine(Settings(ocr_timeout_seconds=0.1))
    path = pdf(tmp_path / "digital.pdf", ("digital",))
    original = engine._extract
    release, both_started = threading.Event(), threading.Event()
    lock = threading.Lock()
    count = 0

    def delayed(path: Path, media_type: MediaType) -> OcrResult:
        nonlocal count
        with lock:
            count += 1
            if count == 2:
                both_started.set()
        if not release.wait(5):
            raise RuntimeError("Test worker release deadline exceeded")
        return original(path, media_type)

    monkeypatch.setattr(engine, "_extract", delayed)
    yield engine, path, release, both_started
    release.set()


@pytest.mark.asyncio
async def test_timeout_keeps_worker_slot_until_completion(
    blocked_engine: tuple[OcrEngine, Path, threading.Event, threading.Event],
) -> None:
    engine, path, release, started = blocked_engine
    first = asyncio.create_task(engine.extract(path, "application/pdf"))
    second = asyncio.create_task(engine.extract(path, "application/pdf"))
    assert await asyncio.to_thread(started.wait, 2)
    with pytest.raises(OcrBusyError):
        await engine.extract(path, "application/pdf")
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert all(isinstance(result, OcrTimeoutError) for result in results)
    with pytest.raises(OcrBusyError):
        await engine.extract(path, "application/pdf")
    with pytest.raises(OcrBusyError):
        engine.extract_sync(path, "application/pdf")
    workers = tuple(engine._tasks)
    release.set()
    await asyncio.gather(*workers)
    assert_invoice(await engine.extract(path, "application/pdf"))


@pytest.mark.asyncio
async def test_event_loop_responsive_and_cancellation_keeps_slots(
    blocked_engine: tuple[OcrEngine, Path, threading.Event, threading.Event],
) -> None:
    engine, path, release, started = blocked_engine
    first = asyncio.create_task(engine.extract(path, "application/pdf"))
    second = asyncio.create_task(engine.extract(path, "application/pdf"))
    assert await asyncio.to_thread(started.wait, 2)
    heartbeat = asyncio.Event()
    asyncio.get_running_loop().call_soon(heartbeat.set)
    await asyncio.wait_for(heartbeat.wait(), 0.05)
    first.cancel()
    second.cancel()
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert all(isinstance(result, asyncio.CancelledError) for result in results)
    with pytest.raises(OcrBusyError):
        await engine.extract(path, "application/pdf")
    workers = tuple(engine._tasks)
    release.set()
    await asyncio.gather(*workers)


def test_timeout_configuration_is_bounded() -> None:
    for value in (0, -1, 30.01, float("inf"), float("nan")):
        with pytest.raises(ValidationError):
            Settings(ocr_timeout_seconds=value)


def test_unrelated_deprecation_warnings_remain_errors() -> None:
    with pytest.raises(DeprecationWarning, match="Unrelated warning"):
        warnings.warn("Unrelated warning", DeprecationWarning, stacklevel=2)
