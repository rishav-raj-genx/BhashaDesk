"""Golden product SOP and real ledger fixtures; no registration/approval proof."""

from __future__ import annotations

import hashlib
import string
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError
from test_store import commit_fixture_ledger, prepare

from bhashadesk.errors import ConflictError
from bhashadesk.gstin import ALPHABET, GstinReason, gstin_check_digit, validate_gstin
from bhashadesk.models import (
    AuditStatus,
    DuplicateResult,
    ExtractionMethod,
    FieldEvidence,
    Invoice,
    InvoiceField,
    IssueCode,
    money_from_paise,
    money_to_paise,
)
from bhashadesk.policy import audit_invoice, normalize_invoice_number
from bhashadesk.store import Store

# Synthetic state 99 is deliberate; sop-v1 checks syntax/checksum, not allocation.
SYNTHETIC_GSTIN = "99AAAAA0000A1ZR"


def invoice(**updates: object) -> Invoice:
    values: dict[str, object] = {
        "document_id": uuid4(),
        "file_hash": "a" * 64,
        "vendor_name": "Synthetic Vendor",
        "vendor_gstin": SYNTHETIC_GSTIN,
        "invoice_number": "SYN-2042",
        "invoice_date": "2026-01-01",
        "subtotal": "1200.00",
        "gst": "216.00",
        "total": "1416.00",
        "currency": "INR",
    }
    values.update(updates)
    if "evidence" not in values:
        values["evidence"] = tuple(
            FieldEvidence(
                field=field,
                source_page=1,
                source_line=index + 1,
                text_span=f"{field.value}: {values[field.value]}",
                extraction_method=ExtractionMethod.PDF_TEXT,
            )
            for index, field in enumerate(InvoiceField)
            if values[field.value] is not None
        )
    return Invoice.model_validate(values)


def codes(source: Invoice, duplicate: DuplicateResult | None = None) -> tuple[IssueCode, ...]:
    return tuple(
        issue.code for issue in audit_invoice(source, duplicate or DuplicateResult()).issues
    )


def replace_evidence(source: Invoice, field: InvoiceField, spans: tuple[str, ...]) -> Invoice:
    kept = tuple(item for item in source.evidence if item.field != field)
    additional = tuple(
        FieldEvidence(
            field=field,
            source_page=1,
            source_line=20 + index,
            text_span=span,
            extraction_method=ExtractionMethod.PDF_TEXT,
        )
        for index, span in enumerate(spans)
    )
    return source.model_copy(update={"evidence": kept + additional})


def test_gstin_golden_and_wrong_checksum() -> None:
    # Independent published vector, not generated with the production helper:
    # https://github.com/cbsshekhawat18-lab/indian-pii#11-gstin--checksum-mod-36--state-code
    assert gstin_check_digit("27AAPFU0939F1Z") == "V"
    assert validate_gstin("27AAPFU0939F1ZV").valid
    assert validate_gstin("27AAPFU0939F1ZX").reason == GstinReason.CHECKSUM
    # Hand-worked products for 99AAAAA0000A1Z:
    # 9,18,10,20,10,20,10,0,0,0,0,20,1,70 -> folded sum 153 -> check R.
    assert gstin_check_digit("99AAAAA0000A1Z") == "R"
    assert validate_gstin(SYNTHETIC_GSTIN).valid


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("", GstinReason.EMPTY),
        ("  ", GstinReason.EMPTY),
        ("99AAAAA0000A1Z", GstinReason.FORMAT),
        (SYNTHETIC_GSTIN + "R", GstinReason.FORMAT),
        ("9AAAAAA0000A1ZR", GstinReason.FORMAT),
        ("99AAAAA0000A0ZR", GstinReason.FORMAT),
        ("99AAAAA0000A1XR", GstinReason.FORMAT),
        ("99AAAAA0000A1Z!", GstinReason.FORMAT),
        ("99AAAAA0000A1ZR\nX", GstinReason.FORMAT),
        ("\uff19\uff19AAAAA0000A1ZR", GstinReason.FORMAT),
        ("99AAAAA0000A1ZA", GstinReason.CHECKSUM),
    ],
)
def test_gstin_format_matrix(value: str, reason: GstinReason) -> None:
    result = validate_gstin(value)
    assert not result.valid and result.reason == reason


