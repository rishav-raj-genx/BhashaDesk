from __future__ import annotations

import asyncio
import builtins
import importlib
import json
import logging
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from importlib import metadata
from pathlib import Path
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr, TypeAdapter
from pydantic import ValidationError as PydanticValidationError

import bhashadesk
from bhashadesk import errors, models, telemetry
from bhashadesk.models import (
    ApiError,
    ApprovalInput,
    ApprovalResult,
    AuditIssue,
    AuditResult,
    AuditStatus,
    DocumentRecord,
    ExtractionMethod,
    FieldEvidence,
    Invoice,
    InvoiceCandidate,
    InvoiceField,
    IssueCode,
    LedgerEntry,
    Money,
    OcrLine,
    OcrResult,
    OperatorPrincipal,
    OperatorTicket,
    Principal,
    TicketBinding,
    TicketPublic,
    TicketRecord,
    TicketStatus,
    VoiceIntent,
    money_from_paise,
    money_to_paise,
)
from bhashadesk.settings import (
    AuthMode,
    Environment,
    ProviderMode,
    Settings,
    load_settings,
    validate_server_settings,
)

TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
SPAN_ID = "00f067aa0ba902b7"
HEADER = f"00-{TRACE_ID}-{SPAN_ID}-01"


def invoice_data() -> dict[str, object]:
    return {
        "document_id": uuid4(),
        "file_hash": "a" * 64,
        "vendor_name": "Synthetic Vendor",
        "vendor_gstin": "  synthetic-invalid-gstin  ",
        "invoice_number": "  \uff41\uff42-01 / x  ",
        "invoice_date": "2026-01-01",
        "subtotal": "1200.00",
        "gst": "216.00",
        "total": "1416.00",
    }


def ticket_data() -> dict[str, object]:
    created = datetime.now(UTC)
    return {
        "ticket_id": uuid4(),
        "document_id": uuid4(),
        "audit_id": uuid4(),
        "status": "PENDING",
        "created_at": created,
        "expires_at": created + timedelta(seconds=300),
    }


def configured(settings: Settings, **updates: object) -> Settings:
    # Revalidate updates; model_copy intentionally does not validate input.
    return Settings.model_validate({**settings.model_dump(), **updates})


def no_traceguard(name: str) -> metadata.Distribution:
    raise metadata.PackageNotFoundError(name)


@dataclass
class SinkDouble:
    events: list[dict[str, object]] = field(default_factory=list)
    fail: bool = False

    def emit(self, event: Mapping[str, object]) -> None:
        if self.fail:
            raise RuntimeError("synthetic-provider-secret")
        self.events.append(dict(event))


@dataclass(frozen=True)
class EntryPointDouble:
    target: object
    name: str = "sink"
    group: str = "bhashadesk.telemetry"

    def load(self) -> object:
        return self.target


@dataclass(frozen=True)
class DistributionDouble:
    entry_points: tuple[EntryPointDouble, ...]


def installed_adapter(monkeypatch: pytest.MonkeyPatch, target: object) -> None:
    """Compatibility double, not evidence of an actual traceguard integration."""

    def distribution(name: str) -> DistributionDouble:
        assert name == "traceguard"
        return DistributionDouble((EntryPointDouble(target),))

    monkeypatch.setattr(telemetry.metadata, "distribution", distribution)


