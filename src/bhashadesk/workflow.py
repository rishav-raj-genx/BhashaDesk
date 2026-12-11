"""Owner-bound document audits and revision-checked human corrections.

The transport must authenticate an operator session before calling correct_fields;
MCP scopes never establish operator authority. These methods do not issue tickets.
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from uuid import UUID, uuid4

from bhashadesk.errors import ConflictError, DomainError, ValidationError
from bhashadesk.extraction import (
    OCR_REVIEW_MESSAGE,
    ExtractionContext,
    ExtractionResult,
    extract_invoice,
    review_candidate,
)
from bhashadesk.models import (
    AuditIssue,
    AuditRecord,
    AuditResult,
    AuditStatus,
    DocumentRecord,
    DuplicateResult,
    ExtractionMethod,
    FieldEvidence,
    InvoiceCandidate,
    InvoiceCorrection,
    InvoiceField,
    IssueCode,
    Principal,
)
from bhashadesk.ocr import MAX_BYTES, OcrEngine
from bhashadesk.policy import audit_invoice
from bhashadesk.providers import Provider
from bhashadesk.settings import Settings
from bhashadesk.store import Store, audit_digest


def _check_source(document: DocumentRecord) -> None:
    try:
        with document.stored_path.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
        if (
            len(data) != document.size_bytes
            or hashlib.sha256(data).hexdigest() != document.file_hash
        ):
            raise DomainError(
                "DOCUMENT_CHANGED", "Stored document bytes do not match their registered hash."
            )
    except OSError:
        raise DomainError("DOCUMENT_UNAVAILABLE", "Stored document is unavailable.") from None


def _audit(result: ExtractionResult, duplicate: DuplicateResult, revision: int) -> AuditResult:
    if result.invoice is not None:
        audit = audit_invoice(result.invoice, duplicate)
        issues = list(audit.issues)
    else:
        issues = []
        audit = AuditResult(
            audit_id=uuid4(),
            document_id=result.candidate.document_id,
            revision=revision,
            status=AuditStatus.NEEDS_REVIEW,
            invoice=None,
            issues=result.issues,
            created_at=datetime.now(UTC),
        )
        if duplicate.file_matches:
            issues.append(
                AuditIssue(
                    code=IssueCode.DUPLICATE_FILE,
                    message="Identical file is already committed in this workspace.",
                )
            )
    for issue in result.issues:
        if issue not in issues:
            issues.append(issue)
    ordered = tuple(
        sorted(
            issues,
            key=lambda item: (
                item.code.value,
                item.field.value if item.field else "",
                item.message,
            ),
        )
    )
    status = AuditStatus.NEEDS_REVIEW if result.issues else audit.status
    return AuditResult.model_validate(
        audit.model_dump()
        | {
            "revision": revision,
            "issues": ordered,
            "status": status,
            "candidate": result.candidate,
            "provider_attempts": result.attempts,
        }
    )


class WorkflowService:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        *,
        ocr: OcrEngine | None = None,
        gemini: Provider | None = None,
        groq: Provider | None = None,
    ) -> None:
        self.store, self.settings = store, settings
        self.ocr = ocr or OcrEngine(settings)
        self.gemini, self.groq = gemini, groq

    def _load(
        self, principal: Principal, document_id: UUID
    ) -> tuple[DocumentRecord, AuditRecord | None]:
        document = self.store.get_document(principal, document_id)
        return document, self.store.latest_audit(principal, document_id)

    def _persist(
        self,
        principal: Principal,
        document: DocumentRecord,
        result: ExtractionResult,
        expected_revision: int,
    ) -> AuditResult:
        duplicate = self.store.find_duplicates(
            principal.workspace_id,
            document.file_hash,
            result.candidate.vendor_gstin,
            result.candidate.invoice_number or "",
        )
        audit = _audit(result, duplicate, expected_revision + 1)
        self.store.persist_audit(
            AuditRecord(
                workspace_id=principal.workspace_id,
                subject=principal.subject,
                client_id=principal.client_id,
                audit_hash=audit_digest(audit),
                audit=audit,
            ),
            expected_revision=expected_revision,
            invalidate_pending=True,
        )
        return audit

    async def audit_document(self, principal: Principal, document_id: UUID) -> AuditResult:
        document, latest = await asyncio.to_thread(self._load, principal, document_id)
        await asyncio.to_thread(_check_source, document)
        ocr = await self.ocr.extract(document.stored_path, document.media_type)
        await asyncio.to_thread(_check_source, document)
        result = await extract_invoice(
            ocr,
            ExtractionContext(
                settings=self.settings,
                document_id=document_id,
                file_hash=document.file_hash,
                gemini=self.gemini,
                groq=self.groq,
            ),
        )
        return await asyncio.to_thread(
            self._persist, principal, document, result, latest.audit.revision if latest else 0
        )

    async def correct_fields(
        self,
        principal: Principal,
        document_id: UUID,
        patch: InvoiceCorrection,
        expected_revision: int,
    ) -> AuditResult:
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValidationError()
        document, latest = await asyncio.to_thread(self._load, principal, document_id)
        if latest is None or latest.audit.revision != expected_revision:
            raise ConflictError()
        previous = latest.audit.candidate or latest.audit.invoice
        if previous is None:
            raise DomainError("AUDIT_REQUIRED", "Audit the document before correcting fields.")
        changes: dict[str, object] = patch.model_dump(exclude_unset=True)
        evidence = [item for item in previous.evidence if item.field.value not in changes]
        for index, (name, value) in enumerate(changes.items()):
            if value is not None:
                evidence.append(
                    FieldEvidence(
                        field=InvoiceField(name),
                        source_page=1,
                        source_line=index + 1,
                        text_span=str(value),
                        extraction_method=ExtractionMethod.HUMAN,
                    )
                )
        candidate = InvoiceCandidate.model_validate(
            previous.model_dump()
            | changes
            | {
                "document_id": document_id,
                "file_hash": document.file_hash,
                "evidence": tuple(evidence),
            }
        )
        result = review_candidate(candidate, None)
        required = set(InvoiceField) - (
            {InvoiceField.VENDOR_GSTIN} if candidate.vendor_gstin is None else set()
        )
        confirmed = {
            item.field
            for item in candidate.evidence
            if item.extraction_method == ExtractionMethod.HUMAN
        }
        old_ocr_review = tuple(
            issue for issue in latest.audit.issues if issue.message == OCR_REVIEW_MESSAGE
        )
        if old_ocr_review and not required.issubset(confirmed):
            result = result.model_copy(update={"issues": result.issues + old_ocr_review})
        return await asyncio.to_thread(
            self._persist, principal, document, result, expected_revision
        )