def test_gstin_normalization_and_prefix_validation() -> None:
    result = validate_gstin(" 99aaaaa0000a1zr \n")
    assert result.valid and result.normalized == SYNTHETIC_GSTIN
    for prefix in ("", "99aaaaa0000a1z", "99AAAAA0000A0Z", SYNTHETIC_GSTIN):
        with pytest.raises(ValueError):
            gstin_check_digit(prefix)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("  \uff41\uff42-\uff10\uff11  ", "AB-01"),
        (" ab/01 ", "AB/01"),
        (" AB.01 ", "AB.01"),
    ],
)
def test_invoice_number_normalization_preserves_punctuation(value: str, expected: str) -> None:
    assert normalize_invoice_number(value) == expected
    assert invoice(invoice_number=value).normalized_invoice_number == expected
    assert normalize_invoice_number(expected) == expected


@pytest.mark.parametrize(
    ("total", "gstin", "expected"),
    [
        ("2499.99", None, ()),
        ("2500.00", None, (IssueCode.GSTIN_REQUIRED,)),
        ("2500.01", None, (IssueCode.GSTIN_REQUIRED,)),
        ("14999.99", SYNTHETIC_GSTIN, ()),
        ("15000.00", SYNTHETIC_GSTIN, ()),
        ("15000.01", SYNTHETIC_GSTIN, (IssueCode.BILL_CAP_EXCEEDED,)),
    ],
)
def test_golden_policy_boundaries(
    total: str,
    gstin: str | None,
    expected: tuple[IssueCode, ...],
) -> None:
    source = invoice(subtotal=total, gst="0.00", total=total, vendor_gstin=gstin)
    result = audit_invoice(source, DuplicateResult())
    assert tuple(issue.code for issue in result.issues) == expected
    assert result.status == (AuditStatus.BLOCKED if expected else AuditStatus.PASS)


@pytest.mark.parametrize(
    ("total", "expected"),
    [
        ("1416.00", ()),
        ("1415.01", ()),
        ("1415.00", ()),
        ("1414.99", (IssueCode.ARITHMETIC_MISMATCH,)),
        ("1416.99", ()),
        ("1417.00", ()),
        ("1417.01", (IssueCode.ARITHMETIC_MISMATCH,)),
    ],
)
def test_golden_arithmetic_boundaries(total: str, expected: tuple[IssueCode, ...]) -> None:
    assert codes(invoice(total=total)) == expected


def test_gstin_always_validated_and_issues_accumulate() -> None:
    assert codes(invoice(vendor_gstin="99AAAAA0000A1ZA")) == (IssueCode.GSTIN_INVALID,)
    assert codes(
        invoice(subtotal="1200.00", gst="216.00", total="15000.01", vendor_gstin=None)
    ) == (
        IssueCode.ARITHMETIC_MISMATCH,
        IssueCode.BILL_CAP_EXCEEDED,
        IssueCode.GSTIN_REQUIRED,
    )
    assert codes(
        invoice(subtotal="1200.00", gst="216.00", total="15000.01", vendor_gstin="99AAAAA0000A1ZA")
    ) == (
        IssueCode.ARITHMETIC_MISMATCH,
        IssueCode.BILL_CAP_EXCEEDED,
        IssueCode.GSTIN_INVALID,
    )


