from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from time import time
from uuid import UUID, uuid4

import httpx2
import pytest
import pytest_asyncio
from fastapi import FastAPI
from PIL import Image
from pydantic import SecretStr
from test_mcp import running
from test_ocr import pymupdf

from bhashadesk.api import (
    DocumentResponse,
    ErrorResponse,
    LedgerPage,
    LoginResponse,
    PendingResponse,
)
from bhashadesk.app import Services, create_app
from bhashadesk.models import AuditResult, OperatorPrincipal, TicketPublic
from bhashadesk.settings import Settings
from bhashadesk.store import Store
from bhashadesk.uploads import MAX_MULTIPART, operator_actor

PASSWORD = "synthetic operator passphrase"
KEY = "synthetic-submit-key-0001"
PREFIX = "/api/v1"
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.filterwarnings(
        "ignore:builtin type swigvarlink has no __module__ attribute:DeprecationWarning"
    ),
]


@dataclass
class ApiRig:
    app: FastAPI
    services: Services
    http: httpx2.AsyncClient
    operator: OperatorPrincipal
    token: str

    async def upload(
        self, data: bytes, media: str = "application/pdf", name: str = "receipt.pdf"
    ) -> httpx2.Response:
        return await self.http.post(PREFIX + "/documents", files={"file": (name, data, media)})


@pytest_asyncio.fixture
async def api(server_settings: Settings, tmp_path: Path) -> AsyncIterator[ApiRig]:
    settings = server_settings.model_copy(
        update={
            "data_dir": tmp_path / "data",
            "oauth_workspace_ids": (*server_settings.oauth_workspace_ids, uuid4()),
        }
    )
    app = create_app(settings)
    services: object = app.state.services
    assert isinstance(services, Services)
    async with running(app):
        await asyncio.to_thread(
            services.operators.create_operator,
            "operator-one",
            SecretStr(PASSWORD),
            settings.oauth_workspace_ids[0],
        )
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app),
            base_url="https://backend.example.test",
        ) as http:
            response = await http.post(
                PREFIX + "/operator/login", json={"username": "operator-one", "password": PASSWORD}
            )
            assert response.status_code == 200, response.text
            session = LoginResponse.model_validate(response.json())
            http.headers["Authorization"] = "Bearer " + session.token
            yield ApiRig(app, services, http, session.operator, session.token)


def receipt(number: str = "SYN-2042", *, pages: int = 1) -> bytes:
    with pymupdf.open() as document:
        for _ in range(pages):
            page = document.new_page()
            lines = (
                "Vendor: Synthetic Vendor",
                f"Invoice: {number}",
                "Date: 2026-01-01",
                "GSTIN: 99AAAAA0000A1ZR",
                "Subtotal: 1200.00",
                "GST: 216.00",
                "Total: 1416.00",
                "Currency: INR",
            )
            for index, line in enumerate(lines):
                page.insert_text((40, 40 + index * 30), line, fontsize=14)
        return document.tobytes()


def image_bytes(kind: str) -> bytes:
    with Image.new("RGB", (80, 60), "white") as image, BytesIO() as buffer:
        image.save(buffer, format=kind)
        return buffer.getvalue()


async def ticket(
    api: ApiRig, number: str = "SYN-2042", key: str = KEY
) -> tuple[DocumentResponse, TicketPublic, str]:
    uploaded = await api.upload(receipt(number))
    assert uploaded.status_code == 201, uploaded.text
    document = DocumentResponse.model_validate(uploaded.json())
    audit = await api.http.post(f"{PREFIX}/documents/{document.document_id}/audit")
    assert audit.status_code == 200, audit.text
    parsed = AuditResult.model_validate(audit.json())
    assert parsed.status.value == "PASS"
    response = await api.http.post(
        f"{PREFIX}/documents/{document.document_id}/submit", headers={"Idempotency-Key": key}
    )
    assert response.status_code == 200, response.text
    public = TicketPublic.model_validate(response.json())
    pending = await api.http.get(PREFIX + "/elicitations/pending")
    queue = PendingResponse.model_validate(pending.json())
    code = next(item.code for item in queue.tickets if item.ticket_id == public.ticket_id)
    assert pending.headers["cache-control"] == "no-store"
    return document, public, code


