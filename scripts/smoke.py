"""Real file-backed, subprocess-restart smoke without providers or credentials."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import os
import re
import secrets
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from typing import Protocol, cast
from uuid import UUID, uuid4

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import Client
from mcp.client import ClientRequestContext
from mcp.client._transport import TransportStreams
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, ElicitRequestParams, ElicitResult, InputRequiredResult
from PIL import Image, ImageDraw, ImageFont
from pydantic import SecretStr
from pytest_socket import disable_socket

from bhashadesk.app import Services, create_app
from bhashadesk.auth import AccessTokenVerifier
from bhashadesk.cimd import PublicJsonFetcher, json_object
from bhashadesk.errors import DomainError
from bhashadesk.mcp_gateway import PROTOCOL
from bhashadesk.models import DocumentRecord, Principal, ResumeResult
from bhashadesk.ocr import OcrEngine, _pdf_module
from bhashadesk.settings import AuthMode, Environment, ProviderMode, Settings
from bhashadesk.store import SCHEMA_VERSION, Store
from bhashadesk.workflow import WorkflowService

RESTART_CHECK = """
import json
import sys
from pathlib import Path
from bhashadesk.store import SCHEMA_VERSION, Store

store = Store(Path(sys.argv[1]))
store.initialize()
with store.connection() as connection:
    assert connection.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
    assert connection.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    assert connection.execute('PRAGMA busy_timeout').fetchone()[0] == 5000
    assert connection.execute('PRAGMA synchronous').fetchone()[0] == 2
    assert connection.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
    version = connection.execute('SELECT version FROM schema_migrations').fetchone()[0]
    assert version == SCHEMA_VERSION
    row = connection.execute('SELECT document_id,size_bytes FROM documents').fetchone()
    assert row is not None and row[0] == sys.argv[2] and row[1] == 17
    assert connection.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
