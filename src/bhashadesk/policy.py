"""sop-v1 product decisions. Extraction verifies source provenance before this call.

This auditor checks consistency of attached field spans, not source authenticity.
DuplicateResult must come from Store.find_duplicates with a trusted workspace.
Without GSTIN, only file-hash dedup is reliable. Prechecks never replace the
ledger's final uniqueness constraints. A checksum is not registration evidence.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from bhashadesk.gstin import GstinReason, validate_gstin
from bhashadesk.models import (
    AuditIssue,
    AuditResult,
    AuditStatus,
    DuplicateResult,
    FieldEvidence,
    Invoice,
    InvoiceField,
    IssueCode,
    money_to_paise,
    parse_money,
)

_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_AMOUNT_TEXT = (
    r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,2}(?:,[0-9]{2})*,[0-9]{3})"
    r"(?:\.[0-9]+)?"
)
_AMOUNT = re.compile(r"(?<![\w.,+\-])(" + _AMOUNT_TEXT + r")(?![\w.,%])")
_TAX = re.compile(
    r"\b(CGST|SGST|IGST|GST|TOTAL\s+TAX|TAX)\b"
    r"(?:\s*\([0-9]+(?:\.[0-9]+)?\s*%\))?\s*[:=]?\s*"
    r"(?:INR\s*|RS\.?\s*|₹\s*)?(" + _AMOUNT_TEXT + r")(?![\w.,%])"
)
_MONEY_FIELDS = (InvoiceField.SUBTOTAL, InvoiceField.GST, InvoiceField.TOTAL)
_REVIEW_CODES = frozenset(
    {
        IssueCode.MISSING_EVIDENCE,
        IssueCode.CONFLICTING_EVIDENCE,
        IssueCode.UNSUPPORTED_GSTIN_FORMAT,
    }
)
_TEXT_LABELS = {
    InvoiceField.VENDOR_NAME: r"(?:VENDOR|SUPPLIER)(?:[_\s]+NAME)?",
    InvoiceField.VENDOR_GSTIN: r"(?:VENDOR[_\s]+)?GSTIN",
    InvoiceField.INVOICE_NUMBER: r"INVOICE(?:[_\s]+(?:NUMBER|NO\.?))?",
    InvoiceField.INVOICE_DATE: r"(?:INVOICE[_\s]+)?DATE",
    InvoiceField.CURRENCY: r"CURRENCY",
}
_NUMERIC_REMAINDER = re.compile(r"[0-9]|\b(?:NAN|INF(?:INITY)?)\b")


def normalize_invoice_number(value: str) -> str:
    return unicodedata.normalize("NFKC", value.strip()).upper()


def _normalized(value: str) -> str:
    return unicodedata.normalize("NFKC", value).upper().translate(_DIGITS)


def _paise(value: str) -> int:
    return money_to_paise(parse_money(value.replace(",", "")))


def _amounts(text: str) -> tuple[int, ...]:
    try:
        text = _normalized(text)
        matches = tuple(_AMOUNT.finditer(text))
        if _NUMERIC_REMAINDER.search(_AMOUNT.sub("", text)):
            return ()
        return tuple(_paise(match[1]) for match in matches)
    except ValueError:
        return ()


def _gst_matches(evidence: tuple[FieldEvidence, ...], expected: int) -> bool:
    totals: set[int] = set()
    components: dict[str, set[int]] = {}
    for item in evidence:
        text = _normalized(item.text_span)
        matches = tuple(_TAX.finditer(text))
        if not matches:
            amounts = _amounts(text)
            if len(amounts) != 1:
                return False
            totals.add(amounts[0])
            continue
        try:
            for match in matches:
                name, amount = match[1], _paise(match[2])
                if name in {"CGST", "SGST", "IGST"}:
                    components.setdefault(name, set()).add(amount)
                else:
                    totals.add(amount)
        except ValueError:
            return False
        # Every amount must belong to a supported tax label, not another value.
        residual = _TAX.sub("", text)
        if _NUMERIC_REMAINDER.search(residual):
            return False
    if any(len(values) != 1 for values in components.values()):
        return False
    if components:
        component_total = sum(next(iter(values)) for values in components.values())
        if ("CGST" in components) != ("SGST" in components):
            if not totals or component_total > expected:
                return False
        else:
            totals.add(component_total)
    return totals == {expected}


def _text_matches(field: InvoiceField, span: str, invoice: Invoice) -> bool:
    values = {
        InvoiceField.VENDOR_NAME: invoice.vendor_name.strip(),
        InvoiceField.VENDOR_GSTIN: invoice.vendor_gstin or "",
        InvoiceField.INVOICE_NUMBER: normalize_invoice_number(invoice.invoice_number),
        InvoiceField.INVOICE_DATE: invoice.invoice_date.isoformat(),
        InvoiceField.CURRENCY: "INR",
    }
    if field == InvoiceField.INVOICE_NUMBER:
        text = normalize_invoice_number(span)
        value = normalize_invoice_number(values[field])
    else:
        text, value = span.strip().upper(), values[field].strip().upper()
    expected = r"(?:INR|₹)" if field == InvoiceField.CURRENCY else re.escape(value)
    return bool(
        value
        and re.fullmatch(
            r"(?:" + _TEXT_LABELS[field] + r"\s*[:#=]?\s*)?" + expected,
            text,
        )
    )


def _evidence_issues(invoice: Invoice) -> list[AuditIssue]:
    issues: list[AuditIssue] = []
    for field in InvoiceField:
        evidence = tuple(item for item in invoice.evidence if item.field == field)
        if field == InvoiceField.VENDOR_GSTIN and invoice.vendor_gstin is None:
            if evidence:
                issues.append(
                    AuditIssue(
                        code=IssueCode.CONFLICTING_EVIDENCE,
                        field=field,
                        message="GSTIN evidence conflicts with the absent invoice GSTIN.",
                        evidence=evidence,
                    )
                )
            continue
        if not evidence or any(not item.text_span.strip() for item in evidence):
            issues.append(
                AuditIssue(
                    code=IssueCode.MISSING_EVIDENCE,
                    field=field,
                    message="A required field has no usable evidence.",
                    evidence=evidence,
                )
            )
            continue
        if field == InvoiceField.GST:
            matches = _gst_matches(evidence, money_to_paise(invoice.gst))
        elif field in _MONEY_FIELDS:
            expected = money_to_paise(
                invoice.subtotal if field == InvoiceField.SUBTOTAL else invoice.total
            )
            matches = all(_amounts(item.text_span) == (expected,) for item in evidence)
        else:
            matches = all(_text_matches(field, item.text_span, invoice) for item in evidence)
        if not matches:
            issues.append(
                AuditIssue(
                    code=IssueCode.CONFLICTING_EVIDENCE,
                    field=field,
                    message="Field evidence is ambiguous or conflicts with its value.",
                    evidence=evidence,
                )
            )
    return issues


def audit_invoice(
    invoice: Invoice,
    duplicate: DuplicateResult,
    *,
    policy_version: Literal["sop-v1"] = "sop-v1",
) -> AuditResult:
    # Revalidate a dumped model: model_copy/model_construct can bypass validation.
    invoice = Invoice.model_validate(invoice.model_dump())
    subtotal, gst, total = (
        money_to_paise(invoice.subtotal),
        money_to_paise(invoice.gst),
        money_to_paise(invoice.total),
    )
    issues = _evidence_issues(invoice)
    if invoice.vendor_gstin is None:
        if total >= 250_000:
            issues.append(
                AuditIssue(
                    code=IssueCode.GSTIN_REQUIRED,
                    field=InvoiceField.VENDOR_GSTIN,
                    message="Bills of INR 2500.00 or more require GSTIN.",
                )
            )
    else:
        validation = validate_gstin(invoice.vendor_gstin)
        if not validation.valid:
            issues.append(
                AuditIssue(
                    code=IssueCode.GSTIN_INVALID,
                    field=InvoiceField.VENDOR_GSTIN,
                    message="Supplied GSTIN fails regular-format or Mod-36 validation.",
                )
            )
            if validation.reason == GstinReason.FORMAT:
                issues.append(
                    AuditIssue(
                        code=IssueCode.UNSUPPORTED_GSTIN_FORMAT,
                        field=InvoiceField.VENDOR_GSTIN,
                        message="Malformed or unsupported registration format requires review.",
                    )
                )
    if abs(subtotal + gst - total) > 100:
        issues.append(
            AuditIssue(
                code=IssueCode.ARITHMETIC_MISMATCH,
                field=InvoiceField.TOTAL,
                message="Subtotal plus aggregate GST differs from total by more than INR 1.00.",
            )
        )
    if total > 1_500_000:
        issues.append(
            AuditIssue(
                code=IssueCode.BILL_CAP_EXCEEDED,
                field=InvoiceField.TOTAL,
                message="Bill exceeds the INR 15000.00 cap.",
            )
        )
    if duplicate.file_matches:
        issues.append(
            AuditIssue(
                code=IssueCode.DUPLICATE_FILE,
                message="Identical file is already committed in this workspace.",
            )
        )
    if invoice.vendor_gstin is not None and duplicate.invoice_matches:
        issues.append(
            AuditIssue(
                code=IssueCode.DUPLICATE_INVOICE,
                field=InvoiceField.INVOICE_NUMBER,
                message="Vendor GSTIN and normalized invoice number are already committed.",
            )
        )
    ordered = tuple(
        sorted(
            issues, key=lambda issue: (issue.code.value, issue.field.value if issue.field else "")
        )
    )
    status = (
        AuditStatus.NEEDS_REVIEW
        if any(issue.code in _REVIEW_CODES for issue in ordered)
        else AuditStatus.BLOCKED
        if ordered
        else AuditStatus.PASS
    )
    return AuditResult(
        audit_id=uuid4(),
        document_id=invoice.document_id,
        revision=1,
        policy_version=policy_version,
        status=status,
        invoice=invoice,
        issues=ordered,
        created_at=datetime.now(UTC),
    )