def assert_error(response: httpx2.Response, status: int, code: str | None = None) -> None:
    assert response.status_code == status, response.text
    parsed = ErrorResponse.model_validate(response.json())
    assert parsed.error.trace_id == response.headers["x-trace-id"]
    if code is not None:
        assert parsed.error.code == code
    assert response.headers["cache-control"] == "no-store"


def no_secrets(value: object, secrets: tuple[str, ...]) -> None:
    if isinstance(value, dict):
        assert (
            not {"code", "debugPreviewCode", "stored_path", "encrypted_code", "otp_hash"}
            & value.keys()
        )
        for item in value.values():
            no_secrets(item, secrets)
    elif isinstance(value, list):
        for item in value:
            no_secrets(item, secrets)
    elif isinstance(value, str):
        assert value not in secrets
        if value.startswith(("{", "[")):
            no_secrets(json.loads(value), secrets)


async def test_login_logout_me_and_json_only(api: ApiRig) -> None:
    me = await api.http.get(PREFIX + "/operator/me")
    assert me.status_code == 200 and me.json()["operator_id"] == str(api.operator.operator_id)
    bad = await api.http.post(
        PREFIX + "/operator/login", data={"username": "operator-one", "password": PASSWORD}
    )
    assert_error(bad, 415)
    query = await api.http.post(
        PREFIX + "/operator/login?password=never-echo",
        json={"username": "operator-one", "password": PASSWORD},
    )
    assert_error(query, 422)
    assert "never-echo" not in query.text
    logged_out = await api.http.post(PREFIX + "/operator/logout")
    assert logged_out.status_code == 200
    assert_error(await api.http.get(PREFIX + "/operator/me"), 401)


@pytest.mark.parametrize(
    "token", ["", "eyJhbGciOiJSUzI1NiJ9.eyJvcGVyYXRvciI6dHJ1ZX0.signature", "f" * 64]
)
async def test_mcp_token_cannot_read_or_approve_operator_tickets(api: ApiRig, token: str) -> None:
    document, public, code = await ticket(api)
    api.http.headers["Authorization"] = "Bearer " + token
    for path in (
        "/operator/me",
        "/elicitations/pending",
        f"/documents/{document.document_id}",
        "/ledger",
    ):
        assert_error(await api.http.get(PREFIX + path), 401)
    assert_error(
        await api.http.post(
            f"{PREFIX}/elicitations/{public.ticket_id}/approve",
            json={"code": code, "confirmed": True},
            headers={"Idempotency-Key": KEY},
        ),
        401,
    )
    with api.services.store.connection() as connection:
        assert connection.execute("SELECT attempts FROM approval_tickets").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM ledger_entries").fetchone()[0] == 0


@pytest.mark.parametrize(
    ("media", "kind"),
    [
        ("application/pdf", "PDF"),
        ("image/png", "PNG"),
        ("image/jpeg", "JPEG"),
        ("image/webp", "WEBP"),
    ],
)
async def test_four_valid_formats_safe_names_and_download(
    api: ApiRig, media: str, kind: str
) -> None:
    data = receipt() if kind == "PDF" else image_bytes(kind)
    response = await api.upload(data, media, "../../unsafe\\receipt\u202e\x01." + kind.lower())
    assert response.status_code == 201, response.text
    document = DocumentResponse.model_validate(response.json())
    assert document.file_hash == hashlib.sha256(data).hexdigest()
    assert document.filename == "receipt." + kind.lower()
    assert "stored_path" not in response.text
    get = await api.http.get(f"{PREFIX}/documents/{document.document_id}")
    assert get.json() == response.json()
    content = await api.http.get(f"{PREFIX}/documents/{document.document_id}/content")
    assert content.status_code == 200 and content.content == data
    assert content.headers["content-disposition"].startswith("attachment;")
    assert content.headers["x-content-type-options"] == "nosniff"
    with api.services.store.connection() as connection:
        row = connection.execute("SELECT stored_path FROM documents").fetchone()
        path = Path(row[0])
        assert path.parent == api.services.settings.data_dir / "uploads"
        assert (
            path.name != document.filename
            and (await asyncio.to_thread(path.stat)).st_mode & 0o777 == 0o600
        )


