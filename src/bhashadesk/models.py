"""Immutable domain contracts. Policy, extraction and approval algorithms live elsewhere."""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from math import isfinite
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    SecretBytes,
    SecretStr,
    field_validator,
    model_validator,
)

MAX_MONEY = Decimal("92233720368547758.07")


def parse_money(value: object) -> Decimal:
    if isinstance(value, str):
        if len(value) > 24 or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]{1,2})?", value):
            raise ValueError("Money must be a nonnegative decimal string with at most two decimals")
        amount = Decimal(value)
    elif isinstance(value, Decimal):
        amount = value
    else:
        raise ValueError("Money must enter as a decimal string")
    if not amount.is_finite() or amount.is_signed() or amount > MAX_MONEY:
        raise ValueError("Money is outside the supported nonnegative paise range")
    exponent = amount.as_tuple().exponent
    if not isinstance(exponent, int) or exponent < -2:
        raise ValueError("Money must have at most two fractional digits")
    return amount


def money_json(value: Decimal) -> str:
    return format(value, ".2f")


def money_to_paise(value: Decimal) -> int:
    amount = parse_money(value)
    whole, _, fraction = format(amount, ".2f").partition(".")
    return int(whole) * 100 + int(fraction.ljust(2, "0"))


def money_from_paise(value: int) -> Decimal:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 0 <= value <= 9223372036854775807
    ):
        raise ValueError("Paise must be a supported nonnegative integer")
    return Decimal(f"{value // 100}.{value % 100:02d}")


Money = Annotated[
    Decimal,
    BeforeValidator(parse_money, json_schema_input_type=str),
    PlainSerializer(money_json, return_type=str, when_used="json"),
]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Text = Annotated[str, Field(min_length=1, max_length=256)]


def as_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


UtcTimestamp = Annotated[AwareDatetime, AfterValidator(as_utc)]
PolicyVersion = Literal["sop-v1"]


class DomainModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class AttemptOutcome(StrEnum):
    SUCCESS = "success"
    MISSING_KEY = "missing_key"
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    AUTH_FAILURE = "auth_failure"
    UNAVAILABLE = "unavailable"
    INVALID_OUTPUT = "invalid_output"
    INVALID_EVIDENCE = "invalid_evidence"
    BUSY = "busy"
    CIRCUIT_OPEN = "circuit_open"


class ProviderAttempt(DomainModel):
    provider: Literal["gemini", "groq", "regex"]
    outcome: AttemptOutcome


class AuditStatus(StrEnum):
    PASS = "PASS"
    BLOCKED = "BLOCKED"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class IssueCode(StrEnum):
    GSTIN_REQUIRED = "GSTIN_REQUIRED"
    GSTIN_INVALID = "GSTIN_INVALID"
    ARITHMETIC_MISMATCH = "ARITHMETIC_MISMATCH"
    BILL_CAP_EXCEEDED = "BILL_CAP_EXCEEDED"
    DUPLICATE_FILE = "DUPLICATE_FILE"
    DUPLICATE_INVOICE = "DUPLICATE_INVOICE"
    MISSING_EVIDENCE = "MISSING_EVIDENCE"
    CONFLICTING_EVIDENCE = "CONFLICTING_EVIDENCE"
    UNSUPPORTED_GSTIN_FORMAT = "UNSUPPORTED_GSTIN_FORMAT"


class ExtractionMethod(StrEnum):
    PDF_TEXT = "pdf_text"
    OCR = "ocr"
    REGEX = "regex"
    GEMINI = "gemini"
    GROQ = "groq"
    HUMAN = "human"
    MIXED = "mixed"


class InvoiceField(StrEnum):
    VENDOR_NAME = "vendor_name"
    VENDOR_GSTIN = "vendor_gstin"
    INVOICE_NUMBER = "invoice_number"
    INVOICE_DATE = "invoice_date"
    SUBTOTAL = "subtotal"
    GST = "gst"
    TOTAL = "total"
    CURRENCY = "currency"


class TicketStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    LOCKED = "LOCKED"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"
    INVALIDATED = "INVALIDATED"