def test_missing_and_conflicting_evidence_cannot_pass() -> None:
    missing = invoice(evidence=())
    result = audit_invoice(missing, DuplicateResult())
    assert result.status == AuditStatus.NEEDS_REVIEW
    assert len(result.issues) == len(InvoiceField)
    assert {issue.code for issue in result.issues} == {IssueCode.MISSING_EVIDENCE}
    for field, span in (
        (InvoiceField.TOTAL, "Total: 1400.00"),
        (InvoiceField.INVOICE_NUMBER, "Invoice: OTHER-2042"),
        (InvoiceField.GST, "GST: unknown"),
        (InvoiceField.CURRENCY, "Currency: USD"),
    ):
        result = audit_invoice(replace_evidence(invoice(), field, (span,)), DuplicateResult())
        assert result.status == AuditStatus.NEEDS_REVIEW
        assert tuple(issue.code for issue in result.issues) == (IssueCode.CONFLICTING_EVIDENCE,)
    guessed_zero = replace_evidence(invoice(gst="0.00", total="1200.00"), InvoiceField.GST, ())
    assert audit_invoice(guessed_zero, DuplicateResult()).status == AuditStatus.NEEDS_REVIEW


@pytest.mark.parametrize(
    ("field", "span"),
    [
        (InvoiceField.INVOICE_NUMBER, "SYN-2042 OTHER-2042"),
        (InvoiceField.INVOICE_NUMBER, "Invoice: SYN-20420"),
        (InvoiceField.TOTAL, "Total: 1416.00 -2.00"),
        (InvoiceField.TOTAL, "Total: 1416.00 NaN"),
        (InvoiceField.GST, "GST: 216.00 -2.00"),
        (InvoiceField.GST, "GST: 216.00 Infinity"),
        (InvoiceField.GST, "GST: -216.00"),
        (InvoiceField.GST, "GST: 216.001"),
        (InvoiceField.VENDOR_GSTIN, "GSTIN: 99AAAAA0000A1ZR or OTHER"),
    ],
)
def test_ambiguous_span_cannot_support_a_field(field: InvoiceField, span: str) -> None:
    result = audit_invoice(replace_evidence(invoice(), field, (span,)), DuplicateResult())
    assert result.status == AuditStatus.NEEDS_REVIEW
    assert any(issue.code == IssueCode.CONFLICTING_EVIDENCE for issue in result.issues)


def test_null_gstin_conflicts_with_attached_gstin_evidence() -> None:
    source = replace_evidence(
        invoice(vendor_gstin=None), InvoiceField.VENDOR_GSTIN, ("GSTIN: 99AAAAA0000A1ZR",)
    )
    assert codes(source) == (IssueCode.CONFLICTING_EVIDENCE,)


def test_inr_symbol_grouping_and_devanagari_money_evidence() -> None:
    source = replace_evidence(invoice(), InvoiceField.CURRENCY, ("₹",))
    source = replace_evidence(source, InvoiceField.TOTAL, ("Total: ₹ १,४१६.\u0966\u0966",))
    assert codes(source) == ()


def test_invoice_number_evidence_keeps_devanagari_identifier_distinct() -> None:
    source = invoice(invoice_number="SYN-123")
    source = replace_evidence(source, InvoiceField.INVOICE_NUMBER, ("Invoice: SYN-१२३",))
    assert codes(source) == (IssueCode.CONFLICTING_EVIDENCE,)


@pytest.mark.parametrize(
    "spans",
    [
        ("CGST: 108.00", "SGST: 108.00"),
        ("IGST: 216.00",),
        ("GST: 216.00", "CGST: 108.00", "SGST: 108.00"),
        ("GST: 216.00", "CGST: 108.00"),
        ("CGST: 100.00", "SGST: 100.00", "IGST: 16.00"),
        ("CGST: 108.00", "SGST: 108.00", "SGST: 108.00"),
        ("CGST (9%): 108.00; SGST (9%): 108.00",),
    ],
)
def test_gst_aggregate_is_used_once(spans: tuple[str, ...]) -> None:
    source = replace_evidence(invoice(), InvoiceField.GST, spans)
    assert codes(source) == ()


