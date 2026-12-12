"""Operator-only REST routes over the shared durable workflow services."""

from __future__ import annotations

import asyncio
import hashlib
import re
from datetime import UTC, datetime
from time import time
from typing import TYPE_CHECKING, Annotated, Literal
from urllib.parse import quote, urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, SecretStr, field_validator
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from bhashadesk.asr import (
    Transcribed,
    TranscriptInput,
    TranscriptResult,
    VoiceSuggestion,
    receive_audio,
    suggest,
)
from bhashadesk.auth import AuthenticationError
from bhashadesk.demo import DemoRun, DemoService
from bhashadesk.errors import AuthorizationError, DomainError
from bhashadesk.metadata import bearer_challenge
from bhashadesk.models import (
    ApiError,
    ApprovalResult,
    AuditResult,
    DocumentRecord,
    DomainModel,
    InvoiceCorrection,
    LedgerEntry,
    OperatorPrincipal,
    Principal,
    Sha256,
    Text,
    TicketPublic,
    TicketStatus,
    UtcTimestamp,
)
from bhashadesk.operator_auth import consume_rate, require_operator
from bhashadesk.store import _integer, _text
from bhashadesk.uploads import (
    MAX_MULTIPART,
    document_part,
    failure,
    operator_actor,
    read_document,
    receive_document,
)

if TYPE_CHECKING:
    from bhashadesk.app import Services


class DemoStartInput(DomainModel):
    """The bundled four-receipt run accepts no caller-controlled paths or overrides."""


class ErrorDetail(ApiError):
    remaining_attempts: Annotated[int, Field(ge=0, le=3)] | None = None


class ErrorResponse(DomainModel):
    error: ErrorDetail


class LoginInput(DomainModel):
    username: Annotated[str, Field(min_length=1, max_length=128)]
    password: SecretStr = Field(min_length=1, max_length=1024, repr=False)


class LoginResponse(DomainModel):
    token: str = Field(repr=False)
    token_type: Literal["Bearer"] = "Bearer"
    expires_at: UtcTimestamp
    operator: OperatorPrincipal


class OperationResponse(DomainModel):
    status: Literal["ok"] = "ok"


class DocumentResponse(DomainModel):
    document_id: UUID
    file_hash: Sha256
    filename: Text
    media_type: Literal["application/pdf", "image/png", "image/jpeg", "image/webp"]
    size_bytes: Annotated[int, Field(ge=1, le=10_000_000)]
    created_at: UtcTimestamp

    @classmethod
    def public(cls, record: DocumentRecord) -> DocumentResponse:
        return cls.model_validate(record.model_dump(include=set(cls.model_fields)))


class CorrectionInput(DomainModel):
    expected_revision: Annotated[int, Field(strict=True, ge=1)]
    fields: InvoiceCorrection


class ApproveInput(DomainModel):
    code: SecretStr = Field(repr=False)
    confirmed: Literal[True]

    @field_validator("code")
    @classmethod
    def four_digits(cls, value: SecretStr) -> SecretStr:
        if re.fullmatch(r"[0-9]{4}", value.get_secret_value()) is None:
            raise ValueError("Four ASCII digits are required")
        return value

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_confirmation(cls, value: object) -> object:
        if value is not True:
            raise ValueError("Explicit confirmation is required")
        return value


class PendingTicket(TicketPublic):
    code: str = Field(repr=False, pattern=r"^[0-9]{4}$")
    idempotency_key: str


class PendingResponse(DomainModel):
    tickets: list[PendingTicket]


class LedgerPage(DomainModel):
    entries: list[LedgerEntry]
    next_cursor: UUID | None


ERROR_STATUSES = (400, 401, 403, 404, 409, 410, 413, 415, 422, 423, 429, 500, 503)
_bearer = HTTPBearer(auto_error=False, scheme_name="OperatorSession")
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]


def error_response(
    request: Request,
    status: int,
    code: str,
    message: str,
    *,
    retryable: bool = False,
    remaining: int | None = None,
) -> JSONResponse:
    value = ErrorResponse(
        error=ErrorDetail(
            code=code,
            message=message,
            trace_id=request.state.trace_id,
            retryable=retryable,
            remaining_attempts=remaining,
        )
    )
    return JSONResponse(value.model_dump(mode="json", exclude_none=True), status_code=status)