@pytest.mark.parametrize(
    ("kind", "media", "status"),
    [
        ("mismatch", "image/jpeg", 415),
        ("html", "application/pdf", 415),
        ("corrupt_pdf", "application/pdf", 422),
        ("corrupt_png", "image/png", 422),
        ("empty", "image/png", 422),
        ("trailing_pdf", "application/pdf", 422),
        ("trailing_png", "image/png", 422),
        ("trailing_jpeg", "image/jpeg", 422),
        ("trailing_webp", "image/webp", 422),
        ("pages", "application/pdf", 422),
        ("encrypted", "application/pdf", 422),
        ("active_pdf", "application/pdf", 422),
    ],
)
async def test_magic_parser_and_filename_matrix(
    api: ApiRig, kind: str, media: str, status: int
) -> None:
    if kind == "mismatch":
        data = image_bytes("PNG")
    elif kind == "html":
        data = b"<html>never-echo-receipt</html>"
    elif kind == "corrupt_pdf":
        data = b"%PDF-1.7\nnever-echo-receipt\n%%EOF"
    elif kind == "corrupt_png":
        data = b"\x89PNG\r\n\x1a\n"
    elif kind == "empty":
        data = b""
    elif kind == "pages":
        data = receipt(pages=21)
    elif kind == "encrypted":
        with pymupdf.open(stream=receipt(), filetype="pdf") as pdf:
            data = pdf.tobytes(
                encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="reader"
            )
    elif kind == "active_pdf":
        with pymupdf.open(stream=receipt(), filetype="pdf") as pdf:
            pdf.xref_set_key(pdf.pdf_catalog(), "OpenAction", "<</S /JavaScript /JS (alert(1))>>")
            data = pdf.tobytes()
    else:
        data = (
            receipt()
            if kind == "trailing_pdf"
            else image_bytes(kind.removeprefix("trailing_").upper())
        )
        data += b"<script>never-echo-receipt</script>"
    response = await api.upload(data, media)
    assert_error(response, status)
    assert "never-echo-receipt" not in response.text
    folder = api.services.settings.data_dir / "uploads"
    assert not folder.exists() or list(folder.iterdir()) == []
    with api.services.store.connection() as connection:
        assert connection.execute("SELECT count(*) FROM documents").fetchone()[0] == 0


async def streamed(parts: list[bytes]) -> AsyncIterator[bytes]:
    for part in parts:
        for offset in range(0, len(part), 65_536):
            yield part[offset : offset + 65_536]


def multipart(data: bytes, *, name: str = "file", end: bool = True) -> list[bytes]:
    return [
        (
            f'--boundary\r\nContent-Disposition: form-data; name="{name}"; '
            'filename="test.pdf"\r\nContent-Type: application/pdf\r\n\r\n'
        ).encode(),
        data,
        b"\r\n--boundary--\r\n" if end else b"",
    ]


@pytest.mark.parametrize("claimed", [None, "1"])
async def test_streamed_limit_without_content_length(api: ApiRig, claimed: str | None) -> None:
    headers = {"Content-Type": "multipart/form-data; boundary=boundary"}
    if claimed:
        headers["Content-Length"] = claimed
    result = await api.http.post(
        PREFIX + "/documents", content=streamed(multipart(b"x" * 10_000_001)), headers=headers
    )
    assert_error(result, 413, "UPLOAD_TOO_LARGE")
    folder = api.services.settings.data_dir / "uploads"
    assert not folder.exists() or not list(folder.iterdir())


async def test_multipart_request_cap_and_shape(api: ApiRig) -> None:
    for body, expected in [
        ([*multipart(receipt()), b" " * (MAX_MULTIPART + 1)], 413),
        (multipart(receipt(), name="wrong"), 422),
        (multipart(receipt(), end=False), 422),
    ]:
        response = await api.http.post(
            PREFIX + "/documents",
            content=streamed(body),
            headers={"Content-Type": "multipart/form-data; boundary=boundary"},
        )
        assert_error(response, expected)
    multiple = await api.http.post(
        PREFIX + "/documents",
        files=[
            ("file", ("a.pdf", receipt(), "application/pdf")),
            ("file", ("b.pdf", receipt(), "application/pdf")),
        ],
    )
    assert_error(multiple, 422)
    fields = await api.http.post(
        PREFIX + "/documents",
        data={"extra": "x"},
        files={"file": ("a.pdf", receipt(), "application/pdf")},
    )
    assert_error(fields, 422)


