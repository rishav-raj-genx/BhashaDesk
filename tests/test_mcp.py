from __future__ import annotations

import asyncio
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from time import time
from typing import Protocol, runtime_checkable
from uuid import UUID, uuid4

import httpx2
import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from mcp import Client
from mcp.client import ClientRequestContext, InputRequiredRoundsExceededError
from mcp.client._transport import TransportStreams
from mcp.client.streamable_http import streamable_http_client
from mcp.types import (
    HEADER_MISMATCH,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    MISSING_REQUIRED_CLIENT_CAPABILITY,
    UNSUPPORTED_PROTOCOL_VERSION,
    CallToolResult,
    ElicitRequestParams,
    ElicitResult,
    InputRequiredResult,
)
from pydantic import SecretStr
from test_auth import IssuerTransport

from bhashadesk.app import Services, create_app
from bhashadesk.auth import AccessTokenVerifier
from bhashadesk.cimd import json_object
from bhashadesk.errors import ConfigurationError, DependencyError
from bhashadesk.mcp_gateway import MAX_REQUEST_BYTES, PROTOCOL
from bhashadesk.models import AuditResult, DocumentRecord, Principal
from bhashadesk.ocr import _PDF_LOCK, _pdf_module
from bhashadesk.settings import Settings


@dataclass
class Harness:
    app: FastAPI
    settings: Settings
    services: Services
    key: rsa.RSAPrivateKey
    transport: IssuerTransport
    audit: AuditResult
    requests: list[tuple[bytes, dict[str, str]]] = field(default_factory=list)
    responses: list[bytes] = field(default_factory=list)

    def token(self, scope: str = "mcp:read mcp:write", subject: str = "synthetic-submitter") -> str:
        now = int(time())
        return jwt.encode(
            {
                "iss": self.settings.oauth_issuer,
                "aud": self.settings.oauth_audience,
                "iat": now - 1,
                "exp": now + 600,
                "sub": subject,
                "client_id": "desktop",
                "workspace_id": str(self.settings.oauth_workspace_ids[0]),
                "scope": scope,
            },
            self.key,
            algorithm="RS256",
            headers={"typ": "at+jwt", "kid": "test-key"},
        )

    def http(self, app: FastAPI | None = None, *, token: str | None = None) -> httpx2.AsyncClient:
        async def capture_request(request: httpx2.Request) -> None:
            self.requests.append((await request.aread(), dict(request.headers)))

        async def capture_response(response: httpx2.Response) -> None:
            self.responses.append(await response.aread())

        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app or self.app),
            base_url="https://backend.example.test",
            headers={"Authorization": "Bearer " + (token if token is not None else self.token())},
            event_hooks={"request": [capture_request], "response": [capture_response]},
        )

    def arguments(self) -> dict[str, str]:
        return {
            "document_id": str(self.audit.document_id),
            "audit_id": str(self.audit.audit_id),
            "idempotency_key": "submit-one",
        }


async def accept(context: ClientRequestContext, params: ElicitRequestParams) -> ElicitResult:
    return ElicitResult(action="accept", content={"completed": True})


class _Page(Protocol):
    def insert_text(self, point: tuple[int, int], text: str, *, fontsize: int) -> object: ...


class _Document(Protocol):
    def new_page(self) -> _Page: ...
    def save(self, path: Path) -> None: ...
    def close(self) -> None: ...


@runtime_checkable
class _Writer(Protocol):
    def open(self) -> _Document: ...


def make_document(directory: Path, services: Services, principal: Principal) -> DocumentRecord:
    import hashlib
    from datetime import UTC, datetime
    from uuid import uuid4

    module: object = _pdf_module()
    assert isinstance(module, _Writer)
    path = directory / "synthetic.pdf"
    with _PDF_LOCK:
        document = module.open()
        try:
            page = document.new_page()
            lines = (
                "Vendor: Synthetic Vendor",
                "Invoice: SYN-2042",
                "Date: 2026-01-01",
                "GSTIN: 99AAAAA0000A1ZR",
                "Subtotal: 1200.00",
                "GST: 216.00",
                "Total: 1416.00",
                "Currency: INR",
            )
            for number, line in enumerate(lines):
                page.insert_text((40, 40 + number * 30), line, fontsize=14)
            document.save(path)
        finally:
            document.close()
    data = path.read_bytes()
    record = DocumentRecord(
        document_id=uuid4(),
        workspace_id=principal.workspace_id,
        subject=principal.subject,
        client_id=principal.client_id,
        file_hash=hashlib.sha256(data).hexdigest(),
        filename="synthetic.pdf",
        media_type="application/pdf",
        stored_path=path,
        size_bytes=len(data),
        created_at=datetime.now(UTC),
    )
    services.store.persist_document(record)
    return record