def log_events(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for record in caplog.records:
        if record.name == "bhashadesk.telemetry":
            event: object = json.loads(record.getMessage())
            assert isinstance(event, dict)
            events.append(event)
    return events


def test_safe_defaults_need_no_oauth_or_keys() -> None:
    settings = Settings()
    assert settings.auth_mode == AuthMode.STRICT_OAUTH
    assert settings.provider_mode == ProviderMode.OFFLINE
    assert settings.bind_host == "127.0.0.1"
    assert settings.data_dir == Path("var")
    assert not settings.cloud_text_consent and not settings.demo_enabled
    assert settings.oauth_issuer is None and settings.otp_key_file is None
    with pytest.raises(errors.ConfigurationError, match="base URLs"):
        validate_server_settings(settings)


@pytest.mark.parametrize(
    "updates",
    [
        {"env": "invalid"},
        {"auth_mode": "none"},
        {"provider_mode": "cloud"},
        {"bind_host": "0.0.0.0", "auth_mode": "dev_bypass"},
        {"env": "production", "auth_mode": "dev_bypass"},
        {"allowed_hosts": ["*"]},
        {"allowed_hosts": ["*.example.test"]},
        {"allowed_hosts": ["backend.test:443"]},
        {"allowed_origins": ["*"]},
        {"allowed_origins": ["https://console.example.test/path"]},
        {"public_base_url": "http://public.example.test"},
        {"public_base_url": "https://user:password@backend.example.test"},
        {"public_base_url": "https://backend.example.test/#fragment"},
        {"public_base_url": "https://backend.example.test/?key=secret"},
        {"public_base_url": "https://backend.example.test:99999"},
        {"env": "production", "public_base_url": "http://localhost"},
        {"provider_mode": "free_tier"},
        {"oauth_workspace_ids": ["not-a-uuid"]},
        {"oauth_audience": " "},
        {"registered_client_ids": [""]},
        {"extra": "forbidden"},
    ],
)
def test_invalid_settings(updates: dict[str, object]) -> None:
    with pytest.raises(PydanticValidationError):
        Settings.model_validate(updates)


def test_settings_read_c1_environment_only_when_called(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BH_ENV", "test")
    monkeypatch.setenv("BH_ALLOWED_HOSTS", '["localhost"]')
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-private-key")
    (tmp_path / ".env").write_text("BH_DEMO_ENABLED=true\n", encoding="utf-8")
    assert Settings().demo_enabled is False
    settings = load_settings()
    assert settings.env == Environment.TEST and settings.demo_enabled
    assert settings.allowed_hosts == ("localhost",)
    assert isinstance(settings.gemini_api_key, SecretStr)
    assert "synthetic-private-key" not in repr(settings)
    assert "synthetic-private-key" not in settings.model_dump_json()


def test_settings_errors_hide_input() -> None:
    with pytest.raises(PydanticValidationError) as captured:
        Settings.model_validate({"oauth_audience": "  synthetic-private-key  "})
    assert "synthetic-private-key" not in str(captured.value)


def test_offline_imports_have_no_key_file_or_provider_side_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden_open(*args: object, **kwargs: object) -> None:
        raise AssertionError("Import attempted file access")

    providers = {"google.genai", "groq", "aiohttp", "httpx", "rapidocr_onnxruntime", "pymupdf"}
    before = {name for name in sys.modules if name in providers}
    with monkeypatch.context() as isolated:
        isolated.setattr(builtins, "open", forbidden_open)
        importlib.reload(bhashadesk)
        assert bhashadesk.__version__ == "0.1.0"
        assert Settings().oauth_issuer is None
        Principal(subject="offline", workspace_id=uuid4(), client_id="cli", scopes=frozenset())
    assert {name for name in sys.modules if name in providers} == before


def test_strict_startup_is_offline_and_checks_real_key_permissions(
    server_settings: Settings,
) -> None:
    validate_server_settings(server_settings)
    assert str(server_settings.otp_key_file) not in repr(server_settings)


@pytest.mark.parametrize(
    "updates",
    [
        {"oauth_issuer": None},
        {"oauth_audience": None},
        {"oauth_jwks_url": None},
        {"oauth_issuer": "http://localhost"},
        {"oauth_jwks_url": "http://127.0.0.1/jwks"},
        {"oauth_workspace_ids": []},
        {"allowed_hosts": []},
        {"allowed_origins": []},
        {"allowed_origins": ["https://untrusted.example.test"]},
        {"otp_key_file": None},
    ],
)
def test_missing_strict_prerequisites(
    server_settings: Settings, updates: dict[str, object]
) -> None:
    with pytest.raises(errors.ConfigurationError):
        validate_server_settings(configured(server_settings, **updates))


@pytest.mark.parametrize("mode", [0o644, 0o400, 0o666])
def test_unsafe_key_permissions(server_settings: Settings, mode: int) -> None:
    assert server_settings.otp_key_file is not None
    server_settings.otp_key_file.chmod(mode)
    with pytest.raises(errors.ConfigurationError, match="0600"):
        validate_server_settings(server_settings)


def test_unsafe_directory_symlink_missing_and_short_key(server_settings: Settings) -> None:
    key = server_settings.otp_key_file
    assert key is not None
    key.parent.chmod(0o755)
    with pytest.raises(errors.ConfigurationError, match="0700"):
        validate_server_settings(server_settings)
    key.parent.chmod(0o700)
    original = key.read_bytes()
    key.unlink()
    with pytest.raises(errors.ConfigurationError, match="missing or unreadable"):
        validate_server_settings(server_settings)
    key.write_bytes(b"short")
    key.chmod(0o600)
    with pytest.raises(errors.ConfigurationError, match="32 random raw bytes"):
        validate_server_settings(server_settings)
    target = key.parent / "real-key"
    target.write_bytes(original)
    target.chmod(0o600)
    key.unlink()
    key.symlink_to(target)
    with pytest.raises(errors.ConfigurationError):
        validate_server_settings(server_settings)


def test_keys_must_have_distinct_values(server_settings: Settings) -> None:
    assert server_settings.otp_key_file is not None
    assert server_settings.state_key_file is not None
    server_settings.state_key_file.write_bytes(server_settings.otp_key_file.read_bytes())
    with pytest.raises(errors.ConfigurationError, match="distinct"):
        validate_server_settings(server_settings)


def test_dev_bypass_startup_requires_explicit_loopback_configuration(
    server_settings: Settings,
) -> None:
    local = configured(
        server_settings,
        auth_mode="dev_bypass",
        public_base_url="http://127.0.0.1:8000",
        console_base_url="http://localhost:5173",
        allowed_hosts=["127.0.0.1", "localhost"],
        allowed_origins=["http://localhost:5173"],
        oauth_issuer=None,
        oauth_jwks_url=None,
        oauth_audience=None,
    )
    validate_server_settings(local)
    with pytest.raises(errors.ConfigurationError, match="loopback"):
        validate_server_settings(
            configured(local, allowed_hosts=["127.0.0.1", "tunnel.example.test"])
        )


@given(st.integers(min_value=0, max_value=9223372036854775807))
def test_money_roundtrip_is_exact(paise: int) -> None:
    adapter = TypeAdapter[Decimal](Money)
    amount = money_from_paise(paise)
    wire = adapter.dump_json(amount)
    assert wire == f'"{paise // 100}.{paise % 100:02d}"'.encode()
    assert money_to_paise(adapter.validate_json(wire)) == paise


@pytest.mark.parametrize(
    "value",
    [
        "NaN",
        "Infinity",
        "-1.00",
        "1.001",
        "1.000",
        "1e2",
        "",
        " 1.00",
        "01.00",
        "-0.00",
        "92233720368547758.08",
        1.2,
        1,
        True,
        Decimal("NaN"),
        Decimal("-0"),
        Decimal("1.001"),
    ],
)
def test_money_rejects_invalid_inputs(value: object) -> None:
    with pytest.raises(PydanticValidationError):
        TypeAdapter[Decimal](Money).validate_python(value)


def test_invoice_json_normalization_and_no_policy_shortcuts() -> None:
    invoice = Invoice.model_validate(invoice_data())
    wire = json.loads(invoice.model_dump_json())
    assert [wire[field] for field in ("subtotal", "gst", "total")] == [
        "1200.00",
        "216.00",
        "1416.00",
    ]
    assert invoice.normalized_invoice_number == "AB-01 / X"
    assert invoice.invoice_number == "  \uff41\uff42-01 / x  "
    assert invoice.vendor_gstin == "SYNTHETIC-INVALID-GSTIN"
    assert Invoice.model_validate_json(invoice.model_dump_json()) == invoice
    assert InvoiceCandidate(document_id=uuid4(), file_hash="a" * 64).total is None


@pytest.mark.parametrize(
    "updates",
    [
        {"currency": "USD"},
        {"vendor_name": " "},
        {"vendor_gstin": " "},
        {"invoice_number": " "},
        {"file_hash": "invalid"},
        {"otp": "1234"},
    ],
)
def test_invoice_rejects_invalid_and_extra_fields(updates: dict[str, object]) -> None:
    with pytest.raises(PydanticValidationError):
        Invoice.model_validate({**invoice_data(), **updates})


def test_models_forbid_extras_and_are_frozen() -> None:
    model_classes = {
        value
        for value in vars(models).values()
        if isinstance(value, type) and issubclass(value, models.DomainModel)
    }
    assert model_classes
    assert all(model.model_config.get("extra") == "forbid" for model in model_classes)
    assert all(model.model_config.get("frozen") for model in model_classes)
    invoice = Invoice.model_validate(invoice_data())
    with pytest.raises(PydanticValidationError, match="frozen"):
        invoice.vendor_name = "Changed"
    with pytest.raises(PydanticValidationError, match="Extra inputs"):
        Principal.model_validate(
            {
                "subject": "user",
                "workspace_id": uuid4(),
                "client_id": "cli",
                "scopes": [],
                "admin": True,
            }
        )


def test_utc_audit_invariants_and_evidence() -> None:
    invoice = Invoice.model_validate(invoice_data())
    now = datetime(2026, 1, 1, 5, 30, tzinfo=UTC) + timedelta(hours=1)
    data: dict[str, object] = {
        "audit_id": uuid4(),
        "document_id": invoice.document_id,
        "revision": 1,
        "status": "PASS",
        "invoice": invoice,
        "issues": [],
        "created_at": now.isoformat().replace("+00:00", "+01:00"),
    }
    audit = AuditResult.model_validate(data)
    assert audit.created_at.utcoffset() == timedelta(0)
    assert audit.created_at.hour == 5
    with pytest.raises(PydanticValidationError):
        AuditResult.model_validate({**data, "created_at": datetime(2026, 1, 1)})
    with pytest.raises(PydanticValidationError):
        AuditResult.model_validate({**data, "invoice": None})
    evidence = FieldEvidence(
        field=InvoiceField.TOTAL,
        source_page=1,
        source_line=2,
        text_span="Total 1416.00",
        extraction_method=ExtractionMethod.REGEX,
    )
    issue = AuditIssue(
        code=IssueCode.MISSING_EVIDENCE, message="Evidence is missing.", evidence=(evidence,)
    )
    review = AuditResult.model_validate(
        {**data, "status": "NEEDS_REVIEW", "invoice": None, "issues": [issue]}
    )
    assert review.status == AuditStatus.NEEDS_REVIEW
    with pytest.raises(PydanticValidationError):
        AuditResult.model_validate({**data, "issues": [issue]})
    with pytest.raises(PydanticValidationError):
        AuditResult.model_validate({**data, "document_id": uuid4()})


def test_public_tickets_never_serialize_codes() -> None:
    data = ticket_data()
    public = TicketPublic.model_validate(data)
    operator = OperatorTicket.model_validate({**data, "code": "7391"})
    assert operator.code.get_secret_value() == "7391"
    assert "7391" not in repr(operator) and "7391" not in operator.model_dump_json()
    assert "code" not in operator.model_dump() and "code" not in public.model_dump()
    with pytest.raises(PydanticValidationError):
        TicketPublic.model_validate({**data, "code": "7391"})
    with pytest.raises(PydanticValidationError):
        OperatorTicket.model_validate({**data, "code": "१२३४"})
    with pytest.raises(PydanticValidationError):
        TicketPublic.model_validate({**data, "attempts": 4})


def test_transaction_bindings_and_results() -> None:
    ticket = TicketPublic.model_validate(ticket_data())
    principal = Principal(
        subject="actor", workspace_id=uuid4(), client_id="client", scopes=frozenset()
    )
    binding = TicketBinding(
        principal=principal,
        document_id=ticket.document_id,
        audit_id=ticket.audit_id,
        audit_revision=1,
        audit_hash="a" * 64,
        operation_digest="b" * 64,
        request_state_hash="c" * 64,
        idempotency_key="operation-one",
    )
    record = TicketRecord(
        ticket=ticket,
        binding=binding,
        otp_hash="d" * 64,
        otp_key_id="otp-v1",
        state_key_id="state-v1",
    )
    assert record.binding.principal.workspace_id == principal.workspace_id
    with pytest.raises(PydanticValidationError):
        TicketRecord.model_validate(
            {
                **record.model_dump(),
                "otp_hash": "d" * 64,
                "binding": {**binding.model_dump(), "audit_id": uuid4()},
            }
        )
    with pytest.raises(PydanticValidationError):
        ApprovalResult(
            ticket_id=ticket.ticket_id, status=TicketStatus.APPROVED, remaining_attempts=2
        )
    invoice = Invoice.model_validate({**invoice_data(), "document_id": ticket.document_id})
    ledger = LedgerEntry(
        ledger_id=uuid4(),
        workspace_id=principal.workspace_id,
        ticket_id=ticket.ticket_id,
        audit_id=ticket.audit_id,
        subject=principal.subject,
        client_id=principal.client_id,
        idempotency_key="operation-one",
        invoice=invoice,
        created_at=datetime.now(UTC),
    )
    result = ApprovalResult(
        ticket_id=ticket.ticket_id,
        status=TicketStatus.APPROVED,
        remaining_attempts=2,
        ledger_entry=ledger,
    )
    assert result.ledger_entry == ledger
    operator = OperatorPrincipal(
        operator_id=uuid4(),
        workspace_id=principal.workspace_id,
        subject="operator",
        session_id=uuid4(),
    )
    command = ApprovalInput.model_validate(
        {
            "operator": operator,
            "ticket_id": ticket.ticket_id,
            "idempotency_key": "operation-one",
            "code": "7391",
            "confirmed": True,
        }
    )
    assert "7391" not in repr(command) and "7391" not in command.model_dump_json()
    with pytest.raises(PydanticValidationError):
        ApprovalInput.model_validate({**command.model_dump(), "code": "7391", "confirmed": False})


def test_ocr_voice_document_and_error_contracts() -> None:
    document_id = uuid4()
    result = OcrResult(
        document_id=document_id,
        extraction_method=ExtractionMethod.PDF_TEXT,
        lines=(OcrLine(page=1, line=1, text="Synthetic line"),),
    )
    assert result.text == "Synthetic line" and result.page_count == 1
    assert {intent.value for intent in VoiceIntent} == {
        "UPLOAD",
        "AUDIT",
        "SUBMIT",
        "SHOW_PENDING",
        "UNKNOWN",
    }
    document = DocumentRecord(
        document_id=document_id,
        workspace_id=uuid4(),
        subject="actor",
        client_id="cli",
        file_hash="a" * 64,
        filename="synthetic.pdf",
        media_type="application/pdf",
        stored_path=Path("var/synthetic.pdf"),
        size_bytes=10,
        created_at=datetime.now(UTC),
    )
    assert document.size_bytes == 10
    error = ApiError(code="CONFLICT", message="State conflict.", trace_id=TRACE_ID)
    assert error.retryable is False
    with pytest.raises(PydanticValidationError):
        ApiError(code="CONFLICT", message="State conflict.", trace_id="0" * 32)


@pytest.mark.parametrize(
    "error_type",
    [
        errors.ValidationError,
        errors.AuthorizationError,
        errors.ExpiryError,
        errors.LockoutError,
        errors.ConflictError,
        errors.StorageBusyError,
        errors.DependencyError,
        errors.StorageError,
    ],
)
def test_domain_errors_are_safe(error_type: type[errors.DomainError]) -> None:
    error = error_type()
    assert str(error) == error.safe_message
    assert error.code.isupper()
    assert error.retryable == (error_type in {errors.StorageBusyError, errors.DependencyError})


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "00-invalid",
        HEADER.upper(),
        HEADER[:-1],
        HEADER + "-extra",
        f"ff-{TRACE_ID}-{SPAN_ID}-01",
        f"00-{'0' * 32}-{SPAN_ID}-01",
        f"00-{TRACE_ID}-{'0' * 16}-01",
        HEADER[:-2] + "zz",
        "x" * 10000,
    ],
)
def test_invalid_traceparents_restart_without_echo(header: str | None) -> None:
    context = telemetry.parse_traceparent(header)
    assert context.trace_id != TRACE_ID
    assert int(context.trace_id, 16) and int(context.span_id, 16)
    assert len(context.traceparent) == 55


