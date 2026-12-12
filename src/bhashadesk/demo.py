"""Reproducible synthetic receipts and isolated offline demonstration runs."""

from __future__ import annotations

import asyncio
import mimetypes
import re
import shutil
from time import monotonic, time
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from starlette.datastructures import Headers, UploadFile

from bhashadesk.errors import DomainError
from bhashadesk.models import AuditResult, AuditStatus, OperatorPrincipal, TicketPublic
from bhashadesk.operator_auth import require_operator
from bhashadesk.settings import Environment, ProviderMode, Settings
from bhashadesk.store import Store, _text
from bhashadesk.uploads import operator_actor, receive_document

if TYPE_CHECKING:
    from bhashadesk.app import Services

import hashlib
import json
from importlib.resources import files
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from bhashadesk.gstin import gstin_check_digit
from bhashadesk.models import DomainModel


class FixtureReceipt(DomainModel):
    vendor_name: str = "Synthetic Vendor"
    invoice_date: str = "2026-01-01"
    currency: str = "INR"
    filename: str
    sha256: str
    invoice_number: str
    subtotal: str
    gst: str
    total: str
    gstin: str | None
    issues: tuple[str, ...]


class FixtureManifest(DomainModel):
    provenance: str = "Synthetic test data; generated locally; CC0-1.0; no real vendor or person."
    receipts: tuple[FixtureReceipt, ...]


def _pdf(lines: tuple[str, ...]) -> bytes:
    commands = (
        "BT /F1 16 Tf "
        + " ".join(
            f"1 0 0 1 40 {750 - index * 32} Tm ({line}) Tj" for index, line in enumerate(lines)
        )
        + " ET"
    )
    stream = commands.encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
    ]
    result = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, value in enumerate(objects, start=1):
        offsets.append(len(result))
        result.extend(f"{number} 0 obj\n".encode() + value + b"\nendobj\n")
    position = len(result)
    result.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        result.extend(f"{offset:010d} 00000 n \n".encode())
    result.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{position}\n%%EOF\n".encode()
    )
    return bytes(result)


def generate_receipts(output_dir: Path) -> FixtureManifest:
    output_dir.mkdir(parents=True, exist_ok=True)
    gstin = "99AAAAA0000A1Z" + gstin_check_digit("99AAAAA0000A1Z")
    cases = (
        ("pass.pdf", "1200.00", "216.00", "1416.00", gstin, ()),
        ("gstin-required.png", "2600.00", "468.00", "3068.00", None, ("GSTIN_REQUIRED",)),
        ("arithmetic.jpg", "1200.00", "216.00", "1400.00", gstin, ("ARITHMETIC_MISMATCH",)),
        ("cap.webp", "15000.01", "0.00", "15000.01", gstin, ("BILL_CAP_EXCEEDED",)),
    )
    receipts: list[FixtureReceipt] = []
    for index, (filename, subtotal, gst, total, registration, issues) in enumerate(cases, start=1):
        number = f"SYN-{index:04d}"
        lines = (
            "Vendor: Synthetic Vendor",
            f"Invoice: {number}",
            "Date: 2026-01-01",
            *((f"GSTIN: {registration}",) if registration else ()),
            f"Subtotal: {subtotal}",
            f"GST: {gst}",
            f"Total: {total}",
            "Currency: INR",
        )
        if filename.endswith(".pdf"):
            data = _pdf(lines)
        else:
            with Image.new("RGB", (1200, 800), "white") as image, BytesIO() as buffer:
                draw = ImageDraw.Draw(image)
                font = ImageFont.load_default(size=38)
                for row, line in enumerate(lines):
                    draw.text((50, 45 + row * 75), line, fill="black", font=font)
                if filename.endswith(".png"):
                    image.save(buffer, format="PNG", compress_level=9)
                elif filename.endswith(".jpg"):
                    image.save(buffer, format="JPEG", quality=95, subsampling=0)
                else:
                    image.save(buffer, format="WEBP", lossless=True, method=6)
                data = buffer.getvalue()
        (output_dir / filename).write_bytes(data)
        receipts.append(
            FixtureReceipt(
                filename=filename,
                sha256=hashlib.sha256(data).hexdigest(),
                invoice_number=number,
                subtotal=subtotal,
                gst=gst,
                total=total,
                gstin=registration,
                issues=issues,
            )
        )
    manifest = FixtureManifest(receipts=tuple(receipts))
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest.model_dump(mode="json"), sort_keys=True, indent=2) + "\n"
    )
    return manifest