@asynccontextmanager
async def running(app: FastAPI) -> AsyncIterator[None]:
    entered, shutdown = asyncio.Event(), asyncio.Event()

    async def lifetime() -> None:
        async with app.router.lifespan_context(app):
            entered.set()
            await shutdown.wait()

    task = asyncio.create_task(lifetime())
    waiting = asyncio.create_task(entered.wait())
    try:
        done, _pending = await asyncio.wait({task, waiting}, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            await task
        yield
    finally:
        shutdown.set()
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        await task


@asynccontextmanager
async def http_transport(http: httpx2.AsyncClient) -> AsyncIterator[TransportStreams]:
    async with streamable_http_client(
        "https://backend.example.test/mcp", http_client=http, terminate_on_close=False
    ) as streams:
        yield streams


@pytest_asyncio.fixture
async def harness(server_settings: Settings, tmp_path: Path) -> AsyncIterator[Harness]:
    settings = server_settings.model_copy(
        update={"data_dir": tmp_path / "data", "registered_client_ids": ("desktop",)}
    )
    app = create_app(settings)
    services: object = app.state.services
    assert isinstance(services, Services)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = json_object(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()).encode())
    transport = IssuerTransport(
        json.dumps(
            {"keys": [public_key | {"kid": "test-key", "alg": "RS256", "use": "sig"}]}
        ).encode()
    )
    services.auth = AccessTokenVerifier(settings, fetcher=transport)
    app.state.auth = services.auth
    async with running(app):
        principal = Principal(
            subject="synthetic-submitter",
            workspace_id=settings.oauth_workspace_ids[0],
            client_id="desktop",
            scopes=frozenset({"mcp:read", "mcp:write"}),
        )
        document = await asyncio.to_thread(make_document, tmp_path, services, principal)
        audit = await services.workflow.audit_document(principal, document.document_id)
        yield Harness(app, settings, services, key, transport, audit)


@pytest.mark.asyncio
async def test_actual_sdk_stateless_input_required(harness: Harness) -> None:
    async with (
        harness.http() as http,
        Client(
            http_transport(http),
            mode=PROTOCOL,
            elicitation_callback=accept,
            input_required_max_rounds=3,
            cache=None,
        ) as client,
    ):
        tools = await client.list_tools()
        assert {tool.name for tool in tools.tools} == {
            "audit_invoice",
            "submit_invoice",
            "get_approval_status",
        }
        result = await client.session.call_tool(
            "submit_invoice", harness.arguments(), allow_input_required=True
        )
        assert isinstance(result, InputRequiredResult)
        assert result.request_state is not None and len(result.request_state) == 64
        again = await client.session.call_tool(
            "submit_invoice",
            harness.arguments(),
            input_responses={
                "approval": ElicitResult(action="accept", content={"completed": True})
            },
            request_state=result.request_state,
            allow_input_required=True,
        )
        assert (
            isinstance(again, InputRequiredResult) and again.request_state == result.request_state
        )
    wire = json_object(harness.responses[-1])
    assert isinstance(wire["result"], dict) and wire["result"]["resultType"] == "input_required"
    assert "inputRequests" in wire["result"] and "requestState" in wire["result"]


def result_body(response: httpx2.Response) -> dict[str, object]:
    result = json_object(response.content).get("result")
    assert isinstance(result, dict)
    return {key: value for key, value in result.items() if isinstance(key, str)}


def field_at(value: object, *keys: str) -> object:
    for key in keys:
        assert isinstance(value, dict)
        value = value.get(key)
    return value