def test_valid_and_future_traceparent_flags() -> None:
    context = telemetry.parse_traceparent(HEADER)
    assert context.trace_id == TRACE_ID and context.span_id == SPAN_ID and context.flags == 1
    assert telemetry.parse_traceparent(HEADER[:-2] + "fe").flags == 0
    assert telemetry.parse_traceparent(HEADER[:-2] + "ff").flags == 1
    assert telemetry.parse_traceparent("01" + HEADER[2:] + "-future").trace_id == TRACE_ID
    with pytest.raises(ValueError):
        telemetry.TraceContext("0" * 32, SPAN_ID)


def test_nested_scrubbing_redacts_pii_secrets_and_untrusted_text() -> None:
    sensitive = [
        "Bearer synthetic-token",
        "synthetic@example.test",
        "+91 90000 00000",
        "ABCDE1234F",
        "27ABCDE1234F1Z5",
        "123456789012",
        "7391",
        "opaque-private-state",
        "Synthetic invoice body",
    ]
    payload: dict[str, object] = {
        "Authorization": sensitive[0],
        "email": sensitive[1],
        "phone": sensitive[2],
        "PAN": sensitive[3],
        "GSTIN": sensitive[4],
        "account_number": sensitive[5],
        "OTP": sensitive[6],
        "requestState": sensitive[7],
        "body": sensitive[8],
        "status": "ok",
        "count": 2,
        "nested": [{"api_key": "secret-key", "code": "7391", "status": sensitive[1]}],
        "arbitrary-secret-key": {"free_text": sensitive[0]},
    }
    wire = json.dumps(telemetry.scrub(payload))
    assert all(value not in wire for value in [*sensitive, "secret-key", "arbitrary-secret-key"])
    assert '"status": "ok"' in wire and '"count": 2' in wire
    assert telemetry.scrub(RuntimeError(sensitive[0])) == telemetry.REDACTED
    assert telemetry.scrub(SecretStr(sensitive[0])) == telemetry.REDACTED
    assert telemetry.scrub("x" * 100000) == telemetry.REDACTED
    cyclic: dict[str, object] = {}
    cyclic["nested"] = cyclic
    assert len(json.dumps(telemetry.scrub(cyclic))) < 1000
    assert telemetry.scrub({"count": float("nan")}) == {"count": telemetry.REDACTED}