print(json.dumps({'schema_version': SCHEMA_VERSION, 'restart': 'passed', 'persisted_rows': 1}))
"""


def smoke() -> dict[str, object]:
    with TemporaryDirectory(prefix="bhashadesk-smoke-") as temporary:
        path = Path(temporary) / "smoke.sqlite3"
        store = Store(path)
        store.initialize()
        document = DocumentRecord(
            document_id=uuid4(),
            workspace_id=uuid4(),
            subject="synthetic-smoke",
            client_id="smoke",
            file_hash="a" * 64,
            filename="synthetic.pdf",
            media_type="application/pdf",
            stored_path=Path("synthetic.pdf"),
            size_bytes=17,
            created_at=datetime.now(UTC),
        )
        store.persist_document(document)
        # All parent connections close before a fresh interpreter reopens the file.
        result = subprocess.run(
            (sys.executable, "-I", "-c", RESTART_CHECK, str(path), str(document.document_id)),
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        expected = {"schema_version": SCHEMA_VERSION, "restart": "passed", "persisted_rows": 1}
        observed: object = json.loads(result.stdout)
        if observed != expected:
            raise RuntimeError("Restart smoke did not confirm durable state")
    return {**expected, "temporary_files": "cleaned"}


class _FixturePage(Protocol):
    def insert_text(self, point: tuple[int, int], text: str, *, fontsize: int) -> object: ...


class _FixturePdf(Protocol):
    def new_page(self, *, width: int, height: int) -> _FixturePage: ...
    def save(self, path: Path) -> None: ...
    def close(self) -> None: ...


class _FixtureModule(Protocol):
    def open(self) -> _FixturePdf: ...


def receipt_lines(
    number: str, subtotal: str, gst: str, total: str, *, gstin: bool = True
) -> list[str]:
    lines = [
        "Vendor: Synthetic Vendor",
        f"Invoice: {number}",
        "Date: 2026-01-01",
        f"Subtotal: {subtotal}",
        f"GST: {gst}",
        f"Total: {total}",
        "Currency: INR",
    ]
    if gstin:
        lines.insert(1, "GSTIN: 99AAAAA0000A1ZR")
    return lines


def pipeline_documents(directory: Path, store: Store, principal: Principal) -> list[DocumentRecord]:
    module = cast(_FixtureModule, _pdf_module())
    documents: list[DocumentRecord] = []
    cases = (
        ("SYN-PASS", "1200.00", "216.00", "1416.00", True),
        ("SYN-GSTIN", "2600.00", "468.00", "3068.00", False),
        ("SYN-ARITH", "1200.00", "216.00", "1400.00", True),
        ("SYN-CAP", "15000.01", "0.00", "15000.01", True),
        ("SYN-SCAN", "1200.00", "216.00", "1416.00", True),
    )
    for index, (number, subtotal, gst, total, gstin) in enumerate(cases):
        lines = receipt_lines(number, subtotal, gst, total, gstin=gstin)
        path = directory / f"{index}.pdf"
        media_type = "application/pdf"
        if index == 4:
            path, media_type = directory / "scan.png", "image/png"
            with Image.new("RGB", (1400, 1000), "white") as image:
                draw = ImageDraw.Draw(image)
                font = ImageFont.load_default(size=32)
                for line_index, line in enumerate(lines):
                    draw.text((40, 40 + line_index * 80), line, fill="black", font=font)
                image.save(path)
        else:
            pdf = module.open()
            try:
                page = pdf.new_page(width=650, height=650)
                for line_index, line in enumerate(lines):
                    page.insert_text((30, 40 + line_index * 40), line, fontsize=18)
                pdf.save(path)
            finally:
                pdf.close()
        data = path.read_bytes()
        document = DocumentRecord.model_validate(
            {
                "document_id": uuid4(),
                "workspace_id": principal.workspace_id,
                "subject": principal.subject,
                "client_id": principal.client_id,
                "file_hash": hashlib.sha256(data).hexdigest(),
                "filename": path.name,
                "media_type": media_type,
                "stored_path": path,
                "size_bytes": len(data),
                "created_at": datetime.now(UTC),
            }
        )
        store.persist_document(document)
        documents.append(document)
    return documents


PIPELINE_RESTART = """
import json, sys
from pathlib import Path
from uuid import UUID
from bhashadesk.store import Store
store = Store(Path(sys.argv[1]))
store.initialize()
expected = json.loads(sys.argv[3])
for entry in expected:
    audit = store.get_audit(UUID(sys.argv[2]), UUID(entry['audit_id'])).audit
    assert audit.status.value == entry['status']
    assert [issue.code.value for issue in audit.issues] == entry['issues']
with store.connection() as connection:
    assert connection.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
    assert connection.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    assert connection.execute('PRAGMA synchronous').fetchone()[0] == 2
    assert connection.execute('PRAGMA busy_timeout').fetchone()[0] == 5000
    assert connection.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
    assert connection.execute('SELECT count(*) FROM audit_runs').fetchone()[0] == 5
    assert connection.execute('SELECT count(*) FROM ledger_entries').fetchone()[0] == 0
    assert connection.execute('SELECT count(*) FROM approval_tickets').fetchone()[0] == 0
