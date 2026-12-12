"""FastAPI composition with explicit startup and a bounded MCP trust boundary."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import FastAPI, HTTPException
from mcp.types import (
    HEADER_MISMATCH,
    INVALID_PARAMS,
    PARSE_ERROR,
    UNSUPPORTED_PROTOCOL_VERSION,
    CallToolRequestParams,
    ErrorData,
    JSONRPCError,
    JSONRPCRequest,
)
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from bhashadesk.api import register_api
from bhashadesk.approvals import ApprovalService
from bhashadesk.asr import AsrService
from bhashadesk.auth import AccessTokenVerifier, require_mcp_principal
from bhashadesk.cimd import json_object
from bhashadesk.errors import AuthorizationError, ConfigurationError, DomainError
from bhashadesk.mcp_gateway import MAX_REQUEST_BYTES, PROTOCOL, READ, WRITE, create_mcp_gateway
from bhashadesk.metadata import protected_resource_metadata
from bhashadesk.models import ApiError, AuditRecord, Principal
from bhashadesk.ocr import OcrEngine
from bhashadesk.operator_auth import OperatorAuth
from bhashadesk.providers import _GEMINI_RUNTIME, _GROQ_RUNTIME
from bhashadesk.settings import Settings, validate_server_settings
from bhashadesk.store import Store
from bhashadesk.telemetry import bind_trace, emit_event, parse_traceparent
from bhashadesk.workflow import WorkflowService


@dataclass
class Services:
    settings: Settings
    store: Store
    ocr: OcrEngine
    auth: AccessTokenVerifier
    operators: OperatorAuth
    approvals: ApprovalService
    workflow: WorkflowService
    asr: AsrService
    ready: bool = False

    @classmethod
    def compose(cls, settings: Settings) -> Services:
        store, ocr = Store(settings.data_dir / "bhashadesk.sqlite3"), OcrEngine(settings)
        return cls(
            settings,
            store,
            ocr,
            AccessTokenVerifier(settings),
            OperatorAuth(store, settings),
            ApprovalService(store, settings),
            WorkflowService(store, settings, ocr=ocr),
            AsrService(settings),
        )

    async def start(self) -> None:
        await asyncio.to_thread(validate_server_settings, self.settings)
        await asyncio.to_thread(self.store.initialize)
        await asyncio.to_thread(self.ocr.warmup)

    async def aclose(self) -> None:
        self.ready = False
        # Native workers retain ownership of their per-call client/file contexts.
        tasks = (*self.ocr._tasks, *_GEMINI_RUNTIME._tasks, *_GROQ_RUNTIME._tasks, *self.asr._tasks)
        if tasks:
            await asyncio.gather(*(asyncio.shield(task) for task in tasks), return_exceptions=True)
        await asyncio.to_thread(self.ocr._models.clear)

    def check_storage(self) -> None:
        with self.store.connection() as connection:
            row = connection.execute("SELECT version FROM schema_migrations").fetchone()
            if row is None or row[0] != 1:
                raise ConfigurationError("Durable schema is unavailable.")

    def principal_for(self, request: Request, scopes: frozenset[str]) -> Principal:
        principal: object = getattr(request.state, "mcp_principal", None)
        if not isinstance(principal, Principal) or not scopes.issubset(principal.scopes):
            raise AuthorizationError()
        return principal

    async def audit_for(self, principal: Principal, audit_id: UUID) -> AuditRecord:
        record = await asyncio.to_thread(self.store.get_audit, principal.workspace_id, audit_id)
        if (record.subject, record.client_id) != (principal.subject, principal.client_id):
            raise AuthorizationError()
        return record


def _error_status(error: DomainError) -> int:
    if error.code == "NOT_AUTHORIZED":
        return 403
    if error.code == "CONFLICT":
        return 409
    if error.code == "TICKET_EXPIRED":
        return 410
    if error.code == "TICKET_LOCKED":
        return 423
    if error.code in {"RATE_LIMITED", "OCR_BUSY", "METADATA_BUSY", "STORAGE_BUSY"}:
        return 429
    if error.retryable or error.code in {"STORAGE_UNHEALTHY", "CONFIGURATION_INVALID"}:
        return 503
    return 422


def _http_error(
    status: int,
    code: str,
    message: str,
    trace_id: str,
    *,
    retryable: bool = False,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    error = ApiError(code=code, message=message, trace_id=trace_id, retryable=retryable)
    return JSONResponse(
        {"error": error.model_dump(mode="json")}, status_code=status, headers=headers
    )


def _rpc_error(
    status: int,
    code: int,
    message: str,
    request_id: str | int | None = None,
    data: dict[str, object] | None = None,
) -> JSONResponse:
    error = JSONRPCError(
        jsonrpc="2.0", id=request_id, error=ErrorData(code=code, message=message, data=data)
    )
    payload = error.model_dump(mode="json", by_alias=True, exclude_none=True)
    if request_id is None:
        payload["id"] = None
    return JSONResponse(payload, status_code=status)


class GatewayBoundary:
    def __init__(self, app: ASGIApp, services: Services) -> None:
        self.app, self.services = app, services

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        trace = parse_traceparent(request.headers.get("traceparent"))
        scope.setdefault("state", {})["trace_id"] = trace.trace_id
        status = 500
        started = False

        async def traced_send(message: Message) -> None:
            nonlocal status, started
            if message["type"] == "http.response.start":
                status = message["status"]
                started = True
                message["headers"] = [
                    *message.get("headers", []),
                    (b"traceparent", trace.traceparent.encode()),
                    (b"x-trace-id", trace.trace_id.encode()),
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                ]
                origins = request.headers.getlist("origin")
                if len(origins) == 1 and origins[0] in self.services.settings.allowed_origins:
                    message["headers"].extend(
                        [
                            (b"access-control-allow-origin", origins[0].encode()),
                            (b"vary", b"Origin"),
                        ]
                    )
            await send(message)

        with bind_trace(trace):
            try:
                response, body = await self._prepare(request)
                if response is not None:
                    await response(scope, receive, traced_send)
                    return
                if body is None:
                    await self.app(scope, receive, traced_send)
                    return
                sent = False

                async def replay_body() -> Message:
                    nonlocal sent
                    if not sent:
                        sent = True
                        return {"type": "http.request", "body": body, "more_body": False}
                    return await receive()

                await self.app(scope, replay_body, traced_send)
            except HTTPException as error:
                response = _http_error(
                    error.status_code,
                    "INVALID_ACCESS_TOKEN" if error.status_code == 401 else "NOT_AUTHORIZED",
                    "A valid resource access token is required."
                    if error.status_code == 401
                    else "This operation is not authorized.",
                    trace.trace_id,
                    headers=dict(error.headers or {}),
                )
                await response(scope, receive, traced_send)
            except DomainError as error:
                await _http_error(
                    _error_status(error),
                    error.code,
                    error.safe_message,
                    trace.trace_id,
                    retryable=error.retryable,
                )(scope, receive, traced_send)
            except (ClientDisconnect, TimeoutError):
                await _http_error(
                    400,
                    "REQUEST_INCOMPLETE",
                    "Request body was not received in time.",
                    trace.trace_id,
                )(scope, receive, traced_send)
            except Exception:
                if started:
                    raise RuntimeError("Response delivery failed.") from None
                await _http_error(500, "INTERNAL_ERROR", "Internal server error.", trace.trace_id)(
                    scope, receive, traced_send
                )
            finally:
                await asyncio.to_thread(
                    emit_event, "request.completed", {"status": "ok" if status < 400 else "error"}
                )

    async def _prepare(self, request: Request) -> tuple[Response | None, bytes | None]:
        settings = self.services.settings
        hosts, origins = request.headers.getlist("host"), request.headers.getlist("origin")
        if (
            not settings.public_base_url
            or len(hosts) != 1
            or hosts[0] != urlsplit(settings.public_base_url).netloc
            or len(origins) > 1
            or (origins and origins[0] not in settings.allowed_origins)
        ):
            raise HTTPException(403)
        if request.url.path != "/mcp":
            return None, None
        if not self.services.ready:
            return _http_error(
                503,
                "DEPENDENCY_UNAVAILABLE",
                "Service is not ready.",
                request.state.trace_id,
                retryable=True,
            ), None
        principal = await require_mcp_principal(request, READ)
        request.state.mcp_principal = principal
        if request.method != "POST":
            return Response(status_code=405, headers={"Allow": "POST"}), None
        versions = request.headers.getlist("mcp-protocol-version")
        if len(versions) != 1:
            return _rpc_error(
                400,
                HEADER_MISMATCH if versions else INVALID_PARAMS,
                "One protocol version header is required.",
            ), None
        if versions[0] != PROTOCOL:
            return _rpc_error(
                400,
                UNSUPPORTED_PROTOCOL_VERSION,
                "Unsupported protocol version.",
                data={"supported": [PROTOCOL]},
            ), None
        media = request.headers.getlist("content-type")
        if len(media) != 1 or media[0].split(";", 1)[0].strip().lower() != "application/json":
            return _http_error(
                415, "UNSUPPORTED_MEDIA_TYPE", "MCP requires JSON content.", request.state.trace_id
            ), None
        lengths = request.headers.getlist("content-length")
        if len(lengths) > 1 or (lengths and (not lengths[0].isascii() or not lengths[0].isdigit())):
            return _rpc_error(400, INVALID_PARAMS, "Invalid content length."), None
        if lengths and (len(lengths[0]) > 10 or int(lengths[0]) > MAX_REQUEST_BYTES):
            return _http_error(
                413,
                "REQUEST_TOO_LARGE",
                "MCP request exceeds the body limit.",
                request.state.trace_id,
            ), None
        buffer = bytearray()
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(buffer) + len(chunk) > MAX_REQUEST_BYTES:
                    return _http_error(
                        413,
                        "REQUEST_TOO_LARGE",
                        "MCP request exceeds the body limit.",
                        request.state.trace_id,
                    ), None
                buffer.extend(chunk)
        body = bytes(buffer)
        try:
            value = json_object(body)
        except DomainError:
            return _rpc_error(400, PARSE_ERROR, "Parse error."), None
        try:
            rpc = JSONRPCRequest.model_validate(value)
            if rpc.method == "tools/call":
                params = CallToolRequestParams.model_validate(rpc.params)
                if params.name == "submit_invoice" and not WRITE.issubset(principal.scopes):
                    raise HTTPException(403)
        except ValidationError:
            return _rpc_error(400, INVALID_PARAMS, "Invalid request parameters."), None
        return None, body


def create_app(settings: Settings) -> FastAPI:
    services = Services.compose(settings)
    gateway = create_mcp_gateway(services)
    if not isinstance(gateway, Starlette):
        raise ConfigurationError("SDK HTTP composition is unavailable.")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            await services.start()
            async with gateway.router.lifespan_context(gateway):
                services.ready = True
                yield
        finally:
            await services.aclose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.services, app.state.auth = services, services.auth
    register_api(app, services)
    app.add_middleware(GatewayBoundary, services=services)

    @app.get("/.well-known/oauth-protected-resource")
    @app.get("/.well-known/oauth-protected-resource/mcp")
    async def metadata() -> JSONResponse:
        return JSONResponse(protected_resource_metadata(settings).model_dump(mode="json"))

    @app.get("/health/live")
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready() -> JSONResponse:
        healthy = services.ready
        if healthy:
            try:
                await asyncio.to_thread(services.check_storage)
                await asyncio.to_thread(services.ocr.warmup)
            except DomainError:
                healthy = False
        return JSONResponse(
            {"status": "ok" if healthy else "unavailable"}, status_code=200 if healthy else 503
        )

    app.mount("/", gateway)
    return app