async def test_only_operator_pending_exposes_code(
    api: ApiRig, caplog: pytest.LogCaptureFixture
) -> None:
    document, public, code = await ticket(api)
    wrong = "1000" if code != "1000" else "1001"
    approve_url = f"{PREFIX}/elicitations/{public.ticket_id}/approve"
    wrong_response = await api.http.post(
        approve_url, json={"code": wrong, "confirmed": True}, headers={"Idempotency-Key": KEY}
    )
    assert_error(wrong_response, 422, "WRONG_CODE")
    assert wrong_response.json()["error"]["remaining_attempts"] == 2
    restarted = Store(api.services.store.path)
    restarted.initialize()
    with restarted.connection() as connection:
        assert connection.execute("SELECT attempts FROM approval_tickets").fetchone()[0] == 1
    responses = [wrong_response, await api.http.get(f"{PREFIX}/documents/{document.document_id}")]
    for _ in range(2):
        result = await api.http.post(
            approve_url, json={"code": code, "confirmed": True}, headers={"Idempotency-Key": KEY}
        )
        assert result.status_code == 200, result.text
        responses.append(result)
    assert (
        responses[-1].json()["ledger_entry"]["ledger_id"]
        == responses[-2].json()["ledger_entry"]["ledger_id"]
    )
    ledger = await api.http.get(PREFIX + "/ledger")
    page = LedgerPage.model_validate(ledger.json())
    assert len(page.entries) == 1 and page.next_cursor is None
    with restarted.connection() as connection:
        assert connection.execute("SELECT count(*) FROM ledger_entries").fetchone()[0] == 1
        assert connection.execute(
            "SELECT attempts, encrypted_code FROM approval_tickets"
        ).fetchone()[:] == (2, None)
    for response in [*responses, ledger]:
        # Error code is a public error identifier, not the OTP field.
        value = response.json()
        if "error" in value:
            value["error"].pop("code")
        no_secrets(value, (code, api.token, PASSWORD))
    assert code not in caplog.text and api.token not in caplog.text and PASSWORD not in caplog.text


async def test_stale_correction_invalidates_pending_and_reaudit(api: ApiRig) -> None:
    document, public, code = await ticket(api)
    url = f"{PREFIX}/documents/{document.document_id}/fields"
    patch = {"expected_revision": 1, "fields": {"total": "1400.00"}}
    changed = await api.http.patch(url, json=patch)
    assert changed.status_code == 200 and changed.json()["status"] == "BLOCKED"
    assert_error(await api.http.patch(url, json=patch), 409)
    approval = await api.http.post(
        f"{PREFIX}/elicitations/{public.ticket_id}/approve",
        json={"code": code, "confirmed": True},
        headers={"Idempotency-Key": KEY},
    )
    assert_error(approval, 409)
    assert_error(
        await api.http.post(
            f"{PREFIX}/documents/{document.document_id}/submit",
            headers={"Idempotency-Key": "synthetic-submit-key-0002"},
        ),
        422,
    )


@pytest.mark.parametrize("terminal", ["locked", "expired", "rejected"])
async def test_expired_locked_and_rejected_approvals(api: ApiRig, terminal: str) -> None:
    _document, public, code = await ticket(api)
    url = f"{PREFIX}/elicitations/{public.ticket_id}/approve"
    if terminal == "locked":
        for attempt in range(3):
            result = await api.http.post(
                url,
                json={"code": "1000" if code != "1000" else "1001", "confirmed": True},
                headers={"Idempotency-Key": KEY},
            )
            assert_error(result, 423 if attempt == 2 else 422)
        expected = 423
    elif terminal == "expired":
        api.services.approvals._clock = lambda: time() + 301
        expected = 410
    else:
        result = await api.http.post(f"{PREFIX}/elicitations/{public.ticket_id}/reject")
        assert result.status_code == 200 and result.json()["status"] == "REJECTED"
        expected = 409
    assert_error(
        await api.http.post(
            url, json={"code": code, "confirmed": True}, headers={"Idempotency-Key": KEY}
        ),
        expected,
    )
    with api.services.store.connection() as connection:
        assert (
            connection.execute("SELECT encrypted_code FROM approval_tickets").fetchone()[0] is None
        )
        assert connection.execute("SELECT count(*) FROM ledger_entries").fetchone()[0] == 0