print('restart passed')
"""


async def pipeline_smoke(directory: Path) -> dict[str, object]:
    store = Store(directory / "pipeline.sqlite3")
    await asyncio.to_thread(store.initialize)
    principal = Principal(
        subject="synthetic-smoke", client_id="smoke", workspace_id=uuid4(), scopes=frozenset()
    )
    documents = await asyncio.to_thread(pipeline_documents, directory, store, principal)
    engine = OcrEngine(Settings())
    await asyncio.to_thread(engine.warmup)
    workflow = WorkflowService(store, Settings(), ocr=engine)
    expected = [
        ("PASS", []),
        ("BLOCKED", ["GSTIN_REQUIRED"]),
        ("BLOCKED", ["ARITHMETIC_MISMATCH"]),
        ("BLOCKED", ["BILL_CAP_EXCEEDED"]),
    ]
    results: list[dict[str, object]] = []
    for index, document in enumerate(documents):
        audit = await workflow.audit_document(principal, document.document_id)
        issues = [issue.code.value for issue in audit.issues]
        if index < 4:
            assert (audit.status.value, issues) == expected[index]
        else:
            assert audit.status.value == "NEEDS_REVIEW" and "MISSING_EVIDENCE" in issues
            assert audit.candidate is not None and str(audit.candidate.total) == "1416.00"
        results.append(
            {
                "audit_id": str(audit.audit_id),
                "status": audit.status.value,
                "issues": issues,
                "total": str(audit.candidate.total) if audit.candidate else None,
            }
        )
    scanned = documents[-1]
    raw = await engine.extract(scanned.stored_path, scanned.media_type)
    assert "SYN-SCAN" in raw.text and "1416.00" in raw.text
    assert any(line.method.value == "ocr" for line in raw.lines)
    restart = await asyncio.to_thread(
        subprocess.run,
        (
            sys.executable,
            "-I",
            "-c",
            PIPELINE_RESTART,
            str(store.path),
            str(principal.workspace_id),
            json.dumps(results),
        ),
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert restart.stdout.strip() == "restart passed"
    return {
        "schema_version": 1,
        "restart": "passed",
        "persisted_audits": 5,
        "policy_outputs": results,
        "real_scanned_ocr": "passed",
        "ocr_review_reasons": [reason.code.value for reason in raw.review_reasons],
        "runtime": {
            name: importlib.metadata.version(name)
            for name in ("pymupdf", "rapidocr-onnxruntime", "onnxruntime")
        },
        "provider_mode": "offline",
        "public_network": "blocked",
        "api_keys": "absent",
    }


class _TestOnlyJwks(PublicJsonFetcher):
    """Replace configured issuer networking only; real JWT verification is retained."""

    def __init__(self, url: str, body: bytes) -> None:
        super().__init__()
        self.url, self.body = url, body
        self.calls = 0

    async def fetch(self, url: str) -> bytes:
        assert url == self.url
        self.calls += 1
        return self.body


@asynccontextmanager
async def _sdk_transport(http: httpx2.AsyncClient) -> AsyncIterator[TransportStreams]:
    async with streamable_http_client(
        "https://backend.example.test/mcp", http_client=http, terminate_on_close=False
    ) as streams:
        yield streams


async def _completion(context: ClientRequestContext, params: ElicitRequestParams) -> ElicitResult:
    return ElicitResult(action="accept", content={"completed": True})


STRICT_RESTART = """
import sys
from pathlib import Path
from bhashadesk.store import Store
store = Store(Path(sys.argv[1]))
store.initialize()
with store.connection() as connection:
    assert connection.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
    assert connection.execute('SELECT count(*) FROM ledger_entries').fetchone()[0] == 1
    row = connection.execute('SELECT ledger_id FROM ledger_entries').fetchone()
    assert row[0] == sys.argv[2]
    row = connection.execute('SELECT status,encrypted_code FROM approval_tickets').fetchone()
    assert row[0] == 'APPROVED' and row[1] is None
    assert connection.execute('SELECT count(*) FROM approval_tickets').fetchone()[0] == 1