class DemoRun(DomainModel):
    run_id: UUID
    cards: tuple[AuditResult, ...]
    ticket: TicketPublic
    elapsed_seconds: float


class DemoService:
    def __init__(self, store: Store, settings: Settings) -> None:
        self.store, self.settings = store, settings

    def _row(self, operator: OperatorPrincipal, run_id: UUID) -> str:
        with self.store.connection() as connection:
            require_operator(connection, operator, int(time()))
            row = connection.execute(
                "SELECT directory_name FROM demo_runs WHERE run_id=? AND workspace_id=? "
                "AND operator_id=? AND expires_at>? AND status='COMPLETE'",
                (str(run_id), str(operator.workspace_id), str(operator.operator_id), int(time())),
            ).fetchone()
            if row is None:
                raise DomainError("DEMO_NOT_FOUND", "The demo run is not available.")
            return _text(row, "directory_name")

    def context(self, operator: OperatorPrincipal, run_id: UUID) -> Services:
        from bhashadesk.app import Services

        if not self.settings.demo_enabled or self.settings.env == Environment.PRODUCTION:
            raise DomainError("DEMO_NOT_FOUND", "The demo run is not available.")
        name = self._row(operator, run_id)
        if not re.fullmatch("[0-9a-f]{32}", name):
            raise DomainError("DEMO_NOT_FOUND", "The demo run is not available.")
        directory = self.settings.data_dir.absolute() / "demo" / name
        if any(path.is_symlink() for path in (directory, *directory.parents)):
            raise DomainError("DEMO_NOT_FOUND", "The demo run is not available.")
        settings = self.settings.model_copy(
            update={
                "data_dir": directory,
                "provider_mode": ProviderMode.OFFLINE,
                "cloud_text_consent": False,
                "gemini_api_key": None,
                "groq_api_key": None,
                "demo_enabled": False,
            }
        )
        services = Services.compose(settings)
        with services.store.connection() as connection:
            require_operator(connection, operator, int(time()))
        return services

    def get(self, operator: OperatorPrincipal, run_id: UUID) -> DemoRun:
        services = self.context(operator, run_id)
        return DemoRun.model_validate_json(
            (services.settings.data_dir / "result.json").read_bytes()
        )

    async def _pipeline(self, directory: Path, operator: OperatorPrincipal) -> DemoRun:
        from bhashadesk.app import Services

        settings = self.settings.model_copy(
            update={
                "data_dir": directory,
                "provider_mode": ProviderMode.OFFLINE,
                "cloud_text_consent": False,
                "gemini_api_key": None,
                "groq_api_key": None,
                "demo_enabled": False,
            }
        )
        services = Services.compose(settings)
        try:
            await asyncio.to_thread(services.store.initialize)
            await asyncio.to_thread(services.ocr.warmup)

            def copy_identity() -> None:
                with self.store.connection() as source, services.store.transaction() as target:
                    for table, column, identity in (
                        ("operators", "operator_id", operator.operator_id),
                        ("operator_sessions", "session_id", operator.session_id),
                    ):
                        row = source.execute(
                            f"SELECT * FROM {table} WHERE {column}=?", (str(identity),)
                        ).fetchone()
                        if row is None:
                            raise DomainError("NOT_AUTHORIZED", "Operator session is unavailable.")
                        columns = ",".join(row.keys())
                        placeholders = ",".join("?" for _ in row)
                        target.execute(
                            f"INSERT INTO {table}({columns}) VALUES({placeholders})", tuple(row)
                        )

            await asyncio.to_thread(copy_identity)

            def bundled() -> tuple[FixtureManifest, dict[str, bytes]]:
                source = Path(__file__).resolve().parents[2] / "fixtures/receipts"
                resource = source if source.is_dir() else files("bhashadesk").joinpath("receipts")
                manifest = FixtureManifest.model_validate_json(
                    resource.joinpath("manifest.json").read_bytes()
                )
                payloads = {
                    item.filename: resource.joinpath(item.filename).read_bytes()
                    for item in manifest.receipts
                }
                if any(
                    hashlib.sha256(payloads[item.filename]).hexdigest() != item.sha256
                    for item in manifest.receipts
                ):
                    raise DomainError("DEMO_FAILED", "Bundled fixture hashes do not match.")
                return manifest, payloads

            manifest, payloads = await asyncio.to_thread(bundled)
            started = monotonic()
            cards: list[AuditResult] = []
            ticket: TicketPublic | None = None
            for receipt in manifest.receipts:
                data = payloads[receipt.filename]
                media = (await asyncio.to_thread(mimetypes.guess_type, receipt.filename))[0]
                part = UploadFile(
                    BytesIO(data),
                    filename=receipt.filename,
                    headers=Headers({"content-type": media or "application/octet-stream"}),
                )
                try:
                    document = await receive_document(part, operator, services)
                finally:
                    await part.close()
                audit = await services.workflow.audit_document(
                    operator_actor(operator), document.document_id
                )
                cards.append(audit)
                if audit.status == AuditStatus.PASS:
                    ticket = await services.approvals.create_ticket(
                        operator_actor(operator), audit.audit_id, "demo-pass-submission"
                    )
            if ticket is None:
                raise DomainError("DEMO_FAILED", "Demo fixtures did not produce a passing receipt.")
            return DemoRun(
                run_id=UUID(directory.name),
                cards=tuple(cards),
                ticket=ticket,
                elapsed_seconds=monotonic() - started,
            )
        finally:
            await services.aclose()

    def start(self, operator: OperatorPrincipal) -> DemoRun:
        if not self.settings.demo_enabled or self.settings.env == Environment.PRODUCTION:
            raise DomainError("NOT_AUTHORIZED", "Enable isolated demos in a local environment.")
        directory = self.settings.data_dir.absolute() / "demo" / uuid4().hex
        if any(path.is_symlink() for path in (directory.parent, *directory.parent.parents)):
            raise DomainError("CONFIGURATION_INVALID", "Demo storage must not contain symlinks.")
        with self.store.transaction() as connection:
            now = int(time())
            require_operator(connection, operator, now)
            count = connection.execute(
                "SELECT count(*) FROM demo_runs WHERE operator_id=? "
                "AND expires_at>? AND status IN ('RUNNING','COMPLETE')",
                (str(operator.operator_id), now),
            ).fetchone()
            if count is None or count[0] >= 2:
                raise DomainError(
                    "RATE_LIMITED", "At most two active demo runs are permitted.", True
                )
            connection.execute(
                "INSERT INTO demo_runs VALUES(?,?,?,?,?,?,?)",
                (
                    str(UUID(directory.name)),
                    str(operator.workspace_id),
                    str(operator.operator_id),
                    directory.name,
                    "RUNNING",
                    now,
                    now + 1800,
                ),
            )
        try:
            directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with self.store.transaction() as connection:
                expired = connection.execute(
                    "SELECT run_id,directory_name FROM demo_runs WHERE expires_at<=? "
                    "AND status!='EXPIRED' LIMIT 10",
                    (int(time()),),
                ).fetchall()
                for row in expired:
                    name = _text(row, "directory_name")
                    if not re.fullmatch("[0-9a-f]{32}", name):
                        raise DomainError("STORAGE_UNHEALTHY", "Invalid demo directory metadata.")
                    old = directory.parent / name
                    if old.exists() and not old.is_symlink():
                        shutil.rmtree(old)
                    connection.execute(
                        "UPDATE demo_runs SET status='EXPIRED' WHERE run_id=?",
                        (_text(row, "run_id"),),
                    )
            directory.mkdir(mode=0o700)
            result = asyncio.run(self._pipeline(directory, operator))
            (directory / "result.json").write_text(result.model_dump_json())
            with self.store.transaction() as connection:
                connection.execute(
                    "UPDATE demo_runs SET status='COMPLETE' WHERE run_id=?", (str(result.run_id),)
                )
        except BaseException:
            with self.store.transaction() as connection:
                connection.execute(
                    "UPDATE demo_runs SET status='FAILED' WHERE run_id=?",
                    (str(UUID(directory.name)),),
                )
            if directory.is_dir() and not directory.is_symlink():
                shutil.rmtree(directory)
            raise
        return result