class VoiceIntent(StrEnum):
    UPLOAD = "UPLOAD"
    AUDIT = "AUDIT"
    SUBMIT = "SUBMIT"
    SHOW_PENDING = "SHOW_PENDING"
    UNKNOWN = "UNKNOWN"


class Principal(DomainModel):
    subject: Text
    workspace_id: UUID
    client_id: Annotated[str, Field(min_length=1, max_length=2048)]
    scopes: frozenset[Text]


class OperatorPrincipal(DomainModel):
    operator_id: UUID
    workspace_id: UUID
    subject: Text
    session_id: UUID


class OperatorSession(DomainModel):
    principal: OperatorPrincipal
    token: SecretStr = Field(repr=False, exclude=True)
    expires_at: UtcTimestamp


class FieldEvidence(DomainModel):
    field: InvoiceField
    source_page: Annotated[int, Field(strict=True, ge=1, le=20)]
    source_line: Annotated[int, Field(strict=True, ge=1)]
    text_span: Annotated[str, Field(min_length=1, max_length=4096, repr=False)]
    extraction_method: ExtractionMethod


class InvoiceCandidate(DomainModel):
    document_id: UUID
    file_hash: Sha256
    vendor_name: Text | None = None
    vendor_gstin: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    invoice_number: Text | None = None
    invoice_date: date | None = None
    subtotal: Money | None = None
    gst: Money | None = None
    total: Money | None = None
    currency: Literal["INR"] = "INR"
    evidence: tuple[FieldEvidence, ...] = ()

    @field_validator("vendor_gstin")
    @classmethod
    def normalize_gstin(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        if not normalized:
            raise ValueError("Use null for an absent GSTIN")
        return normalized

    @field_validator("vendor_name", "invoice_number")
    @classmethod
    def reject_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Invoice text fields must not be blank")
        return value


class Invoice(InvoiceCandidate):
    vendor_name: Text
    invoice_number: Text
    invoice_date: date
    subtotal: Money
    gst: Money
    total: Money

    @property
    def normalized_invoice_number(self) -> str:
        return unicodedata.normalize("NFKC", self.invoice_number.strip()).upper()


class InvoiceCorrection(DomainModel):
    vendor_name: Text | None = None
    vendor_gstin: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    invoice_number: Text | None = None
    invoice_date: date | None = None
    subtotal: Money | None = None
    gst: Money | None = None
    total: Money | None = None
    currency: Literal["INR"] | None = None

    @field_validator("vendor_gstin")
    @classmethod
    def normalized_gstin(cls, value: str | None) -> str | None:
        return InvoiceCandidate.normalize_gstin(value)

    @model_validator(mode="after")
    def nonempty_patch(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Supply at least one corrected field")
        for name in self.model_fields_set:
            value: object = getattr(self, name)
            if name != "vendor_gstin" and (
                value is None or (isinstance(value, str) and not value.strip())
            ):
                raise ValueError("Required corrected fields must not be empty")
        return self


class OcrLine(DomainModel):
    page: Annotated[int, Field(strict=True, ge=1, le=20)]
    line: Annotated[int, Field(strict=True, ge=1)]
    text: Annotated[str, Field(max_length=16384, repr=False)]
    bounding_box: tuple[float, float, float, float] | None = None
    coordinate_space: Literal["pdf_points", "rendered_pdf_points", "image_pixels"] = "pdf_points"
    confidence: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None = None
    method: Literal[ExtractionMethod.PDF_TEXT, ExtractionMethod.OCR] = ExtractionMethod.PDF_TEXT

    @field_validator("bounding_box")
    @classmethod
    def valid_box(
        cls, value: tuple[float, float, float, float] | None
    ) -> tuple[float, float, float, float] | None:
        if value is not None and (
            not all(isfinite(number) for number in value)
            or value[2] < value[0]
            or value[3] < value[1]
        ):
            raise ValueError("Invalid OCR bounding box")
        return value


class OcrReviewCode(StrEnum):
    NO_TEXT = "NO_TEXT"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    SCRIPT_SUPPORT_LIMITED = "SCRIPT_SUPPORT_LIMITED"


class OcrReview(DomainModel):
    page: Annotated[int, Field(strict=True, ge=1, le=20)]
    code: OcrReviewCode


class OcrResult(DomainModel):
    document_id: UUID
    lines: tuple[OcrLine, ...]
    extraction_method: ExtractionMethod
    total_pages: Annotated[int, Field(strict=True, ge=1, le=20)] | None = None
    review_reasons: tuple[OcrReview, ...] = ()

    @model_validator(mode="after")
    def consistent_pages(self) -> Self:
        if self.total_pages is not None and (
            any(line.page > self.total_pages for line in self.lines)
            or any(reason.page > self.total_pages for reason in self.review_reasons)
        ):
            raise ValueError("OCR provenance exceeds the document page count")
        return self

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    @property
    def page_count(self) -> int:
        return (
            self.total_pages
            if self.total_pages is not None
            else len({line.page for line in self.lines})
        )


class AuditIssue(DomainModel):
    code: IssueCode
    message: Annotated[str, Field(min_length=1, max_length=256)]
    field: InvoiceField | None = None
    evidence: tuple[FieldEvidence, ...] = ()


class AuditResult(DomainModel):
    audit_id: UUID
    document_id: UUID
    revision: Annotated[int, Field(strict=True, ge=1)]
    policy_version: PolicyVersion = "sop-v1"
    status: AuditStatus
    invoice: Invoice | None
    issues: tuple[AuditIssue, ...]
    created_at: UtcTimestamp
    candidate: InvoiceCandidate | None = None
    provider_attempts: tuple[ProviderAttempt, ...] = ()

    @model_validator(mode="after")
    def consistent_result(self) -> Self:
        if self.candidate is not None and self.candidate.document_id != self.document_id:
            raise ValueError("Audit and candidate document IDs must match")
        if (
            self.candidate is not None
            and self.invoice is not None
            and (self.candidate.model_dump() != self.invoice.model_dump())
        ):
            raise ValueError("Verified invoice and candidate snapshot must agree")
        if self.invoice is not None and self.invoice.document_id != self.document_id:
            raise ValueError("Audit and invoice document IDs must match")
        if self.status == AuditStatus.PASS and (self.invoice is None or self.issues):
            raise ValueError("PASS requires a complete invoice and no issues")
        if self.status != AuditStatus.PASS and not self.issues:
            raise ValueError("Nonpassing audits require explicit issues")
        return self


class TicketPublic(DomainModel):
    ticket_id: UUID
    document_id: UUID
    audit_id: UUID
    status: TicketStatus
    created_at: UtcTimestamp
    expires_at: UtcTimestamp
    attempts: Annotated[int, Field(strict=True, ge=0, le=3)] = 0
    max_attempts: Literal[3] = 3

    @model_validator(mode="after")
    def expiry_after_creation(self) -> Self:
        if (self.expires_at - self.created_at).total_seconds() != 300:
            raise ValueError("Ticket lifetime must be exactly 300 seconds")
        if self.status == TicketStatus.LOCKED and self.attempts != 3:
            raise ValueError("Locked tickets require three consumed attempts")
        if self.status == TicketStatus.PENDING and self.attempts == 3:
            raise ValueError("Three attempts must terminate a pending ticket")
        return self


class OperatorTicket(TicketPublic):
    """Code access is explicit; generic serializers never disclose it."""

    code: SecretStr = Field(repr=False, exclude=True)
    idempotency_key: Text | None = None

    @field_validator("code")
    @classmethod
    def four_digits(cls, value: SecretStr) -> SecretStr:
        if not re.fullmatch(r"[0-9]{4}", value.get_secret_value()):
            raise ValueError("Operator codes must contain four ASCII digits")
        return value


class LedgerEntry(DomainModel):
    ledger_id: UUID
    workspace_id: UUID
    ticket_id: UUID
    audit_id: UUID
    subject: Text
    client_id: Annotated[str, Field(min_length=1, max_length=2048)]
    idempotency_key: Text
    invoice: Invoice
    created_at: UtcTimestamp


class ApprovalResult(DomainModel):
    ticket_id: UUID
    status: TicketStatus
    ledger_entry: LedgerEntry | None = None
    remaining_attempts: Annotated[int, Field(strict=True, ge=0, le=3)]

    @model_validator(mode="after")
    def committed_result(self) -> Self:
        if self.status == TicketStatus.APPROVED:
            if self.ledger_entry is None or self.ledger_entry.ticket_id != self.ticket_id:
                raise ValueError("Approved results require the ticket's committed ledger entry")
        elif self.ledger_entry is not None:
            raise ValueError("Unapproved results must not contain a ledger entry")
        return self


class ResumeResult(DomainModel):
    ticket: TicketPublic
    idempotency_key: Text
    ledger_entry: LedgerEntry | None = None

    @model_validator(mode="after")
    def committed_result(self) -> Self:
        if self.ticket.status == TicketStatus.APPROVED:
            if self.ledger_entry is None or self.ledger_entry.ticket_id != self.ticket.ticket_id:
                raise ValueError("Approved resumes require the ticket's committed ledger entry")
        elif self.ledger_entry is not None:
            raise ValueError("Unapproved resumes must not contain a ledger entry")
        return self


class ApiError(DomainModel):
    code: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]
    message: Annotated[str, Field(min_length=1, max_length=256)]
    trace_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    retryable: bool = False

    @field_validator("trace_id")
    @classmethod
    def nonzero_trace(cls, value: str) -> str:
        if int(value, 16) == 0:
            raise ValueError("Trace ID must be nonzero")
        return value


class DocumentRecord(DomainModel):
    document_id: UUID
    workspace_id: UUID
    subject: Text
    client_id: Annotated[str, Field(min_length=1, max_length=2048)]
    file_hash: Sha256
    filename: Text
    media_type: Literal["application/pdf", "image/png", "image/jpeg", "image/webp"]
    stored_path: Path = Field(repr=False)
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=10000000)]
    created_at: UtcTimestamp