def error_status(error: DomainError) -> int:
    if error.code in {"DOCUMENT_NOT_FOUND", "TICKET_NOT_FOUND", "DEMO_NOT_FOUND"}:
        return 404
    if error.code in {"INVALID_OPERATOR_SESSION", "OPERATOR_LOGIN_FAILED"}:
        return 401
    if error.code == "NOT_AUTHORIZED":
        return 403
    if error.code in {"CONFLICT", "STATE_NOT_AVAILABLE", "TICKET_INVALIDATED", "TICKET_REJECTED"}:
        return 409
    if error.code == "TICKET_EXPIRED":
        return 410
    if error.code == "TICKET_LOCKED":
        return 423
    if error.code in {"UPLOAD_TOO_LARGE", "REQUEST_TOO_LARGE"}:
        return 413
    if error.code == "UNSUPPORTED_MEDIA_TYPE":
        return 415
    if error.code in {"RATE_LIMITED", "OCR_BUSY", "METADATA_BUSY", "STORAGE_BUSY"}:
        return 429
    if error.retryable or error.code in {"STORAGE_UNHEALTHY", "CONFIGURATION_INVALID"}:
        return 503
    return 422


def services_for(request: Request) -> Services:
    from bhashadesk.app import Services

    services: object = getattr(request.state, "selected_services", request.app.state.services)
    if not isinstance(services, Services):
        raise failure("CONFIGURATION_INVALID", "HTTP services are unavailable.")
    return services


async def authenticate_operator(request: Request) -> OperatorPrincipal:
    services = services_for(request)
    headers = request.headers.getlist("authorization")
    if len(headers) != 1 or re.fullmatch(r"Bearer [0-9a-f]{64}", headers[0]) is None:
        raise failure("INVALID_OPERATOR_SESSION", "A valid operator session is required.")
    try:
        operator = await services.operators.authenticate(headers[0][7:])
    except AuthorizationError:
        raise failure("INVALID_OPERATOR_SESSION", "A valid operator session is required.") from None
    values = request.headers.getlist("x-demo-run")
    if values:
        from bhashadesk.demo import DemoService

        if len(values) != 1:
            raise failure("DEMO_NOT_FOUND", "The demo run is not available.")
        try:
            run_id = UUID(values[0])
        except ValueError:
            raise failure("DEMO_NOT_FOUND", "The demo run is not available.") from None
        request.state.selected_services = await asyncio.to_thread(
            DemoService(services.store, services.settings).context, operator, run_id
        )
    return operator


async def operator_dependency(
    request: Request,
    _credentials: Credentials,
    _demo_run: Annotated[
        str | None,
        Header(
            alias="X-Demo-Run",
            description="Optional demo UUID bound to the operator session and expiry.",
        ),
    ] = None,
) -> OperatorPrincipal:
    operator = await authenticate_operator(request)
    if request.url.path.endswith(("/approve", "/reject")):
        await rate(services_for(request), operator, "http-approve", 10)
    return operator


Operator = Annotated[OperatorPrincipal, Depends(operator_dependency)]


def idempotency_key(
    request: Request,
    key: Annotated[
        str,
        Header(
            alias="Idempotency-Key", min_length=16, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$"
        ),
    ],
) -> str:
    values = request.headers.getlist("idempotency-key")
    if len(values) != 1 or re.fullmatch(r"[A-Za-z0-9._:-]{16,128}", values[0]) is None:
        raise failure("INVALID_IDEMPOTENCY_KEY", "Supply one 16-128 character Idempotency-Key.")
    return key


Idempotency = Annotated[str, Depends(idempotency_key)]


def _rate(services: Services, operator: OperatorPrincipal, action: str, limit: int) -> bool:
    with services.store.transaction() as connection:
        now = int(time())
        require_operator(connection, operator, now)
        return consume_rate(
            connection, operator.workspace_id, str(operator.session_id), action, now, 60, limit
        )


async def rate(services: Services, operator: OperatorPrincipal, action: str, limit: int) -> None:
    if not await asyncio.to_thread(_rate, services, operator, action, limit):
        raise DomainError("RATE_LIMITED", "Request limit reached; retry later.", True)


def _login_rate(services: Services, peer: str) -> bool:
    with services.store.transaction() as connection:
        return consume_rate(
            connection,
            UUID(int=0),
            hashlib.sha256(peer.encode()).hexdigest(),
            "http-login",
            int(time()),
            60,
            10,
        )