async def foreign_login(api: ApiRig, workspace: UUID, username: str) -> str:
    await asyncio.to_thread(
        api.services.operators.create_operator, username, SecretStr(PASSWORD), workspace
    )
    response = await api.http.post(
        PREFIX + "/operator/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200
    return LoginResponse.model_validate(response.json()).token


async def test_origin_host_and_workspace_isolation(api: ApiRig) -> None:
    document, public, code = await ticket(api)
    for headers in ({"Origin": "https://evil.example.test"}, {"Host": "evil.example.test"}):
        assert_error(await api.http.get(PREFIX + "/ledger", headers=headers), 403)
    foreign = await foreign_login(
        api, api.services.settings.oauth_workspace_ids[1], "operator-foreign"
    )
    api.http.headers["Authorization"] = "Bearer " + foreign
    for suffix in ("", "/content"):
        assert_error(await api.http.get(f"{PREFIX}/documents/{document.document_id}{suffix}"), 404)
    for suffix in ("/audit", "/submit"):
        assert_error(
            await api.http.post(
                f"{PREFIX}/documents/{document.document_id}{suffix}",
                headers={"Idempotency-Key": KEY},
            ),
            404,
        )
    response = await api.http.post(
        f"{PREFIX}/elicitations/{public.ticket_id}/approve",
        json={"code": code, "confirmed": True},
        headers={"Idempotency-Key": KEY},
    )
    assert response.status_code == 404
    assert (await api.http.get(PREFIX + "/ledger")).json()["entries"] == []
    assert (await api.http.get(PREFIX + "/elicitations/pending")).json()["tickets"] == []
    with api.services.store.connection() as connection:
        assert connection.execute("SELECT attempts FROM approval_tickets").fetchone()[0] == 0


async def test_cors_preflight_trace_and_demo_header_fail_closed(api: ApiRig) -> None:
    preflight = await api.http.options(
        PREFIX + "/documents",
        headers={
            "Origin": "https://console.example.test",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization, content-type, idempotency-key",
        },
    )
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == "https://console.example.test"
    trace = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    response = await api.http.get(PREFIX + "/operator/me", headers={"traceparent": trace})
    assert response.headers["x-trace-id"] == "a" * 32
    assert_error(
        await api.http.get(PREFIX + "/ledger", headers={"X-Demo-Run": "../../main.sqlite3"}), 404
    )


@pytest.mark.parametrize("key", ["short", "x" * 129, "contains spaces to reject"])
async def test_invalid_idempotency_key_and_secret_safe_validation(api: ApiRig, key: str) -> None:
    document, public, code = await ticket(api)
    result = await api.http.post(
        f"{PREFIX}/documents/{document.document_id}/submit", headers={"Idempotency-Key": key}
    )
    assert_error(result, 422)
    bad = await api.http.post(
        f"{PREFIX}/elicitations/{public.ticket_id}/approve",
        json={"code": "never-echo", "confirmed": True},
        headers={"Idempotency-Key": KEY},
    )
    assert_error(bad, 422)
    assert "never-echo" not in bad.text
    assert_error(
        await api.http.post(
            f"{PREFIX}/elicitations/{public.ticket_id}/approve",
            json={"code": code, "confirmed": 1},
            headers={"Idempotency-Key": KEY},
        ),
        422,
    )


async def test_login_and_session_limits_persist(api: ApiRig) -> None:
    for _ in range(10):
        assert (await api.upload(b"invalid", "application/pdf")).status_code == 415
    assert_error(await api.upload(receipt()), 429)
    for _ in range(60):
        assert (await api.http.get(PREFIX + "/elicitations/pending")).status_code == 200
    assert_error(await api.http.get(PREFIX + "/elicitations/pending"), 429)
    # The counter is durable and keyed by session, even with a newly composed app/store.
    other = create_app(api.services.settings)
    async with (
        running(other),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(other),
            base_url="https://backend.example.test",
            headers={"Authorization": "Bearer " + api.token},
        ) as http,
    ):
        assert_error(await http.get(PREFIX + "/elicitations/pending"), 429)
    for _ in range(9):
        result = await api.http.post(
            PREFIX + "/operator/login", json={"username": "missing", "password": PASSWORD}
        )
        assert result.status_code == 401
    assert_error(
        await api.http.post(
            PREFIX + "/operator/login", json={"username": "operator-one", "password": PASSWORD}
        ),
        429,
    )