async def rpc(
    http: httpx2.AsyncClient,
    method: str = "tools/call",
    *,
    params: dict[str, object] | None = None,
    capabilities: dict[str, object] | None = None,
    version: str = PROTOCOL,
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    arguments = dict(params or {})
    arguments["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientInfo": {"name": "security-test", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": capabilities
        if capabilities is not None
        else {"elicitation": {"form": {}}},
    }
    routing = {"MCP-Protocol-Version": version, "Mcp-Method": method}
    if method == "tools/call":
        routing["Mcp-Name"] = str(arguments.get("name", ""))
    return await http.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": arguments},
        headers=routing | (headers or {}),
    )


def business_counts(services: Services) -> tuple[int, int]:
    with services.store.connection() as connection:
        tickets = connection.execute("SELECT count(*) FROM approval_tickets").fetchone()[0]
        ledger = connection.execute("SELECT count(*) FROM ledger_entries").fetchone()[0]
        assert isinstance(tickets, int) and isinstance(ledger, int)
        return tickets, ledger


async def human(services: Services) -> tuple[UUID, str, str, str]:
    workspace = services.settings.oauth_workspace_ids[0]
    password = SecretStr("synthetic manual approval passphrase")
    await asyncio.to_thread(
        services.operators.create_operator, "human-operator", password, workspace
    )
    session = await services.operators.login("human-operator", password, "127.0.0.1")
    queue = await services.approvals.pending_for_operator(session.principal)
    assert len(queue) == 1 and queue[0].idempotency_key is not None
    code = queue[0].code.get_secret_value()
    result = await services.approvals.approve_ticket(
        session.principal, queue[0].ticket_id, code, True, queue[0].idempotency_key
    )
    assert result.ledger_entry is not None
    return (
        result.ledger_entry.ledger_id,
        code,
        session.token.get_secret_value(),
        str(queue[0].ticket_id),
    )


def assert_no_secrets(value: object, secrets: tuple[str, ...]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            assert str(key).casefold() not in {
                "otp",
                "debugpreviewcode",
                "password",
                "operator_token",
                "encrypted_code",
                "otp_hash",
            }
            assert_no_secrets(item, secrets)
    elif isinstance(value, list):
        for item in value:
            assert_no_secrets(item, secrets)
    elif isinstance(value, str):
        assert value not in secrets
        if value.startswith(("{", "[")):
            try:
                nested: object = json.loads(value)
            except ValueError:
                return
            assert_no_secrets(nested, secrets)


def save_wire(harness: Harness) -> None:
    def redact(value: object) -> object:
        if isinstance(value, dict):
            return {
                str(key): "[REDACTED]" if key == "requestState" else redact(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [redact(item) for item in value]
        return value

    artifact = Path(__file__).resolve().parents[1] / "artifacts/phase-3/step-3.4-wire.json"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    allowed = {"mcp-protocol-version", "mcp-method", "mcp-name", "content-type", "accept"}
    capture = {
        "provenance": (
            "Actual SDK/ASGI bytes from synthetic offline fixtures; "
            "handles redacted; no authorization headers retained."
        ),
        "requests": [
            {
                "headers": {key: value for key, value in headers.items() if key in allowed},
                "sha256": hashlib.sha256(body).hexdigest(),
                "json": redact(json.loads(body)),
            }
            for body, headers in harness.requests
        ],
        "responses": [
            {"sha256": hashlib.sha256(body).hexdigest(), "json": redact(json.loads(body))}
            for body in harness.responses
        ],
    }
    artifact.write_text(json.dumps(capture, indent=2) + "\n")


@pytest.mark.asyncio
async def test_sdk_roundtrip_across_app_instances(
    harness: Harness, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bhashadesk.approvals.secrets.randbelow", lambda upper: 6391)
    async with (
        harness.http() as http,
        Client(
            http_transport(http), mode=PROTOCOL, elicitation_callback=accept, cache=None
        ) as client,
    ):
        first = await client.session.call_tool(
            "submit_invoice", harness.arguments(), allow_input_required=True
        )
        assert isinstance(first, InputRequiredResult) and first.request_state is not None
    other_app = create_app(harness.settings)
    other: object = other_app.state.services
    assert isinstance(other, Services) and other is not harness.services
    other.auth = AccessTokenVerifier(harness.settings, fetcher=harness.transport)
    other_app.state.auth = other.auth
    async with running(other_app):
        async with (
            harness.http(other_app) as http,
            Client(
                http_transport(http), mode=PROTOCOL, elicitation_callback=accept, cache=None
            ) as client,
        ):
            forged = await client.session.call_tool(
                "submit_invoice",
                harness.arguments(),
                input_responses={
                    "approval": ElicitResult(action="accept", content={"completed": True})
                },
                request_state=first.request_state,
                allow_input_required=True,
            )
            assert (
                isinstance(forged, InputRequiredResult)
                and forged.request_state == first.request_state
            )
            assert business_counts(other) == (1, 0)
            ledger_id, code, operator_token, ticket_id = await human(other)
            result = await client.session.call_tool(
                "submit_invoice",
                harness.arguments(),
                input_responses={
                    "approval": ElicitResult(action="accept", content={"completed": True})
                },
                request_state=first.request_state,
                allow_input_required=True,
            )
            assert (
                isinstance(result, CallToolResult)
                and not result.is_error
                and result.result_type == "complete"
            )
            data: object = result.structured_content
            assert isinstance(data, dict) and data["ledger_entry"]["ledger_id"] == str(ledger_id)
            repeated = await client.session.call_tool(
                "submit_invoice",
                harness.arguments(),
                input_responses={
                    "approval": ElicitResult(action="accept", content={"completed": True})
                },
                request_state=first.request_state,
                allow_input_required=True,
            )
            assert (
                isinstance(repeated, CallToolResult)
                and repeated.structured_content == result.structured_content
            )
            status = await client.call_tool("get_approval_status", {"ticket_id": ticket_id})
            assert (
                isinstance(status.structured_content, dict)
                and status.structured_content["status"] == "APPROVED"
            )
            assert "ledger_entry" not in status.structured_content
        assert business_counts(other) == (1, 1)
    for payload in harness.responses:
        assert_no_secrets(json.loads(payload), (code, operator_token))
    assert not re.search(r"(?<![0-9A-Za-z])" + re.escape(code) + r"(?![0-9A-Za-z])", caplog.text)
    assert operator_token not in caplog.text
    for raw, headers in harness.requests:
        packet = json_object(raw)
        assert packet["method"] != "initialize" and "mcp-session-id" not in headers
        assert isinstance(packet["params"], dict) and "_meta" in packet["params"]
    assert any(
        b'"inputResponses"' in raw and b'"requestState"' in raw
        for raw, _headers in harness.requests
    )
    assert not other.ready
    await asyncio.to_thread(save_wire, harness)


@pytest.mark.asyncio
async def test_resource_metadata_challenges_and_scopes(harness: Harness) -> None:
    async with harness.http() as http:
        http.headers.pop("authorization")
        for path in (
            "/.well-known/oauth-protected-resource",
            "/.well-known/oauth-protected-resource/mcp",
        ):
            response = await http.get(path)
            assert response.status_code == 200
            assert json_object(response.content)["resource"] == "https://backend.example.test/mcp"
        denied = await rpc(
            http, params={"name": "submit_invoice", "arguments": harness.arguments()}
        )
        assert denied.status_code == 401
        expected = 'Bearer resource_metadata="https://backend.example.test/.well-known/oauth-protected-resource/mcp"'
        assert denied.headers["www-authenticate"] == expected
        assert denied.headers["cache-control"] == "no-store" and "traceparent" in denied.headers
        http.headers["authorization"] = "Bearer " + harness.token(scope="mcp:read")
        denied = await rpc(
            http, params={"name": "submit_invoice", "arguments": harness.arguments()}
        )
        assert denied.status_code == 403 and business_counts(harness.services) == (0, 0)
        assert (await rpc(http, "tools/list")).status_code == 200


@pytest.mark.parametrize("capabilities", [{}, {"elicitation": {"url": {}}}])
@pytest.mark.asyncio
async def test_absent_form_capability_creates_no_ticket(
    harness: Harness, capabilities: dict[str, object]
) -> None:
    async with harness.http() as http:
        response = await rpc(
            http,
            params={"name": "submit_invoice", "arguments": harness.arguments()},
            capabilities=capabilities,
        )
    assert (
        field_at(json_object(response.content), "error", "code")
        == MISSING_REQUIRED_CLIENT_CAPABILITY
    )
    assert business_counts(harness.services) == (0, 0)


@pytest.mark.parametrize("version", ["2025-11-25", "2025-03-26", "1900-01-01"])
@pytest.mark.asyncio
async def test_unsupported_protocol_creates_no_ticket(harness: Harness, version: str) -> None:
    async with harness.http() as http:
        response = await rpc(
            http,
            params={"name": "submit_invoice", "arguments": harness.arguments()},
            version=version,
        )
    assert response.status_code == 400
    assert field_at(json_object(response.content), "error", "code") == UNSUPPORTED_PROTOCOL_VERSION
    assert business_counts(harness.services) == (0, 0)


@pytest.mark.parametrize(
    "change", ["document_id", "audit_id", "idempotency_key", "state", "subject"]
)
@pytest.mark.asyncio
async def test_bound_state_replay_and_forged_completion(harness: Harness, change: str) -> None:
    async with harness.http() as http:
        first = result_body(
            await rpc(http, params={"name": "submit_invoice", "arguments": harness.arguments()})
        )
        state = first["requestState"]
        assert isinstance(state, str)
        arguments = harness.arguments()
        if change in arguments:
            arguments[change] = "changed-key" if change == "idempotency_key" else str(uuid4())
        if change == "state":
            state = ("a" if state[0] != "a" else "b") + state[1:]
        if change == "subject":
            http.headers["authorization"] = "Bearer " + harness.token(subject="other-subject")
        response = await rpc(
            http,
            params={
                "name": "submit_invoice",
                "arguments": arguments,
                "requestState": state,
                "inputResponses": {
                    "approval": {"action": "accept", "content": {"completed": True}}
                },
            },
        )
        assert result_body(response)["isError"] is True
    assert business_counts(harness.services) == (1, 0)


@pytest.mark.parametrize("action", ["decline", "cancel"])
@pytest.mark.asyncio
async def test_decline_is_durable_and_cleans_encrypted_code(harness: Harness, action: str) -> None:
    async with harness.http() as http:
        first = result_body(
            await rpc(http, params={"name": "submit_invoice", "arguments": harness.arguments()})
        )
        result = result_body(
            await rpc(
                http,
                params={
                    "name": "submit_invoice",
                    "arguments": harness.arguments(),
                    "requestState": first["requestState"],
                    "inputResponses": {"approval": {"action": action}},
                },
            )
        )
        assert (
            result["resultType"] == "complete"
            and field_at(result, "structuredContent", "ticket", "status") == "REJECTED"
        )
    with harness.services.store.connection() as connection:
        row = connection.execute("SELECT status,encrypted_code FROM approval_tickets").fetchone()
        assert tuple(row) == ("REJECTED", None)
    assert business_counts(harness.services) == (1, 0)


@pytest.mark.asyncio
async def test_expired_state_returns_explicit_terminal_result(harness: Harness) -> None:
    clock = [time()]
    harness.services.approvals._clock = lambda: clock[0]
    async with harness.http() as http:
        first = result_body(
            await rpc(http, params={"name": "submit_invoice", "arguments": harness.arguments()})
        )
        clock[0] += 300
        result = result_body(
            await rpc(
                http,
                params={
                    "name": "submit_invoice",
                    "arguments": harness.arguments(),
                    "requestState": first["requestState"],
                    "inputResponses": {
                        "approval": {"action": "accept", "content": {"completed": True}}
                    },
                },
            )
        )
    assert field_at(result, "structuredContent", "ticket", "status") == "EXPIRED"
    assert business_counts(harness.services) == (1, 0)


@pytest.mark.asyncio
async def test_sdk_client_retry_loop_is_bounded(harness: Harness) -> None:
    async with (
        harness.http() as http,
        Client(
            http_transport(http),
            mode=PROTOCOL,
            elicitation_callback=accept,
            input_required_max_rounds=2,
            cache=None,
        ) as client,
    ):
        with pytest.raises(InputRequiredRoundsExceededError):
            await client.call_tool("submit_invoice", harness.arguments())
    assert business_counts(harness.services) == (1, 0)
    with harness.services.store.connection() as connection:
        assert connection.execute("SELECT attempts FROM approval_tickets").fetchone()[0] == 0


@pytest.mark.parametrize(
    "method", ["approve_ticket", "elicitation/create", "operator/login", "initialize", "ping"]
)
@pytest.mark.asyncio
async def test_methods_are_not_operator_routes(harness: Harness, method: str) -> None:
    async with harness.http() as http:
        response = await rpc(http, method)
    assert response.status_code == 404
    assert field_at(json_object(response.content), "error", "code") == METHOD_NOT_FOUND


@pytest.mark.parametrize(
    "extra",
    [
        {"workspace_id": str(uuid4())},
        {"path": "/etc/passwd"},
        {"url": "https://attacker.example.test"},
        {"debugPreviewCode": "7391"},
        {"otp": "7391"},
    ],
)
@pytest.mark.asyncio
async def test_forbidden_arguments_never_echo_secrets(
    harness: Harness, extra: dict[str, str]
) -> None:
    async with harness.http() as http:
        response = await rpc(
            http, params={"name": "submit_invoice", "arguments": harness.arguments() | extra}
        )
    assert field_at(json_object(response.content), "error", "code") == INVALID_PARAMS
    assert_no_secrets(json.loads(response.content), ("7391",))
    assert business_counts(harness.services) == (0, 0)


@pytest.mark.asyncio
async def test_mismatched_initial_document_mints_no_ticket(harness: Harness) -> None:
    async with harness.http() as http:
        result = result_body(
            await rpc(
                http,
                params={
                    "name": "submit_invoice",
                    "arguments": harness.arguments() | {"document_id": str(uuid4())},
                },
            )
        )
    assert result["isError"] is True and business_counts(harness.services) == (0, 0)


@pytest.mark.asyncio
async def test_real_audit_tool_and_precise_schemas(harness: Harness) -> None:
    async with (
        harness.http() as http,
        Client(
            http_transport(http), mode=PROTOCOL, elicitation_callback=accept, cache=None
        ) as client,
    ):
        catalog = await client.list_tools()
        for tool in catalog.tools:
            assert (
                tool.input_schema["additionalProperties"] is False
                and tool.output_schema is not None
            )
            assert_no_secrets(tool.model_dump(mode="json", by_alias=True), ())
        audited = await client.call_tool(
            "audit_invoice", {"document_id": str(harness.audit.document_id)}
        )
        assert (
            isinstance(audited.structured_content, dict)
            and audited.structured_content["status"] == "PASS"
        )


@pytest.mark.parametrize("kind", ["oversize", "lying_length", "missing_length"])
@pytest.mark.asyncio
async def test_streamed_request_limits(harness: Harness, kind: str) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield b" " * (MAX_REQUEST_BYTES // 2)
        yield b" " * (MAX_REQUEST_BYTES // 2 + 1)

    headers = {
        "MCP-Protocol-Version": PROTOCOL,
        "Mcp-Method": "ping",
        "Content-Type": "application/json",
    }
    if kind == "oversize":
        headers["Content-Length"] = str(MAX_REQUEST_BYTES + 1)
    elif kind == "lying_length":
        headers["Content-Length"] = "1"
    async with harness.http() as http:
        http.event_hooks["request"] = []
        response = await http.post("/mcp", content=chunks(), headers=headers)
    assert response.status_code == 413 and business_counts(harness.services) == (0, 0)


@pytest.mark.asyncio
async def test_exact_request_limit_and_metadata_header_validation(harness: Harness) -> None:
    params = {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": PROTOCOL,
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    }
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": params}
    ).encode()
    body += b" " * (MAX_REQUEST_BYTES - len(body))
    async with harness.http() as http:
        response = await http.post(
            "/mcp",
            content=body,
            headers={
                "Content-Type": "application/json",
                "MCP-Protocol-Version": PROTOCOL,
                "Mcp-Method": "server/discover",
                "Accept": "application/json",
            },
        )
        assert response.status_code == 200 and result_body(response)["resultType"] == "complete"
        mismatch = await rpc(http, "server/discover", headers={"Mcp-Method": "tools/list"})
        assert field_at(json_object(mismatch.content), "error", "code") == HEADER_MISMATCH
        incomplete = await http.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {}},
            headers={
                "MCP-Protocol-Version": PROTOCOL,
                "Mcp-Method": "server/discover",
                "Accept": "application/json",
            },
        )
        assert incomplete.status_code == 400


@pytest.mark.parametrize(
    "headers",
    [{"Host": "evil.example.test"}, {"Origin": "https://evil.example.test"}, {"Origin": "null"}],
)
@pytest.mark.asyncio
async def test_host_origin_spoofing_rejected(harness: Harness, headers: dict[str, str]) -> None:
    async with harness.http() as http:
        response = await rpc(
            http,
            params={"name": "submit_invoice", "arguments": harness.arguments()},
            headers=headers,
        )
    assert response.status_code == 403 and business_counts(harness.services) == (0, 0)


@pytest.mark.asyncio
async def test_health_checks_actual_storage_and_ocr_assets(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with harness.http() as http:
        assert json_object((await http.get("/health/live")).content) == {"status": "ok"}
        assert (await http.get("/health/ready")).status_code == 200
        await asyncio.to_thread(harness.services.store.path.chmod, 0o400)
        assert (await http.get("/health/ready")).status_code == 503
        await asyncio.to_thread(harness.services.store.path.chmod, 0o600)

        def missing_models() -> None:
            raise DependencyError()

        monkeypatch.setattr(harness.services.ocr, "warmup", missing_models)
        response = await http.get("/health/ready")
        assert response.status_code == 503 and json_object(response.content) == {
            "status": "unavailable"
        }


@pytest.mark.asyncio
async def test_strict_startup_fails_before_listener_is_ready(
    server_settings: Settings, tmp_path: Path
) -> None:
    settings = server_settings.model_copy(
        update={"data_dir": tmp_path / "unstarted", "oauth_issuer": None}
    )
    app = create_app(settings)
    assert not await asyncio.to_thread(settings.data_dir.exists)
    with pytest.raises(ConfigurationError):
        async with running(app):
            raise AssertionError("Invalid startup unexpectedly succeeded")
    assert not await asyncio.to_thread(settings.data_dir.exists)
    services: object = app.state.services
    assert isinstance(services, Services) and not services.ready


@pytest.mark.asyncio
async def test_unexpected_handler_error_is_scrubbed(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fail(principal: Principal, document_id: UUID) -> AuditResult:
        raise RuntimeError("sensitive-code-7391")

    monkeypatch.setattr(harness.services.workflow, "audit_document", fail)
    async with harness.http() as http:
        response = await rpc(
            http,
            params={
                "name": "audit_invoice",
                "arguments": {"document_id": str(harness.audit.document_id)},
            },
        )
    assert field_at(json_object(response.content), "error", "code") == -32603
    assert (
        b"sensitive-code-7391" not in response.content and "sensitive-code-7391" not in caplog.text
    )


@pytest.mark.asyncio
async def test_module_import_and_factory_have_no_runtime_io(tmp_path: Path) -> None:
    script = """
from pathlib import Path
import sys
from pytest_socket import disable_socket
disable_socket(allow_unix_socket=True)
from bhashadesk.app import Services, create_app
from bhashadesk.settings import Settings
directory = Path(sys.argv[1])
app = create_app(Settings(data_dir=directory))
assert not directory.exists()
assert isinstance(app.state.services, Services)
assert not app.state.services.ready and not app.state.services.ocr._initialized
"""
    result = await asyncio.to_thread(
        subprocess.run,
        (sys.executable, "-I", "-c", script, str(tmp_path / "uncreated")),
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert result.stdout == ""


@pytest.mark.parametrize(
    "body",
    [
        b"{",
        b"[]",
        b'{"jsonrpc":"2.0","id":1,"result":{"debugPreviewCode":"7391"}}',
        b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"a":1,"a":2}}',
    ],
)
@pytest.mark.asyncio
async def test_malformed_envelopes_are_safe(harness: Harness, body: bytes) -> None:
    async with harness.http() as http:
        response = await http.post(
            "/mcp",
            content=body,
            headers={
                "Content-Type": "application/json",
                "MCP-Protocol-Version": PROTOCOL,
                "Mcp-Method": "ping",
            },
        )
    assert response.status_code == 400
    assert_no_secrets(json.loads(response.content), ("7391",))
    assert business_counts(harness.services) == (0, 0)


@pytest.mark.asyncio
async def test_approval_between_status_read_and_challenge_returns_completion(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = harness.services.approvals.request_state_for

    async def approve_first(principal: Principal, ticket_id: UUID) -> SecretStr:
        await human(harness.services)
        return await original(principal, ticket_id)

    monkeypatch.setattr(harness.services.approvals, "request_state_for", approve_first)
    async with harness.http() as http:
        response = await rpc(
            http, params={"name": "submit_invoice", "arguments": harness.arguments()}
        )
    result = result_body(response)
    assert field_at(result, "structuredContent", "ticket", "status") == "APPROVED"
    assert result["resultType"] == "complete" and business_counts(harness.services) == (1, 1)


@pytest.mark.asyncio
async def test_content_type_is_rejected_without_logging_header_payload(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    async with harness.http() as http:
        response = await rpc(
            http, "server/discover", headers={"Content-Type": "sensitive-code-7391"}
        )
    assert response.status_code == 415
    assert (
        b"sensitive-code-7391" not in response.content and "sensitive-code-7391" not in caplog.text
    )