@pytest.mark.parametrize(
    "spans",
    [
        ("CGST: 108.00",),
        ("GST: 0.00",),
        ("GST: 216.00", "CGST: 100.00", "SGST: 100.00"),
        ("GST: 216.00", "CGST: 217.00"),
        ("CGST: 108.00", "CGST: 100.00", "SGST: 108.00"),
        ("GST: 216.00; Other: 99.00",),
        ("216.00 432.00",),
    ],
)
def test_ambiguous_or_conflicting_tax_requires_review(spans: tuple[str, ...]) -> None:
    result = audit_invoice(replace_evidence(invoice(), InvoiceField.GST, spans), DuplicateResult())
    assert result.status == AuditStatus.NEEDS_REVIEW
    assert tuple(issue.code for issue in result.issues) == (IssueCode.CONFLICTING_EVIDENCE,)


def test_unsupported_registration_format_requires_review() -> None:
    result = audit_invoice(invoice(vendor_gstin="UNSUPPORTED-REGISTRATION"), DuplicateResult())
    assert result.status == AuditStatus.NEEDS_REVIEW
    assert tuple(issue.code for issue in result.issues) == (
        IssueCode.GSTIN_INVALID,
        IssueCode.UNSUPPORTED_GSTIN_FORMAT,
    )


def test_review_does_not_hide_other_violations() -> None:
    source = invoice(
        subtotal="1200.00", gst="216.00", total="15000.01", vendor_gstin="99AAAAA0000A1ZA"
    )
    source = replace_evidence(source, InvoiceField.GST, ())
    duplicate = DuplicateResult(file_matches=(uuid4(),), invoice_matches=(uuid4(),))
    result = audit_invoice(source, duplicate)
    assert result.status == AuditStatus.NEEDS_REVIEW
    assert tuple(issue.code for issue in result.issues) == (
        IssueCode.ARITHMETIC_MISMATCH,
        IssueCode.BILL_CAP_EXCEEDED,
        IssueCode.DUPLICATE_FILE,
        IssueCode.DUPLICATE_INVOICE,
        IssueCode.GSTIN_INVALID,
        IssueCode.MISSING_EVIDENCE,
    )


@pytest.fixture
def store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "policy.sqlite3")
    store.initialize()
    return store


def test_duplicate_hash_and_vendor_invoice(store: Store) -> None:
    committed = prepare(
        store,
        invoice_number="  \uff53\uff59\uff4e-\uff12\uff10\uff14\uff12 ",
        gstin=SYNTHETIC_GSTIN,
    )
    commit_fixture_ledger(store, committed)
    workspace = committed.document.workspace_id
    # Altered bytes still match the normalized GSTIN/invoice pair.
    duplicates = store.find_duplicates(workspace, "b" * 64, " 99aaaaa0000a1zr ", "syn-2042")
    assert duplicates.invoice_matches == (committed.ledger_id,) and not duplicates.file_matches
    assert codes(invoice(file_hash="b" * 64), duplicates) == (IssueCode.DUPLICATE_INVOICE,)
    # Identical bytes cannot evade detection by changing the displayed invoice.
    duplicates = store.find_duplicates(workspace, "a" * 64, SYNTHETIC_GSTIN, "OTHER")
    assert duplicates.file_matches == (committed.ledger_id,) and not duplicates.invoice_matches
    assert codes(invoice(invoice_number="OTHER"), duplicates) == (IssueCode.DUPLICATE_FILE,)
    duplicates = store.find_duplicates(workspace, "a" * 64, SYNTHETIC_GSTIN, "SYN-2042")
    assert codes(invoice(), duplicates) == (IssueCode.DUPLICATE_FILE, IssueCode.DUPLICATE_INVOICE)
    foreign = store.find_duplicates(uuid4(), "a" * 64, SYNTHETIC_GSTIN, "SYN-2042")
    assert foreign == DuplicateResult() and codes(invoice(), foreign) == ()
    conflicting = prepare(store, workspace, "b" * 64, "syn-2042", SYNTHETIC_GSTIN)
    with pytest.raises(ConflictError):
        commit_fixture_ledger(store, conflicting)