def _http_ticket_key(ticket_id: UUID, original: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9._:-]{16,128}", original):
        return original
    return "approval:" + hashlib.sha256(f"{ticket_id}:{original}".encode()).hexdigest()


def _visible_ticket(services: Services, operator: OperatorPrincipal, ticket_id: UUID) -> str:
    with services.store.connection() as connection:
        require_operator(connection, operator, int(time()))
        row = connection.execute(
            "SELECT idempotency_key FROM approval_tickets WHERE workspace_id=? AND ticket_id=?",
            (str(operator.workspace_id), str(ticket_id)),
        ).fetchone()
        if row is None:
            raise failure("TICKET_NOT_FOUND", "The ticket is not available.")
        return _text(row, "idempotency_key")


def _ledger_page(
    services: Services,
    operator: OperatorPrincipal,
    cursor: UUID | None,
    limit: int,
) -> LedgerPage:
    with services.store.connection() as connection:
        require_operator(connection, operator, int(time()))
        rows = connection.execute(
            "SELECT * FROM ledger_entries WHERE workspace_id=? AND ledger_id<? "
            "ORDER BY ledger_id DESC LIMIT ?",
            (str(operator.workspace_id), str(cursor) if cursor else "z", limit + 1),
        ).fetchall()
        entries: list[LedgerEntry] = []
        for row in rows[:limit]:
            record = services.store.get_audit(operator.workspace_id, UUID(_text(row, "audit_id")))
            if record.audit.invoice is None:
                raise failure("STORAGE_UNHEALTHY", "Ledger snapshot is unavailable.")
            entries.append(
                LedgerEntry(
                    ledger_id=UUID(_text(row, "ledger_id")),
                    workspace_id=operator.workspace_id,
                    ticket_id=UUID(_text(row, "ticket_id")),
                    audit_id=UUID(_text(row, "audit_id")),
                    subject=_text(row, "subject"),
                    client_id=_text(row, "client_id"),
                    idempotency_key=_text(row, "idempotency_key"),
                    invoice=record.audit.invoice,
                    created_at=datetime.fromtimestamp(_integer(row, "created_at"), UTC),
                )
            )
        return LedgerPage(
            entries=entries, next_cursor=entries[-1].ledger_id if len(rows) > limit else None
        )