async def test_symlink_storage_and_content_are_rejected(api: ApiRig, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    directory = api.services.settings.data_dir / "uploads"
    directory.symlink_to(outside, target_is_directory=True)
    response = await api.upload(receipt())
    assert response.status_code >= 400
    assert list(outside.iterdir()) == []
    directory.unlink()
    uploaded = await api.upload(receipt())
    assert uploaded.status_code == 201
    document = DocumentResponse.model_validate(uploaded.json())
    with api.services.store.connection() as connection:
        stored = Path(connection.execute("SELECT stored_path FROM documents").fetchone()[0])
    await asyncio.to_thread(stored.unlink)
    await asyncio.to_thread(stored.symlink_to, tmp_path / "private")
    (tmp_path / "private").write_text("never-leak-content")
    response = await api.http.get(f"{PREFIX}/documents/{document.document_id}/content")
    assert_error(response, 404)
    assert "never-leak-content" not in response.text


async def test_openapi_is_deterministic_and_real_route_schemas(api: ApiRig) -> None:
    schema = api.app.openapi()
    assert "/api/v1/documents" in schema["paths"]
    assert "/api/v1/voice/audio" in schema["paths"]
    assert "/api/v1/demo/runs" in schema["paths"]
    assert schema["paths"]["/api/v1/documents"]["post"]["requestBody"]["content"][
        "multipart/form-data"
    ]
    assert "stored_path" not in json.dumps(schema)
    assert "OperatorSession" in schema["components"]["securitySchemes"]
    first = create_app(api.services.settings).openapi()
    second = create_app(api.services.settings).openapi()
    assert first == second == schema


async def test_exact_file_limit_and_pixel_budgets(api: ApiRig) -> None:
    import struct
    import zlib

    small = image_bytes("PNG")
    payload = b"\0" * (10_000_000 - len(small) - 12)
    kind = b"raNd"
    chunk = (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload))
    )
    exact = small[:-12] + chunk + small[-12:]
    assert len(exact) == 10_000_000
    response = await api.upload(exact, "image/png", "exact.png")
    assert response.status_code == 201, response.text
    assert response.json()["size_bytes"] == 10_000_000
    with pymupdf.open() as pdf:
        pdf.new_page(width=3000, height=3000)
        too_large_page = pdf.tobytes()
    assert_error(await api.upload(too_large_page), 422)
    with pymupdf.open() as pdf:
        for _ in range(8):
            pdf.new_page(width=1800, height=1800)
        too_large_document = pdf.tobytes()
    assert_error(await api.upload(too_large_document), 422)
    # A tiny valid PNG can advertise excessive dimensions before native pixel allocation.
    oversized = bytearray(small)
    oversized[16:24] = struct.pack(">II", 5000, 5000)
    oversized[29:33] = struct.pack(">I", zlib.crc32(oversized[12:29]))
    assert_error(await api.upload(bytes(oversized), "image/png"), 422)


async def test_ledger_cursor_and_approval_rate_limit(api: ApiRig) -> None:
    for index in range(3):
        key = f"synthetic-key-number-{index}"
        _document, public, code = await ticket(api, number=f"SYN-{index}", key=key)
        response = await api.http.post(
            f"{PREFIX}/elicitations/{public.ticket_id}/approve",
            json={"code": code, "confirmed": True},
            headers={"Idempotency-Key": key},
        )
        assert response.status_code == 200
    seen: set[UUID] = set()
    cursor: UUID | None = None
    while True:
        query = {"limit": "1"}
        if cursor:
            query["cursor"] = str(cursor)
        response = await api.http.get(PREFIX + "/ledger", params=query)
        page = LedgerPage.model_validate(response.json())
        assert len(page.entries) == 1 and page.entries[0].ledger_id not in seen
        seen.add(page.entries[0].ledger_id)
        cursor = page.next_cursor
        if cursor is None:
            break
    assert len(seen) == 3
    for _ in range(7):
        # Schema-invalid attempts still consume the session-level approval budget.
        response = await api.http.post(
            f"{PREFIX}/elicitations/{public.ticket_id}/approve",
            json={"code": "malformed", "confirmed": True},
            headers={"Idempotency-Key": key},
        )
        assert_error(response, 422)
    response = await api.http.post(
        f"{PREFIX}/elicitations/{public.ticket_id}/approve",
        json={"code": code, "confirmed": True},
        headers={"Idempotency-Key": key},
    )
    assert_error(response, 429)


