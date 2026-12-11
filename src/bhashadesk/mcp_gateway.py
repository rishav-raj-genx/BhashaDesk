"""Official stateless MCP transport; durable decisions remain in domain services."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from mcp.server import Server, ServerRequestContext
from mcp.server.context import CallNext, HandlerResult
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from mcp.types import (
    CLIENT_CAPABILITIES_META_KEY,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    MISSING_REQUIRED_CLIENT_CAPABILITY,
    UNSUPPORTED_PROTOCOL_VERSION,
    CallToolRequestParams,
    CallToolResult,
    ClientCapabilities,
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.requests import Request
from starlette.types import ASGIApp

from bhashadesk import __version__
from bhashadesk.errors import AuthorizationError, ConflictError, DomainError
from bhashadesk.models import ApiError, AuditResult, ResumeResult, TicketPublic, TicketStatus
from bhashadesk.telemetry import parse_traceparent

if TYPE_CHECKING:
    from bhashadesk.app import Services

PROTOCOL = "2026-07-28"
MAX_REQUEST_BYTES = 65_536
READ = frozenset({"mcp:read"})
WRITE = frozenset({"mcp:read", "mcp:write"})
UuidString = Annotated[
    str,
    Field(min_length=36, max_length=36, pattern=r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$"),
]


class DocumentArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    document_id: UuidString


class SubmitArguments(DocumentArguments):
    audit_id: UuidString
    idempotency_key: Annotated[
        str, Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9._:-]+$")
    ]


class StatusArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    ticket_id: UuidString


class _Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    completed: bool


def _complete(value: BaseModel) -> CallToolResult:
    data: object = json.loads(value.model_dump_json())
    return CallToolResult(
        content=[TextContent(type="text", text="Invoice operation completed.")],
        structured_content=data,
        result_type="complete",
    )


def _request(ctx: ServerRequestContext[None, object]) -> Request:
    if not isinstance(ctx.request, Request):
        raise MCPError(INTERNAL_ERROR, "Authenticated HTTP context is unavailable.")
    return ctx.request


def _catalog() -> list[Tool]:
    return [
        Tool(
            name="audit_invoice",
            description="Audit an authorized stored invoice document.",
            input_schema=DocumentArguments.model_json_schema(),
            output_schema=AuditResult.model_json_schema(),
        ),
        Tool(
            name="submit_invoice",
            description="Submit a passing audit for approval in the operator console.",
            input_schema=SubmitArguments.model_json_schema(),
            output_schema=ResumeResult.model_json_schema(),
        ),
        Tool(
            name="get_approval_status",
            description="Read the public status of an owned approval ticket.",
            input_schema=StatusArguments.model_json_schema(),
            output_schema=TicketPublic.model_json_schema(),
        ),
    ]


def _require_form(ctx: ServerRequestContext[None, object]) -> None:
    if ctx.protocol_version != PROTOCOL:
        raise MCPError(
            UNSUPPORTED_PROTOCOL_VERSION, "Unsupported protocol version.", {"supported": [PROTOCOL]}
        )
    try:
        raw: object = ctx.meta.get(CLIENT_CAPABILITIES_META_KEY) if ctx.meta else None
        capabilities = ClientCapabilities.model_validate(raw)
    except ValidationError:
        capabilities = ClientCapabilities()
    if capabilities.elicitation is None or capabilities.elicitation.form is None:
        raise MCPError(
            MISSING_REQUIRED_CLIENT_CAPABILITY,
            "Form elicitation capability is required.",
            {"requiredCapabilities": {"elicitation": {"form": {}}}},
        )


def create_mcp_gateway(services: Services) -> ASGIApp:
    @asynccontextmanager
    async def lifespan(_server: Server[None]) -> AsyncIterator[None]:
        yield None

    async def list_tools(
        ctx: ServerRequestContext[None, object],
        params: PaginatedRequestParams | None,
    ) -> ListToolsResult:
        services.principal_for(_request(ctx), READ)
        return ListToolsResult(tools=_catalog())

    async def call_tool(
        ctx: ServerRequestContext[None, object],
        params: CallToolRequestParams,
    ) -> CallToolResult | InputRequiredResult:
        request = _request(ctx)
        principal = services.principal_for(
            request, WRITE if params.name == "submit_invoice" else READ
        )
        try:
            if params.name == "audit_invoice":
                if params.request_state is not None or params.input_responses is not None:
                    raise MCPError(INVALID_PARAMS, "This tool does not accept input responses.")
                arguments = DocumentArguments.model_validate(params.arguments or {})
                return _complete(
                    await services.workflow.audit_document(principal, UUID(arguments.document_id))
                )
            if params.name == "get_approval_status":
                if params.request_state is not None or params.input_responses is not None:
                    raise MCPError(INVALID_PARAMS, "This tool does not accept input responses.")
                status_args = StatusArguments.model_validate(params.arguments or {})
                result = await services.approvals.get_ticket_result(
                    principal, UUID(status_args.ticket_id)
                )
                return _complete(result.ticket)
            if params.name != "submit_invoice":
                raise MCPError(INVALID_PARAMS, "Unknown tool.")
            _require_form(ctx)
            submit = SubmitArguments.model_validate(params.arguments or {})
            if params.request_state is not None:
                if len(params.request_state) != 64:
                    raise ConflictError()
                result = await services.approvals.resume_ticket(principal, params.request_state)
                if (
                    str(result.ticket.document_id),
                    str(result.ticket.audit_id),
                    result.idempotency_key,
                ) != (submit.document_id, submit.audit_id, submit.idempotency_key):
                    raise ConflictError()
                responses = params.input_responses
                answer = responses.get("approval") if responses else None
                if not isinstance(answer, ElicitResult) or set(responses or {}) != {"approval"}:
                    raise MCPError(INVALID_PARAMS, "A matching elicitation response is required.")
                if answer.action in {"decline", "cancel"}:
                    result = await services.approvals.decline_ticket(
                        principal, params.request_state
                    )
                elif answer.content is None:
                    raise MCPError(INVALID_PARAMS, "A completion confirmation is required.")
                else:
                    _Confirmation.model_validate(answer.content)
            else:
                if params.input_responses is not None:
                    raise MCPError(
                        INVALID_PARAMS, "A request state is required for input responses."
                    )
                # Check both IDs before issuance so a mismatched document cannot mint a ticket.
                record = await services.audit_for(principal, UUID(submit.audit_id))
                if str(record.audit.document_id) != submit.document_id:
                    raise ConflictError()
                ticket = await services.approvals.create_ticket(
                    principal, UUID(submit.audit_id), submit.idempotency_key
                )
                result = await services.approvals.get_ticket_result(principal, ticket.ticket_id)
            if result.ticket.status != TicketStatus.PENDING:
                return _complete(result)
            try:
                state = await services.approvals.request_state_for(
                    principal, result.ticket.ticket_id
                )
            except DomainError as error:
                if error.code != "STATE_NOT_AVAILABLE":
                    raise
                terminal = await services.approvals.get_ticket_result(
                    principal, result.ticket.ticket_id
                )
                if terminal.ticket.status == TicketStatus.PENDING:
                    raise ConflictError() from None
                return _complete(terminal)
            return InputRequiredResult(
                input_requests={
                    "approval": ElicitRequest(
                        params=ElicitRequestFormParams(
                            message=(
                                f"Visit {services.settings.console_base_url} and complete "
                                "the manual approval there. Then confirm completion here."
                            ),
                            requested_schema=_Confirmation.model_json_schema(),
                        )
                    )
                },
                request_state=state.get_secret_value(),
            )
        except ValidationError:
            raise MCPError(
                INVALID_PARAMS, "Tool arguments or input responses are invalid."
            ) from None
        except DomainError as error:
            trace_id = getattr(request.state, "trace_id", parse_traceparent(None).trace_id)
            public = ApiError(
                code=error.code,
                message=error.safe_message,
                retryable=error.retryable,
                trace_id=trace_id,
            )
            return CallToolResult(
                content=[TextContent(type="text", text=error.safe_message)],
                structured_content={"error": public.model_dump(mode="json")},
                is_error=True,
                result_type="complete",
            )

    server: Server[None] = Server(
        "BhashaDesk",
        version=__version__,
        lifespan=lifespan,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )

    async def method_boundary(
        ctx: ServerRequestContext[None, object], call_next: CallNext
    ) -> HandlerResult:
        if ctx.protocol_version != PROTOCOL:
            raise MCPError(
                UNSUPPORTED_PROTOCOL_VERSION,
                "Unsupported protocol version.",
                {"supported": [PROTOCOL]},
            )
        if ctx.method not in {"server/discover", "tools/list", "tools/call"}:
            raise MCPError(METHOD_NOT_FOUND, "Method not found.")
        try:
            return await call_next(ctx)
        except MCPError:
            raise
        except ValidationError:
            raise MCPError(INVALID_PARAMS, "Invalid request parameters.") from None
        except AuthorizationError:
            raise MCPError(INVALID_PARAMS, "This operation is not authorized.") from None
        except Exception:
            raise MCPError(INTERNAL_ERROR, "Internal server error.") from None

    server.middleware.insert(0, method_boundary)
    # The outer application enforces exact Host/Origin without SDK payload logging.
    return server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        max_request_body_size=MAX_REQUEST_BYTES,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