def test_traceguard_absent_is_supported(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(telemetry.metadata, "distribution", no_traceguard)
    telemetry.emit_event("foundation.check", {"status": "ok"})
    assert len(log_events(caplog)) == 1
    assert all(record.levelno < logging.WARNING for record in caplog.records)


def test_all_sinks_receive_only_scrubbed_events(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink = SinkDouble()
    installed_adapter(monkeypatch, sink)
    with telemetry.bind_trace(telemetry.parse_traceparent(HEADER)):
        telemetry.emit_event(
            "foundation.check", {"code": "7391", "body": "private document", "count": 1}
        )
    local = log_events(caplog)
    assert len(sink.events) == 1 and sink.events == local
    assert local[0]["trace_id"] == TRACE_ID
    assert "7391" not in json.dumps(local) and "private document" not in json.dumps(sink.events)


@pytest.mark.parametrize("target", [object(), SinkDouble(fail=True)])
def test_incompatible_adapters_warn_once_and_preserve_local_logging(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    target: object,
) -> None:
    installed_adapter(monkeypatch, target)
    telemetry.emit_event("foundation.check", {"status": "ok"})
    telemetry.emit_event("foundation.check", {"status": "ok"})
    events = log_events(caplog)
    assert (
        len([event for event in events if event["event"] == "telemetry.adapter_incompatible"]) == 1
    )
    assert len([event for event in events if event["event"] == "foundation.check"]) == 2
    assert "synthetic-provider-secret" not in caplog.text


def test_adapter_without_opt_in_entrypoint_is_incompatible(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def distribution(name: str) -> DistributionDouble:
        return DistributionDouble(())

    monkeypatch.setattr(telemetry.metadata, "distribution", distribution)
    telemetry.emit_event("foundation.check", {})
    assert "missing_entry_point" in caplog.text


def test_span_children_exception_redaction_and_context_restoration(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(telemetry.metadata, "distribution", no_traceguard)
    incoming = telemetry.parse_traceparent(HEADER)
    with telemetry.bind_trace(incoming), telemetry.span("audit", {}) as outer:
        with telemetry.span("extract", {}) as inner:
            assert inner.trace_id == outer.trace_id == TRACE_ID
            assert inner.parent_span_id == outer.span_id
            assert inner.span_id != outer.span_id != incoming.span_id
        with pytest.raises(RuntimeError, match="synthetic-secret"), telemetry.span("audit", {}):
            raise RuntimeError("synthetic-secret")
        assert telemetry._context.get() == outer
    assert telemetry._context.get() is None
    events = log_events(caplog)
    assert "synthetic-secret" not in caplog.text
    assert any(event["event"] == "span.failed" for event in events)
    assert all(
        datetime.fromisoformat(str(event["timestamp"])).utcoffset() == timedelta(0)
        for event in events
    )
    for event in events:
        attributes = event["attributes"]
        assert isinstance(attributes, dict)
        if event["event"] != "span.started":
            assert attributes["duration_ms"] >= 0


@pytest.mark.asyncio
async def test_concurrent_contexts_do_not_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telemetry.metadata, "distribution", no_traceguard)
    gate = asyncio.Event()

    async def worker() -> tuple[str, str]:
        with telemetry.span("audit", {}) as root:
            await gate.wait()
            with telemetry.span("extract", {}) as child:
                await asyncio.sleep(0)
                assert telemetry._context.get() == child
                assert child.trace_id == root.trace_id
                return root.trace_id, child.span_id

    tasks = [asyncio.create_task(worker()) for _ in range(8)]
    await asyncio.sleep(0)
    gate.set()
    results = await asyncio.gather(*tasks)
    assert len({trace for trace, _ in results}) == 8
    assert len({span for _, span in results}) == 8
    assert telemetry._context.get() is None


def test_fresh_foundation_imports_do_not_open_data_or_connect() -> None:
    script = """
import builtins
import pathlib
import socket
import pydantic_settings

def forbidden(*args: object, **kwargs: object) -> None:
    raise AssertionError('Unexpected import-time data access')

builtins.open = forbidden
pathlib.Path.open = forbidden
socket.socket = forbidden
socket.create_connection = forbidden
import bhashadesk.settings
import bhashadesk.models
import bhashadesk.errors
import bhashadesk.telemetry
assert bhashadesk.settings.Settings().oauth_issuer is None
"""
    completed = subprocess.run(
        [sys.executable, "-I", "-c", script],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert completed.stdout == "" and completed.stderr == ""


@pytest.mark.parametrize("confirmed", [False, 0, 1, "true", None])
def test_confirmation_requires_a_boolean_human_action(confirmed: object) -> None:
    operator = OperatorPrincipal(
        operator_id=uuid4(), workspace_id=uuid4(), subject="operator", session_id=uuid4()
    )
    with pytest.raises(PydanticValidationError):
        ApprovalInput.model_validate(
            {
                "operator": operator,
                "ticket_id": uuid4(),
                "idempotency_key": "operation-one",
                "code": "7391",
                "confirmed": confirmed,
            }
        )


@pytest.mark.parametrize(
    "updates",
    [
        {"attempts": 3},
        {"status": "LOCKED", "attempts": 0},
        {"expires_at": datetime.now(UTC) + timedelta(hours=1)},
    ],
)
def test_ticket_contract_rejects_invalid_lifetime_and_attempt_state(
    updates: dict[str, object],
) -> None:
    with pytest.raises(PydanticValidationError):
        TicketPublic.model_validate({**ticket_data(), **updates})


def test_terminal_ticket_cannot_keep_a_display_code() -> None:
    ticket = TicketPublic.model_validate({**ticket_data(), "status": "REJECTED"})
    binding = TicketBinding(
        principal=Principal(
            subject="actor", workspace_id=uuid4(), client_id="cli", scopes=frozenset()
        ),
        document_id=ticket.document_id,
        audit_id=ticket.audit_id,
        audit_revision=1,
        audit_hash="a" * 64,
        operation_digest="b" * 64,
        request_state_hash="c" * 64,
        idempotency_key="operation-one",
    )
    with pytest.raises(PydanticValidationError, match="Terminal"):
        TicketRecord.model_validate(
            {
                "ticket": ticket,
                "binding": binding,
                "otp_hash": "d" * 64,
                "encrypted_code": b"ciphertext",
                "otp_key_id": "otp-v1",
                "state_key_id": "state-v1",
            }
        )


def test_adapter_load_errors_are_scrubbed(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken_distribution(name: str) -> metadata.Distribution:
        raise RuntimeError("synthetic-private-adapter-error")

    monkeypatch.setattr(telemetry.metadata, "distribution", broken_distribution)
    telemetry.emit_event("foundation.check", {})
    telemetry.emit_event("foundation.check", {})
    assert "load_failed" in caplog.text
    assert "synthetic-private-adapter-error" not in caplog.text
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1


def test_wrong_signature_adapter_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class WrongSignature:
        def emit(self) -> None:
            raise AssertionError("An incompatible adapter must not execute")

    installed_adapter(monkeypatch, WrongSignature())
    telemetry.emit_event("foundation.check", {})
    assert "invalid_sink" in caplog.text


@pytest.mark.asyncio
async def test_async_adapter_is_rejected_without_creating_a_coroutine(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class AsyncSink:
        async def emit(self, event: Mapping[str, object]) -> None:
            raise AssertionError("An incompatible adapter must not execute")

    installed_adapter(monkeypatch, AsyncSink())
    telemetry.emit_event("foundation.check", {})
    assert "invalid_sink" in caplog.text


@pytest.mark.asyncio
async def test_context_propagates_to_worker_without_leaking_to_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(telemetry.metadata, "distribution", no_traceguard)

    def worker() -> telemetry.TraceContext:
        with telemetry.span("extract", {}) as child:
            return child

    with telemetry.span("audit", {}) as parent:
        child = await asyncio.to_thread(worker)
        assert child.trace_id == parent.trace_id and child.parent_span_id == parent.span_id
        assert telemetry._context.get() == parent
    assert telemetry._context.get() is None


@pytest.mark.parametrize("precision", [2, 8, 28])
@pytest.mark.parametrize("paise", [0, 1, 141600, 9223372036854775807])
def test_money_conversion_ignores_ambient_decimal_precision(precision: int, paise: int) -> None:
    with localcontext() as context:
        context.prec = precision
        amount = money_from_paise(paise)
        assert money_to_paise(amount) == paise
        assert TypeAdapter[Decimal](Money).dump_json(amount) == (
            f'"{paise // 100}.{paise % 100:02d}"'.encode()
        )