async def test_upload_cleanup_on_failure(api: ApiRig, monkeypatch: pytest.MonkeyPatch) -> None:
    from bhashadesk.errors import StorageError
    from bhashadesk.models import DocumentRecord

    def failed_persist(_record: DocumentRecord) -> None:
        raise StorageError()

    monkeypatch.setattr(api.services.store, "persist_document", failed_persist)
    response = await api.upload(receipt())
    assert_error(response, 503)
    assert list((api.services.settings.data_dir / "uploads").iterdir()) == []


async def test_upload_cancellation_retains_worker_then_cleans(
    api: ApiRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from bhashadesk import uploads
    from bhashadesk.ocr import MediaType

    entered, release = threading.Event(), threading.Event()
    original = uploads.validate_document

    def blocked(data: bytes, declared: str | None) -> MediaType:
        entered.set()
        if not release.wait(5):
            raise RuntimeError("Test worker was not released")
        return original(data, declared)

    monkeypatch.setattr(uploads, "validate_document", blocked)
    task = asyncio.create_task(api.upload(receipt()))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
        # A worker still validating a file must not block unrelated HTTP requests.
        health = await asyncio.wait_for(api.http.get("/health/live"), 1)
        assert health.status_code == 200
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert list((api.services.settings.data_dir / "uploads").iterdir()) == []
    with api.services.store.connection() as connection:
        assert connection.execute("SELECT count(*) FROM documents").fetchone()[0] == 0


async def test_disconnect_closes_multipart_spools(
    api: ApiRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tempfile import SpooledTemporaryFile

    import starlette.formparsers
    from starlette.types import Message, Scope

    spools: list[SpooledTemporaryFile[bytes]] = []
    original = starlette.formparsers.SpooledTemporaryFile

    def tracked(max_size: int) -> SpooledTemporaryFile[bytes]:
        spool = original(max_size=max_size)
        spools.append(spool)
        return spool

    monkeypatch.setattr(starlette.formparsers, "SpooledTemporaryFile", tracked)
    messages: list[Message] = [
        {
            "type": "http.request",
            "body": b"".join(multipart(b"x" * 2_000_000, end=False)),
            "more_body": True,
        },
        {"type": "http.disconnect"},
    ]
    responses: list[Message] = []

    async def receive() -> Message:
        return messages.pop(0)

    async def send(message: Message) -> None:
        responses.append(message)

    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "https",
        "method": "POST",
        "path": PREFIX + "/documents",
        "raw_path": (PREFIX + "/documents").encode(),
        "query_string": b"",
        "root_path": "",
        "server": ("backend.example.test", 443),
        "client": ("127.0.0.1", 12345),
        "headers": [
            (b"host", b"backend.example.test"),
            (b"authorization", ("Bearer " + api.token).encode()),
            (b"content-type", b"multipart/form-data; boundary=boundary"),
        ],
    }
    await api.app(scope, receive, send)
    assert spools and all(spool.closed for spool in spools)
    assert any(
        message["type"] == "http.response.start" and message["status"] == 400
        for message in responses
    )


async def test_mcp_ticket_keys_remain_approvable_through_http(api: ApiRig) -> None:
    uploaded = DocumentResponse.model_validate((await api.upload(receipt())).json())
    result = await api.services.workflow.audit_document(
        operator_actor(api.operator), uploaded.document_id
    )
    public = await api.services.approvals.create_ticket(
        operator_actor(api.operator), result.audit_id, "mcp-short"
    )
    pending = PendingResponse.model_validate(
        (await api.http.get(PREFIX + "/elicitations/pending")).json()
    )
    item = next(ticket for ticket in pending.tickets if ticket.ticket_id == public.ticket_id)
    assert 16 <= len(item.idempotency_key) <= 128
    response = await api.http.post(
        f"{PREFIX}/elicitations/{public.ticket_id}/approve",
        json={"code": item.code, "confirmed": True},
        headers={"Idempotency-Key": item.idempotency_key},
    )
    assert response.status_code == 200
    assert response.json()["ledger_entry"]["idempotency_key"] == "mcp-short"
    repeated = await api.http.post(
        f"{PREFIX}/elicitations/{public.ticket_id}/approve",
        json={"code": item.code, "confirmed": True},
        headers={"Idempotency-Key": item.idempotency_key},
    )
    assert repeated.json() == response.json()


async def test_application_deprecation_warnings_still_fail() -> None:
    import warnings

    with pytest.raises(DeprecationWarning):
        warnings.warn("Application warning must remain an error", DeprecationWarning, stacklevel=1)