class ApiBoundary:
    def __init__(self, app: ASGIApp, services: Services) -> None:
        self.app, self.services = app, services

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        try:
            settings = self.services.settings
            if not self.services.ready:
                raise DomainError("DEPENDENCY_UNAVAILABLE", "Service is not ready.", True)
            hosts = request.headers.getlist("host")
            origins = request.headers.getlist("origin")
            if (
                len(hosts) != 1
                or len(origins) > 1
                or urlsplit(settings.public_base_url or "").hostname not in settings.allowed_hosts
                or (origins and origins[0] not in settings.allowed_origins)
            ):
                raise AuthorizationError()
            if request.method == "OPTIONS":
                allowed_headers = {
                    "authorization",
                    "content-type",
                    "idempotency-key",
                    "x-demo-run",
                    "traceparent",
                }
                asked = {
                    part.strip().lower()
                    for part in request.headers.get("access-control-request-headers", "").split(",")
                    if part.strip()
                }
                if (
                    not origins
                    or not asked.issubset(allowed_headers)
                    or request.headers.get("access-control-request-method")
                    not in {"GET", "POST", "PATCH"}
                ):
                    raise AuthorizationError()
                await Response(
                    status_code=204,
                    headers={
                        "Access-Control-Allow-Methods": "GET, POST, PATCH",
                        "Access-Control-Allow-Headers": ", ".join(sorted(allowed_headers)),
                        "Access-Control-Max-Age": "600",
                    },
                )(scope, receive, send)
                return
            multipart_route = request.url.path in {"/api/v1/documents", "/api/v1/voice/audio"}
            limit = (
                MAX_MULTIPART
                if multipart_route
                else 65_536
                if request.url.path == "/api/v1/voice/transcripts"
                else 32_768
            )
            lengths = request.headers.getlist("content-length")
            if len(lengths) > 1 or (
                lengths
                and (not lengths[0].isascii() or not lengths[0].isdigit() or len(lengths[0]) > 10)
            ):
                raise failure("INVALID_REQUEST", "Invalid Content-Length.")
            if lengths and int(lengths[0]) > limit:
                raise failure("REQUEST_TOO_LARGE", "Request exceeds the allowed byte limit.")
            if request.url.path.rstrip("/") == "/api/v1/operator/login" and request.query_params:
                raise failure("INVALID_REQUEST", "Login requires only a JSON body.")
            if request.url.path == "/api/v1/operator/login":
                peer = request.client.host if request.client else "unknown"
                if not await asyncio.to_thread(_login_rate, self.services, peer):
                    raise DomainError("RATE_LIMITED", "Login limit reached; retry later.", True)
            if request.method in {"POST", "PATCH"} and (
                request.headers.get("content-type")
                or request.url.path.endswith(("/login", "/fields", "/approve"))
                or multipart_route
            ):
                types = request.headers.getlist("content-type")
                expected = "multipart/form-data" if multipart_route else "application/json"
                if len(types) != 1 or types[0].split(";", 1)[0].strip().lower() != expected:
                    raise failure(
                        "UNSUPPORTED_MEDIA_TYPE", "Use the endpoint's documented content type."
                    )
            consumed = 0

            async def counted() -> Message:
                nonlocal consumed
                async with asyncio.timeout(30):
                    message = await receive()
                if message["type"] == "http.request":
                    consumed += len(message.get("body", b""))
                    if consumed > limit:
                        raise failure(
                            "REQUEST_TOO_LARGE", "Request exceeds the allowed byte limit."
                        )
                return message

            if not multipart_route:
                body = bytearray()
                async with asyncio.timeout(30):
                    while True:
                        message = await counted()
                        if message["type"] == "http.disconnect":
                            raise failure("INVALID_REQUEST", "Request was disconnected.")
                        if message["type"] == "http.request":
                            body.extend(message.get("body", b""))
                            if not message.get("more_body", False):
                                break
                delivered = False

                async def replay() -> Message:
                    nonlocal delivered
                    if not delivered:
                        delivered = True
                        return {"type": "http.request", "body": bytes(body), "more_body": False}
                    return await receive()

                await self.app(scope, replay, send)
            else:
                await self.app(scope, counted, send)
        except DomainError as error:
            await error_response(
                request,
                error_status(error),
                error.code,
                error.safe_message,
                retryable=error.retryable,
            )(scope, receive, send)


_voice_bearer = HTTPBearer(
    auto_error=False,
    scheme_name="VoiceBearer",
    description="Operator session or resource access JWT with voice:submit scope.",
)


async def voice_principal(
    request: Request,
    _credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_voice_bearer)],
) -> Principal:
    services = services_for(request)
    headers = request.headers.getlist("authorization")
    if len(headers) != 1:
        raise StarletteHTTPException(
            401, headers={"WWW-Authenticate": bearer_challenge(services.settings)}
        )
    if re.fullmatch(r"Bearer [0-9a-f]{64}", headers[0]):
        return operator_actor(await authenticate_operator(request))
    if request.headers.getlist("x-demo-run"):
        raise failure("DEMO_NOT_FOUND", "The demo run is not available.")
    if not headers[0].startswith("Bearer "):
        raise StarletteHTTPException(
            401, headers={"WWW-Authenticate": bearer_challenge(services.settings)}
        )
    try:
        return await services.auth.verify_access_token(headers[0][7:], frozenset({"voice:submit"}))
    except AuthenticationError:
        raise StarletteHTTPException(
            401, headers={"WWW-Authenticate": bearer_challenge(services.settings)}
        ) from None