class AuditRecord(DomainModel):
    workspace_id: UUID
    subject: Text
    client_id: Annotated[str, Field(min_length=1, max_length=2048)]
    audit_hash: Sha256
    audit: AuditResult


class DuplicateResult(DomainModel):
    file_matches: tuple[UUID, ...] = ()
    invoice_matches: tuple[UUID, ...] = ()


class TicketBinding(DomainModel):
    principal: Principal
    document_id: UUID
    audit_id: UUID
    audit_revision: Annotated[int, Field(strict=True, ge=1)]
    audit_hash: Sha256
    policy_version: PolicyVersion = "sop-v1"
    operation_digest: Sha256
    request_state_hash: Sha256
    idempotency_key: Text


class TicketRecord(DomainModel):
    ticket: TicketPublic
    binding: TicketBinding
    otp_hash: Sha256 = Field(repr=False, exclude=True)
    encrypted_code: SecretBytes | None = Field(default=None, repr=False, exclude=True)
    otp_key_id: Text
    state_key_id: Text

    @model_validator(mode="after")
    def bound_ticket(self) -> Self:
        if (
            self.ticket.document_id != self.binding.document_id
            or self.ticket.audit_id != self.binding.audit_id
        ):
            raise ValueError("Ticket and immutable audit binding must match")
        if self.ticket.status != TicketStatus.PENDING and self.encrypted_code is not None:
            raise ValueError("Terminal tickets must not retain encrypted display codes")
        return self


class ApprovalInput(DomainModel):
    operator: OperatorPrincipal
    ticket_id: UUID
    idempotency_key: Text
    code: SecretStr = Field(repr=False, exclude=True)
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_confirmation(cls, value: object) -> object:
        if value is not True:
            raise ValueError("Explicit boolean confirmation is required")
        return value

    @field_validator("code")
    @classmethod
    def four_digits(cls, value: SecretStr) -> SecretStr:
        return OperatorTicket.four_digits(value)


class RejectionInput(DomainModel):
    operator: OperatorPrincipal
    ticket_id: UUID


class RateLimitResult(DomainModel):
    allowed: bool
    remaining: Annotated[int, Field(strict=True, ge=0)]
    resets_at: UtcTimestamp
