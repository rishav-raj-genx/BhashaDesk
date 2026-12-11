"""Local labeled extraction and source-checked optional text-provider routing."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import date
from time import monotonic
from typing import Literal
from uuid import UUID

from pydantic import ValidationError

from bhashadesk.models import (
    AuditIssue,
    DomainModel,
    DuplicateResult,
    ExtractionMethod,
    FieldEvidence,
    Invoice,
    InvoiceCandidate,
    InvoiceField,
    IssueCode,
    OcrLine,
    OcrResult,
    ProviderAttempt,
    money_from_paise,
    money_to_paise,
    parse_money,
)
from bhashadesk.policy import audit_invoice
from bhashadesk.providers import (
    AttemptOutcome,
    GeminiProvider,
    GroqProvider,
    Provider,
    ProviderFailure,
)
from bhashadesk.settings import ProviderMode, Settings

MAX_TEXT = 200_000
OCR_REVIEW_MESSAGE = "Local OCR script support or confidence requires human review."
_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_LABEL = re.compile(
    r"^\s*(VENDOR(?:[ _]+NAME)?|SUPPLIER(?:[ _]+NAME)?|(?:VENDOR[ _]+)?GSTIN|"
    r"INVOICE(?:[ _]+(?:NUMBER|NO\.?))?|(?:INVOICE[ _]+)?DATE|SUB[ _]?TOTAL|"
    r"GRAND[ _]+TOTAL|TOTAL|(?:TOTAL[ _]+)?TAX|[CSI]GST(?:\s*\([0-9.]+\s*%\))?|GST|CURRENCY)"
    r"\s*[:=#]\s*(.*?)\s*$",
    re.IGNORECASE,
)
_MONEY = re.compile(
    r"(?:INR\s*|RS\.?\s*|₹\s*)?([0-9][0-9,]*(?:\.[0-9]+)?)\s*(?:INR)?", re.IGNORECASE
)
_FINANCIAL = frozenset(
    {InvoiceField.SUBTOTAL, InvoiceField.GST, InvoiceField.TOTAL, InvoiceField.CURRENCY}
)


class ExtractionResult(DomainModel):
    candidate: InvoiceCandidate
    invoice: Invoice | None
    issues: tuple[AuditIssue, ...]
    attempts: tuple[ProviderAttempt, ...] = ()


@dataclass(frozen=True, slots=True)
class ExtractionContext:
    settings: Settings
    document_id: UUID
    file_hash: str
    gemini: Provider | None = None
    groq: Provider | None = None


def _field(label: str) -> InvoiceField:
    label = label.upper().replace("_", " ")
    if "GSTIN" in label:
        return InvoiceField.VENDOR_GSTIN
    if label.startswith(("VENDOR", "SUPPLIER")):
        return InvoiceField.VENDOR_NAME
    if "DATE" in label:
        return InvoiceField.INVOICE_DATE
    if label.startswith("INVOICE"):
        return InvoiceField.INVOICE_NUMBER
    if label.replace(" ", "") == "SUBTOTAL":
        return InvoiceField.SUBTOTAL
    if label in {"TOTAL", "GRAND TOTAL"}:
        return InvoiceField.TOTAL
    if label == "CURRENCY":
        return InvoiceField.CURRENCY
    return InvoiceField.GST


def _value(field: InvoiceField, value: str) -> object:
    if field in {InvoiceField.SUBTOTAL, InvoiceField.GST, InvoiceField.TOTAL}:
        match = _MONEY.fullmatch(value.translate(_DIGITS))
        if match is None:
            return None
        try:
            return parse_money(match[1].replace(",", ""))
        except ValueError:
            return None
    if field == InvoiceField.INVOICE_DATE:
        try:
            return date.fromisoformat(value.translate(_DIGITS))
        except ValueError:
            return None
    if field == InvoiceField.VENDOR_GSTIN:
        return value.strip().upper() or None
    return value.strip() or None


class RegexExtractor:
    def extract(self, text: str) -> InvoiceCandidate:
        if len(text) > MAX_TEXT:
            return InvoiceCandidate(document_id=UUID(int=0), file_hash="0" * 64)
        ocr = OcrResult(
            document_id=UUID(int=0),
            extraction_method=ExtractionMethod.PDF_TEXT,
            lines=tuple(
                OcrLine(page=1, line=i + 1, text=line) for i, line in enumerate(text.splitlines())
            ),
        )
        return self.from_ocr(ocr)

    def from_ocr(self, ocr: OcrResult) -> InvoiceCandidate:
        values: dict[InvoiceField, list[object]] = {}
        components: dict[str, set[int]] = {}
        evidence: list[FieldEvidence] = []
        for line in ocr.lines:
            match = _LABEL.fullmatch(line.text)
            if match is None:
                continue
            label, raw = match[1], match[2]
            field = _field(label)
            value = _value(field, raw)
            if field in {InvoiceField.VENDOR_NAME, InvoiceField.INVOICE_NUMBER} and len(raw) > 256:
                value = None
            if field == InvoiceField.VENDOR_GSTIN and len(raw) > 64:
                value = None
            if len(line.text) > 4096:
                value = None
            evidence.append(
                FieldEvidence(
                    field=field,
                    source_page=line.page,
                    source_line=line.line,
                    text_span=line.text[:4096],
                    extraction_method=ExtractionMethod.REGEX,
                )
            )
            if field == InvoiceField.GST and label.upper().startswith(("CGST", "SGST", "IGST")):
                if value is None:
                    values.setdefault(field, []).append(None)
                else:
                    amount = money_to_paise(parse_money(value))
                    components.setdefault(label[:4].upper(), set()).add(amount)
            else:
                values.setdefault(field, []).append(value)
        if components and InvoiceField.GST not in values:
            complete = ("CGST" in components) == ("SGST" in components)
            if complete and all(len(amounts) == 1 for amounts in components.values()):
                total = sum(next(iter(amounts)) for amounts in components.values())
                if total <= 9223372036854775807:
                    values[InvoiceField.GST] = [money_from_paise(total)]
        payload: dict[str, object] = {
            "document_id": ocr.document_id,
            "file_hash": "0" * 64,
            "evidence": tuple(evidence),
        }
        for field, choices in values.items():
            unique = set(choices)
            value = next(iter(unique)) if len(unique) == 1 else None
            if field != InvoiceField.CURRENCY or value == "INR":
                payload[field.value] = value
        return InvoiceCandidate.model_validate(payload)


def review_candidate(
    candidate: InvoiceCandidate, ocr: OcrResult | None, attempts: tuple[ProviderAttempt, ...] = ()
) -> ExtractionResult:
    try:
        invoice = Invoice.model_validate(candidate.model_dump())
    except ValidationError:
        issues = tuple(
            AuditIssue(
                code=IssueCode.MISSING_EVIDENCE
                if not any(e.field == field for e in candidate.evidence)
                else IssueCode.CONFLICTING_EVIDENCE,
                field=field,
                message="Invoice extraction is incomplete or ambiguous.",
            )
            for field in InvoiceField
            if field != InvoiceField.VENDOR_GSTIN and getattr(candidate, field.value) is None
        )
        if ocr is not None and ocr.review_reasons:
            issues += (AuditIssue(code=IssueCode.MISSING_EVIDENCE, message=OCR_REVIEW_MESSAGE),)
        return ExtractionResult(
            candidate=candidate,
            invoice=None,
            issues=issues
            or (
                AuditIssue(
                    code=IssueCode.MISSING_EVIDENCE, message="Invoice data requires review."
                ),
            ),
            attempts=attempts,
        )
    checked = audit_invoice(invoice, DuplicateResult())
    review = [
        issue
        for issue in checked.issues
        if issue.code
        in {
            IssueCode.MISSING_EVIDENCE,
            IssueCode.CONFLICTING_EVIDENCE,
        }
    ]
    if ocr is not None and ocr.review_reasons:
        review.append(AuditIssue(code=IssueCode.MISSING_EVIDENCE, message=OCR_REVIEW_MESSAGE))
    return ExtractionResult(
        candidate=candidate, invoice=invoice, issues=tuple(review), attempts=attempts
    )


def cloud_text(ocr: OcrResult, candidate: InvoiceCandidate) -> str:
    """Transmit only parsed financial lines; no names, GSTIN/PAN, bank or free text."""
    allowed = {
        (item.source_page, item.source_line): item
        for item in candidate.evidence
        if item.field in _FINANCIAL
    }
    parts: list[str] = []
    for line in ocr.lines:
        item = allowed.get((line.page, line.line))
        if item is None:
            continue
        match = _LABEL.fullmatch(line.text)
        if match is None or _value(item.field, match[2]) is None:
            continue
        if item.field == InvoiceField.CURRENCY and match[2] != "INR":
            continue
        parts.append(f"[page={line.page},line={line.line}] {line.text}")
    return "\n".join(parts)[:32_000]


def _verified(cloud: InvoiceCandidate, local: InvoiceCandidate, ocr: OcrResult) -> bool:
    sources = {(line.page, line.line): line.text for line in ocr.lines}
    supplied = [
        field
        for field in InvoiceField
        if field.value in cloud.model_fields_set
        and field != InvoiceField.CURRENCY
        and getattr(cloud, field.value) is not None
    ]
    if not supplied:
        return False
    for field in supplied:
        value: object = getattr(cloud, field.value)
        if value != getattr(local, field.value):
            return False
        claims = [item for item in cloud.evidence if item.field == field]
        if not claims:
            return False
        for claim in claims:
            text = sources.get((claim.source_page, claim.source_line))
            if text is None or claim.text_span not in text:
                return False
            if not any(
                item.field == field
                and item.source_page == claim.source_page
                and item.source_line == claim.source_line
                and item.text_span == claim.text_span
                for item in local.evidence
            ):
                return False
    evidence = tuple(item for item in local.evidence if item.field not in supplied) + tuple(
        item for item in cloud.evidence if item.field in supplied
    )
    try:
        claimed = Invoice.model_validate(local.model_dump() | {"evidence": evidence})
    except ValidationError:
        return False
    return not any(
        issue.field in supplied
        and issue.code in {IssueCode.MISSING_EVIDENCE, IssueCode.CONFLICTING_EVIDENCE}
        for issue in audit_invoice(claimed, DuplicateResult()).issues
    )


async def extract_invoice(ocr: OcrResult, context: ExtractionContext) -> ExtractionResult:
    if len(ocr.text) > MAX_TEXT:
        empty = InvoiceCandidate(document_id=context.document_id, file_hash=context.file_hash)
        return ExtractionResult(
            candidate=empty,
            invoice=None,
            issues=(
                AuditIssue(
                    code=IssueCode.MISSING_EVIDENCE,
                    message="Extracted text exceeds the local extraction budget.",
                ),
            ),
        )
    local = (
        RegexExtractor()
        .from_ocr(ocr)
        .model_copy(
            update={
                "document_id": context.document_id,
                "file_hash": context.file_hash,
            }
        )
    )
    settings = context.settings
    if settings.provider_mode == ProviderMode.OFFLINE or not settings.cloud_text_consent:
        return review_candidate(local, ocr)
    attempts: list[ProviderAttempt] = []
    deadline = monotonic() + 8
    providers: tuple[tuple[Literal["gemini", "groq"], Provider | None, bool], ...] = (
        (
            "gemini",
            context.gemini
            or (GeminiProvider(settings.gemini_api_key) if settings.gemini_api_key else None),
            bool(settings.gemini_api_key),
        ),
        (
            "groq",
            context.groq
            or (GroqProvider(settings.groq_api_key) if settings.groq_api_key else None),
            bool(settings.groq_api_key),
        ),
    )
    for name, provider, has_key in providers:
        if not has_key or provider is None:
            attempts.append(ProviderAttempt(provider=name, outcome=AttemptOutcome.MISSING_KEY))
            continue
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        try:
            candidate = await asyncio.wait_for(
                provider.extract(cloud_text(ocr, local)), min(4, remaining)
            )
            if not _verified(candidate, local, ocr):
                raise ProviderFailure(AttemptOutcome.INVALID_EVIDENCE)
        except ProviderFailure as error:
            outcome = error.outcome
        except TimeoutError:
            outcome = AttemptOutcome.TIMEOUT
        except Exception:
            outcome = AttemptOutcome.UNAVAILABLE
        else:
            attempts.append(ProviderAttempt(provider=name, outcome=AttemptOutcome.SUCCESS))
            updates = {
                field.value: getattr(candidate, field.value)
                for field in InvoiceField
                if getattr(candidate, field.value) is not None and field != InvoiceField.CURRENCY
            }
            method = ExtractionMethod.GEMINI if name == "gemini" else ExtractionMethod.GROQ
            merged = InvoiceCandidate.model_validate(
                local.model_dump()
                | updates
                | {
                    "evidence": tuple(
                        item.model_copy(update={"extraction_method": method})
                        if item.field.value in updates
                        else item
                        for item in local.evidence
                    ),
                }
            )
            return review_candidate(merged, ocr, tuple(attempts))
        attempts.append(ProviderAttempt(provider=name, outcome=outcome))
    attempts.append(ProviderAttempt(provider="regex", outcome=AttemptOutcome.SUCCESS))
    return review_candidate(local, ocr, tuple(attempts))