def register_api(app: FastAPI, services: Services) -> None:
    app.add_middleware(ApiBoundary, services=services)
    router = APIRouter(
        prefix="/api/v1", responses={status: {"model": ErrorResponse} for status in ERROR_STATUSES}
    )

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, error: DomainError) -> JSONResponse:
        return error_response(
            request, error_status(error), error.code, error.safe_message, retryable=error.retryable
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, _error: RequestValidationError) -> JSONResponse:
        return error_response(request, 422, "INVALID_REQUEST", "Request fields are invalid.")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        response = error_response(
            request, error.status_code, "HTTP_ERROR", "Request is unavailable."
        )
        response.headers.update(error.headers or {})
        return response

    @router.post("/operator/login", response_model=LoginResponse)
    async def login(request: Request, body: LoginInput) -> LoginResponse:
        if request.query_params or request.headers.getlist("x-demo-run"):
            raise failure("INVALID_REQUEST", "Login requires only a JSON body.")
        session = await services.operators.login(
            body.username, body.password, request.client.host if request.client else "unknown"
        )
        return LoginResponse(
            token=session.token.get_secret_value(),
            expires_at=session.expires_at,
            operator=session.principal,
        )

    @router.post("/operator/logout", response_model=OperationResponse)
    async def logout(request: Request, operator: Operator) -> OperationResponse:
        await services.operators.logout(request.headers["authorization"][7:])
        return OperationResponse()

    @router.get("/operator/me", response_model=OperatorPrincipal)
    async def me(operator: Operator) -> OperatorPrincipal:
        return operator

    @router.post(
        "/documents",
        response_model=DocumentResponse,
        status_code=201,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "required": ["file"],
                            "properties": {"file": {"type": "string", "format": "binary"}},
                            "additionalProperties": False,
                        }
                    }
                },
            }
        },
    )
    async def upload(request: Request, operator: Operator) -> DocumentResponse:
        services = services_for(request)
        await rate(services, operator, "http-upload", 10)
        part: UploadFile = await document_part(request)
        try:
            return DocumentResponse.public(await receive_document(part, operator, services))
        finally:
            await part.close()

    @router.get("/documents/{document_id}", response_model=DocumentResponse)
    async def document(request: Request, document_id: UUID, operator: Operator) -> DocumentResponse:
        services = services_for(request)
        record = await asyncio.to_thread(
            services.store.get_document, operator_actor(operator), document_id
        )
        return DocumentResponse.public(record)

    @router.get(
        "/documents/{document_id}/content",
        response_class=Response,
        responses={
            200: {
                "content": {
                    media: {"schema": {"type": "string", "format": "binary"}}
                    for media in ("application/pdf", "image/png", "image/jpeg", "image/webp")
                }
            }
        },
    )
    async def content(request: Request, document_id: UUID, operator: Operator) -> Response:
        services = services_for(request)
        record = await asyncio.to_thread(
            services.store.get_document, operator_actor(operator), document_id
        )
        data = await asyncio.to_thread(read_document, record, services)
        return Response(
            data,
            media_type=record.media_type,
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''"
                + quote(record.filename, safe=""),
            },
        )

    @router.post("/documents/{document_id}/audit", response_model=AuditResult)
    async def audit(request: Request, document_id: UUID, operator: Operator) -> AuditResult:
        services = services_for(request)
        return await services.workflow.audit_document(operator_actor(operator), document_id)

    @router.patch("/documents/{document_id}/fields", response_model=AuditResult)
    async def correct(
        request: Request, document_id: UUID, body: CorrectionInput, operator: Operator
    ) -> AuditResult:
        services = services_for(request)
        return await services.workflow.correct_fields(
            operator_actor(operator), document_id, body.fields, body.expected_revision
        )

    @router.post("/documents/{document_id}/submit", response_model=TicketPublic)
    async def submit(
        request: Request, document_id: UUID, operator: Operator, key: Idempotency
    ) -> TicketPublic:
        services = services_for(request)
        record = await asyncio.to_thread(
            services.store.latest_audit, operator_actor(operator), document_id
        )
        if record is None:
            raise failure("AUDIT_REQUIRED", "Audit the document before submitting.")
        return await services.approvals.create_ticket(
            operator_actor(operator), record.audit.audit_id, key
        )

    @router.get("/elicitations/pending", response_model=PendingResponse)
    async def pending(request: Request, operator: Operator) -> PendingResponse:
        services = services_for(request)
        await rate(services, operator, "http-pending", 60)
        tickets = await services.approvals.pending_for_operator(operator)
        return PendingResponse(
            tickets=[
                PendingTicket.model_validate(
                    ticket.model_dump()
                    | {
                        "code": ticket.code.get_secret_value(),
                        "idempotency_key": _http_ticket_key(
                            ticket.ticket_id, ticket.idempotency_key or ""
                        ),
                    }
                )
                for ticket in tickets
            ]
        )

    @router.post("/elicitations/{ticket_id}/approve", response_model=ApprovalResult)
    async def approve(
        ticket_id: UUID,
        body: ApproveInput,
        request: Request,
        operator: Operator,
        key: Idempotency,
    ) -> ApprovalResult | JSONResponse:
        services = services_for(request)
        original_key = await asyncio.to_thread(_visible_ticket, services, operator, ticket_id)
        if key != _http_ticket_key(ticket_id, original_key):
            raise failure("CONFLICT", "Idempotency-Key does not match the pending operation.")
        result = await services.approvals.approve_ticket(
            operator, ticket_id, body.code.get_secret_value(), body.confirmed, original_key
        )
        if result.status == TicketStatus.APPROVED:
            return result
        status, code, message = {
            TicketStatus.PENDING: (422, "WRONG_CODE", "Incorrect approval code."),
            TicketStatus.LOCKED: (423, "TICKET_LOCKED", "Approval ticket is locked."),
            TicketStatus.EXPIRED: (410, "TICKET_EXPIRED", "Approval ticket has expired."),
            TicketStatus.INVALIDATED: (
                409,
                "TICKET_INVALIDATED",
                "Approval ticket is no longer valid.",
            ),
            TicketStatus.REJECTED: (409, "TICKET_REJECTED", "Approval ticket was rejected."),
        }[result.status]
        return error_response(request, status, code, message, remaining=result.remaining_attempts)

    @router.post("/elicitations/{ticket_id}/reject", response_model=TicketPublic)
    async def reject(request: Request, ticket_id: UUID, operator: Operator) -> TicketPublic:
        services = services_for(request)
        await asyncio.to_thread(_visible_ticket, services, operator, ticket_id)
        result = await services.approvals.reject_ticket(operator, ticket_id)
        if result.status in {TicketStatus.APPROVED, TicketStatus.INVALIDATED}:
            raise failure("CONFLICT", "Ticket is no longer pending.")
        if result.status == TicketStatus.EXPIRED:
            raise failure("TICKET_EXPIRED", "Approval ticket has expired.")
        if result.status == TicketStatus.LOCKED:
            raise failure("TICKET_LOCKED", "Approval ticket is locked.")
        return result

    @router.get("/ledger", response_model=LedgerPage)
    async def ledger(
        request: Request,
        operator: Operator,
        cursor: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> LedgerPage:
        services = services_for(request)
        return await asyncio.to_thread(_ledger_page, services, operator, cursor, limit)

    @router.post("/voice/transcripts", response_model=VoiceSuggestion)
    async def transcript(
        request: Request,
        body: TranscriptInput,
        principal: Annotated[Principal, Depends(voice_principal)],
    ) -> VoiceSuggestion:
        services = services_for(request)
        if body.document_id is not None:
            await asyncio.to_thread(services.store.get_document, principal, body.document_id)
        return suggest(body)

    @router.post(
        "/voice/audio",
        response_model=TranscriptResult,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "required": ["file", "locale", "consent"],
                            "additionalProperties": False,
                            "properties": {
                                "file": {"type": "string", "format": "binary"},
                                "locale": {"type": "string", "enum": ["hi-IN", "en-IN"]},
                                "consent": {"type": "boolean"},
                            },
                        }
                    }
                },
            }
        },
    )
    async def audio(request: Request, operator: Operator) -> TranscriptResult:
        services = services_for(request)
        await rate(services, operator, "http-audio", 10)
        path, media, locale, consent = await receive_audio(request)
        result = await services.asr.transcribe_audio(path, media, consent)
        if isinstance(result, Transcribed):
            return result.model_copy(
                update={
                    "suggestion": suggest(
                        TranscriptInput(
                            text=result.text,
                            locale=locale,
                            source="groq",
                        )
                    )
                }
            )
        return result

    @router.post("/demo/runs", response_model=DemoRun)
    async def start_demo(
        request: Request, operator: Operator, body: DemoStartInput | None = None
    ) -> DemoRun:
        if request.headers.getlist("x-demo-run"):
            raise failure("CONFLICT", "Start a run from the main workspace.")
        return await asyncio.to_thread(
            DemoService(services.store, services.settings).start, operator
        )

    @router.get("/demo/runs/{run_id}", response_model=DemoRun)
    async def get_demo(run_id: UUID, operator: Operator) -> DemoRun:
        return await asyncio.to_thread(
            DemoService(services.store, services.settings).get, operator, run_id
        )

    app.include_router(router)