def test_null_gstin_uses_hash_only_and_uncommitted_documents_do_not_dedup(store: Store) -> None:
    first = prepare(store, invoice_number="SYN-2042", gstin=None)
    workspace = first.document.workspace_id
    assert store.find_duplicates(workspace, "a" * 64, None, "SYN-2042") == DuplicateResult()
    commit_fixture_ledger(store, first)
    altered = store.find_duplicates(workspace, "b" * 64, None, "SYN-2042")
    assert altered == DuplicateResult() and codes(invoice(vendor_gstin=None), altered) == ()
    exact = store.find_duplicates(workspace, "a" * 64, None, "SYN-2042")
    assert exact.file_matches == (first.ledger_id,) and not exact.invoice_matches
    assert codes(invoice(vendor_gstin=None), exact) == (IssueCode.DUPLICATE_FILE,)
    second = prepare(store, workspace, "b" * 64, "SYN-2042", None)
    commit_fixture_ledger(store, second)
    foreign = store.find_duplicates(uuid4(), "a" * 64, None, "SYN-2042")
    assert foreign == DuplicateResult()


def test_null_gstin_never_invents_a_vendor_pair() -> None:
    duplicates = DuplicateResult(invoice_matches=(uuid4(),))
    assert codes(invoice(vendor_gstin=None), duplicates) == ()


@pytest.mark.parametrize(
    "value",
    [
        "NaN",
        "Infinity",
        "-0.01",
        "-0.00",
        "1.001",
        "1.000",
        "1e3",
        " 1.00",
        "+1.00",
        1.0,
        1,
        True,
        None,
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-0.01"),
        Decimal("1.001"),
        "92233720368547758.08",
    ],
)
@pytest.mark.parametrize("field", ["subtotal", "gst", "total"])
def test_nonfinite_negative_overprecision_money_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        invoice(**{field: value})


def test_inr_only_and_missing_amounts_rejected() -> None:
    with pytest.raises(ValidationError):
        invoice(currency="USD")
    for field in ("subtotal", "gst", "total"):
        values = invoice().model_dump()
        del values[field]
        with pytest.raises(ValidationError):
            Invoice.model_validate(values)


@given(st.text(alphabet=string.ascii_uppercase + string.digits, min_size=1, max_size=20))
def test_invoice_normalization_is_idempotent(value: str) -> None:
    assert normalize_invoice_number(normalize_invoice_number(value)) == normalize_invoice_number(
        value
    )


@given(st.integers(min_value=0, max_value=9223372036854775807))
def test_money_and_arithmetic_are_independent_of_decimal_context(paise: int) -> None:
    with localcontext() as context:
        context.prec = 2
        amount = money_from_paise(paise)
        assert money_to_paise(amount) == paise
        source = invoice(subtotal=amount, gst="0.00", total=amount)
        expected = (IssueCode.BILL_CAP_EXCEEDED,) if paise > 1_500_000 else ()
        assert codes(source) == expected


@given(st.integers(min_value=0, max_value=35))
def test_every_wrong_check_character_is_rejected(index: int) -> None:
    candidate = SYNTHETIC_GSTIN[:14] + ALPHABET[index]
    assert validate_gstin(candidate).valid == (ALPHABET[index] == "R")


@given(st.integers(min_value=0, max_value=13), st.integers(min_value=1, max_value=35))
def test_single_character_checksum_mutations_are_rejected(position: int, offset: int) -> None:
    old = ALPHABET.index(SYNTHETIC_GSTIN[position])
    mutated = (
        SYNTHETIC_GSTIN[:position] + ALPHABET[(old + offset) % 36] + SYNTHETIC_GSTIN[position + 1 :]
    )
    assert not validate_gstin(mutated).valid


def test_source_identity_and_decisions_are_stable() -> None:
    source = invoice(vendor_gstin=" 99aaaaa0000a1zr ", invoice_date=date(2026, 1, 1))
    before = hashlib.sha256(source.model_dump_json().encode()).hexdigest()
    first = audit_invoice(source, DuplicateResult())
    second = audit_invoice(source, DuplicateResult())
    assert first.status == second.status == AuditStatus.PASS
    assert first.issues == second.issues == () and first.invoice == second.invoice == source
    assert first.document_id == source.document_id and first.policy_version == "sop-v1"
    assert before == hashlib.sha256(source.model_dump_json().encode()).hexdigest()