print('strict restart passed')
"""


def _temporary_keys(directory: Path) -> list[Path]:
    directory.mkdir(mode=0o700)
    keys = directory / "keys"
    keys.mkdir(mode=0o700)
    paths = [keys / name for name in ("otp", "state", "pepper")]
    for path in paths:
        with path.open("xb") as handle:
            path.chmod(0o600)
            handle.write(os.urandom(32))
    return paths


async def strict_security_smoke(directory: Path) -> dict[str, object]:
    directory = await asyncio.to_thread(directory.resolve)
    paths = await asyncio.to_thread(_temporary_keys, directory)
    workspace = uuid4()
    settings = Settings(
        env=Environment.TEST,
        data_dir=directory,
        public_base_url="https://backend.example.test",
        console_base_url="https://console.example.test",
        allowed_hosts=("backend.example.test",),
        allowed_origins=("https://console.example.test",),
        oauth_issuer="https://issuer.example.test",
        oauth_audience="https://backend.example.test/mcp",
        oauth_jwks_url="https://issuer.example.test/jwks",
        oauth_workspace_ids=(workspace,),
        registered_client_ids=("strict-smoke",),
        otp_key_file=paths[0],
        state_key_file=paths[1],
        operator_pepper_file=paths[2],
    )
    key = await asyncio.to_thread(rsa.generate_private_key, public_exponent=65537, key_size=2048)
    jwk = json_object(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()).encode())
    fetcher = _TestOnlyJwks(
        "https://issuer.example.test/jwks",
        json.dumps(
            {"keys": [jwk | {"kid": "temporary-test-key", "alg": "RS256", "use": "sig"}]}
        ).encode(),
    )
    now = int(time())
    token = jwt.encode(
        {
            "iss": settings.oauth_issuer,
            "aud": settings.oauth_audience,
            "sub": "synthetic-smoke",
            "client_id": "strict-smoke",
            "workspace_id": str(workspace),
            "scope": "mcp:read mcp:write",
            "iat": now - 1,
            "exp": now + 300,
        },
        key,
        algorithm="RS256",
        headers={"typ": "at+jwt", "kid": "temporary-test-key"},
    )
    app = create_app(settings)
    services: object = app.state.services
    assert isinstance(services, Services)
    services.auth = AccessTokenVerifier(settings, fetcher=fetcher)
    app.state.auth = services.auth
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app), base_url="https://backend.example.test"
        ) as anonymous:
            denied = await anonymous.post("/mcp", content=b"{}")
            assert (
                denied.status_code == 401
                and "resource_metadata=" in denied.headers["www-authenticate"]
            )
        principal = await services.auth.verify_access_token(
            token, frozenset({"mcp:read", "mcp:write"})
        )
        documents = await asyncio.to_thread(
            pipeline_documents, directory, services.store, principal
        )
        audit = await services.workflow.audit_document(principal, documents[0].document_id)
        assert audit.status.value == "PASS"
        arguments = {
            "document_id": str(audit.document_id),
            "audit_id": str(audit.audit_id),
            "idempotency_key": "strict-smoke-submit",
        }
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app),
                base_url="https://backend.example.test",
                headers={"Authorization": "Bearer " + token},
            ) as http,
            Client(
                _sdk_transport(http),
                mode=PROTOCOL,
                elicitation_callback=_completion,
                input_required_max_rounds=3,
                cache=None,
            ) as client,
        ):
            first = await client.session.call_tool(
                "submit_invoice", arguments, allow_input_required=True
            )
            assert isinstance(first, InputRequiredResult) and first.request_state is not None
            wire = first.model_dump_json(by_alias=True)
            assert '"resultType":"input_required"' in wire and '"requestState"' in wire
            assert "debugPreviewCode" not in wire and '"otp"' not in wire.lower()
            forged = await client.session.call_tool(
                "submit_invoice",
                arguments,
                input_responses={
                    "approval": ElicitResult(action="accept", content={"completed": True})
                },
                request_state=first.request_state,
                allow_input_required=True,
            )
            assert isinstance(forged, InputRequiredResult)
            with services.store.connection() as connection:
                assert connection.execute("SELECT count(*) FROM ledger_entries").fetchone()[0] == 0
            password = SecretStr("test-only manual operator passphrase")
            await asyncio.to_thread(
                services.operators.create_operator, "smoke-human", password, workspace
            )
            session = await services.operators.login("smoke-human", password, "127.0.0.1")
            queue = await services.approvals.pending_for_operator(session.principal)
            assert len(queue) == 1 and queue[0].idempotency_key is not None
            approved = await services.approvals.approve_ticket(
                session.principal,
                queue[0].ticket_id,
                queue[0].code.get_secret_value(),
                True,
                queue[0].idempotency_key,
            )
            assert approved.ledger_entry is not None
            ledger_id = str(approved.ledger_entry.ledger_id)
            for _ in range(2):
                result = await client.session.call_tool(
                    "submit_invoice",
                    arguments,
                    input_responses={
                        "approval": ElicitResult(action="accept", content={"completed": True})
                    },
                    request_state=first.request_state,
                    allow_input_required=True,
                )
                assert isinstance(result, CallToolResult) and not result.is_error
                resumed = ResumeResult.model_validate(result.structured_content)
                assert resumed.ledger_entry is not None
                assert str(resumed.ledger_entry.ledger_id) == ledger_id
            await services.operators.logout(session.token.get_secret_value())
    assert fetcher.calls == 1
    restarted = await asyncio.to_thread(
        subprocess.run,
        (sys.executable, "-I", "-c", STRICT_RESTART, str(services.store.path), ledger_id),
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert restarted.stdout.strip() == "strict restart passed"
    return {
        "identity_evidence": "temporary test-only RSA key; configured JWKS transport fixture",
        "strict_jwt_verification": "passed",
        "unauthenticated_rejection": 401,
        "actual_sdk_round_1": "input_required",
        "forged_completion": "pending; zero ledger rows",
        "operator_service_approval": "passed",
        "round_2_and_replay": "same ledger ID",
        "fresh_interpreter_reopen": "passed",
        "ledger_rows": 1,
        "terminal_encrypted_code": "removed",
        "protocol": PROTOCOL,
        "packages": {
            name: importlib.metadata.version(name)
            for name in ("mcp", "mcp-types", "fastapi", "starlette")
        },
        "production_identity": "unverified",
    }


async def phase_three_smoke(directory: Path) -> dict[str, object]:
    pipeline = directory / "pipeline"
    pipeline.mkdir()
    return {
        "phase": 3,
        "schema_version": SCHEMA_VERSION,
        "pipeline": await pipeline_smoke(pipeline),
        "security": await strict_security_smoke(directory / "strict"),
        "public_network": "blocked",
        "provider_mode": "offline",
    }


def browser_server(root: Path, api_origin: str, console_origin: str) -> None:
    """Private Playwright process: real services; only the approval clock is injectable."""
    from unittest.mock import patch

    import uvicorn

    from bhashadesk.approvals import ApprovalService

    root = root.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = root / "data"
    data.mkdir(mode=0o700, exist_ok=True)
    keys = data / "keys"
    keys.mkdir(mode=0o700, exist_ok=True)
    for name in ("otp", "state", "pepper"):
        key = keys / name
        if not key.exists():
            fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as key_stream:
                key_stream.write(secrets.token_bytes(32))
    workspace = UUID("00000000-0000-4000-8000-000000000099")
    settings = Settings(
        _env_file=None,
        _env_prefix="BH_BROWSER_ISOLATED_",
        env=Environment.TEST,
        auth_mode=AuthMode.DEV_BYPASS,
        bind_host="127.0.0.1",
        data_dir=data,
        public_base_url=api_origin,
        console_base_url=console_origin,
        allowed_hosts=("127.0.0.1",),
        allowed_origins=(console_origin,),
        oauth_workspace_ids=(workspace,),
        registered_client_ids=("browser-fixture",),
        otp_key_file=keys / "otp",
        state_key_file=keys / "state",
        operator_pepper_file=keys / "pepper",
        provider_mode=ProviderMode.OFFLINE,
        cloud_text_consent=False,
        demo_enabled=True,
        gemini_api_key=None,
        groq_api_key=None,
    )

    def clock() -> float:
        path = root / "clock-offset"
        offset = int(path.read_text()) if path.exists() else 0
        if not 0 <= offset <= 301:
            raise ValueError("Invalid fixture clock")
        return time() + offset

    class BrowserApprovals(ApprovalService):
        def __init__(self, store: Store, settings: Settings) -> None:
            super().__init__(store, settings, clock=clock)

    with patch("bhashadesk.app.ApprovalService", BrowserApprovals):
        application = create_app(settings)
        store: object = application.state.services.store
        # Provisioning precedes serving, and uses the same scrypt/SQLite account implementation.
        if not isinstance(store, Store):
            raise RuntimeError("Browser store unavailable")
        store.initialize()
        credential_path = root / "credentials.json"
        if not credential_path.exists():
            from bhashadesk.operator_auth import OperatorAuth

            username, password = "browser-" + secrets.token_hex(8), secrets.token_urlsafe(32)
            OperatorAuth(store, settings).create_operator(username, SecretStr(password), workspace)
            fd = os.open(credential_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as stream:
                json.dump({"username": username, "password": password}, stream)
        from urllib.parse import urlsplit

        port = urlsplit(api_origin).port
        if port is None or not api_origin.startswith("http://127.0.0.1:"):
            raise ValueError("Browser listener must be loopback")
        uvicorn.run(
            application, host="127.0.0.1", port=port, workers=1, access_log=False, log_level="error"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", type=int, choices=(1, 2, 3, 4, 5))
    parser.add_argument("--browser-server", action="store_true")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--api-origin")
    parser.add_argument("--console-origin")
    arguments = parser.parse_args()
    try:
        if arguments.browser_server:
            root: object = arguments.root
            api_origin: object = arguments.api_origin
            console_origin: object = arguments.console_origin
            if (
                not isinstance(root, Path)
                or not isinstance(api_origin, str)
                or not isinstance(console_origin, str)
            ):
                raise ValueError("Browser fixture arguments required")
            browser_server(root, api_origin, console_origin)
            return 0
        if arguments.phase is None:
            raise ValueError("A phase is required")
        if arguments.phase in (4, 5):
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "tests/test_demo_cli.py::test_real_http_restart_smoke",
                    "-q",
                    "--disable-socket",
                    "--allow-unix-socket",
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if (
                result.returncode != 0
                or not re.search(r"1 passed(?: in|$)", result.stdout)
                or re.search(
                    r"[1-9][0-9]* (?:skipped|xfailed|xpassed|failed|errors?)", result.stdout
                )
            ):
                raise RuntimeError("Real HTTP smoke failed")
            report = {
                "schema_version": 1,
                "phase": arguments.phase,
                "real_http_demo_approval_restart": "passed",
            }
            output = Path(f"artifacts/phase-{arguments.phase}/http-smoke.json")
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(report) + "\n")
        elif arguments.phase == 1:
            report = smoke()
        else:
            for name in tuple(os.environ):
                if name.startswith("BH_") or name in {"GEMINI_API_KEY", "GROQ_API_KEY"}:
                    os.environ.pop(name)
            disable_socket(allow_unix_socket=True)
            with TemporaryDirectory(prefix="bhashadesk-pipeline-") as temporary:
                report = asyncio.run(
                    phase_three_smoke(Path(temporary))
                    if arguments.phase == 3
                    else pipeline_smoke(Path(temporary))
                )
            report["temporary_files"] = "cleaned"
            output = Path(
                "artifacts/phase-3/security-smoke.json"
                if arguments.phase == 3
                else "artifacts/phase-2/pipeline-smoke.json"
            )
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report))
    except (
        AssertionError,
        DomainError,
        OSError,
        RuntimeError,
        ValueError,
        subprocess.SubprocessError,
    ):
        sys.stderr.write("Storage/pipeline smoke failed; no raw exception output retained.\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
