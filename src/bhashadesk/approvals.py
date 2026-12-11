"""Durable approval state; every mutation owns one BEGIN IMMEDIATE transaction."""

from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from time import time
from typing import Literal
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr
from pydantic import ValidationError as ModelValidationError

from bhashadesk.errors import (
    AuthorizationError,
    ConfigurationError,
    ConflictError,
    DomainError,
    StorageError,
    ValidationError,
)
from bhashadesk.models import (
    ApprovalResult,
    AuditRecord,
    AuditStatus,
    DomainModel,
    DuplicateResult,
    LedgerEntry,
    OperatorPrincipal,
    OperatorTicket,
    Principal,
    ResumeResult,
    TicketPublic,
    TicketStatus,
    money_to_paise,
)
from bhashadesk.operator_auth import consume_rate, key_id, keyed_hash, require_operator
from bhashadesk.policy import audit_invoice
from bhashadesk.settings import Settings, _read_key
from bhashadesk.store import Store, _audit_record, _integer, _text


class _Envelope(DomainModel):
    code: SecretStr
    request_state: SecretStr


def _identity_key(value: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,256}", value):
        raise ValidationError()


def _public(row: sqlite3.Row) -> TicketPublic:
    return TicketPublic(
        ticket_id=UUID(_text(row, "ticket_id")),
        document_id=UUID(_text(row, "document_id")),
        audit_id=UUID(_text(row, "audit_id")),
        status=TicketStatus(_text(row, "status")),
        created_at=datetime.fromtimestamp(_integer(row, "created_at"), UTC),
        expires_at=datetime.fromtimestamp(_integer(row, "expires_at"), UTC),
        attempts=_integer(row, "attempts"),
    )


def _row(connection: sqlite3.Connection, workspace: UUID, ticket_id: UUID) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM approval_tickets WHERE workspace_id=? AND ticket_id=?",
        (str(workspace), str(ticket_id)),
    ).fetchone()
    if not isinstance(row, sqlite3.Row):
        raise AuthorizationError()
    return row


def _owner(row: sqlite3.Row, principal: Principal) -> None:
    if (_text(row, "workspace_id"), _text(row, "subject"), _text(row, "client_id")) != (
        str(principal.workspace_id),
        principal.subject,
        principal.client_id,
    ):
        raise AuthorizationError()


def _terminal(
    connection: sqlite3.Connection, row: sqlite3.Row, status: TicketStatus
) -> sqlite3.Row:
    connection.execute(
        "UPDATE approval_tickets SET status=?,encrypted_code=NULL WHERE ticket_id=? AND "
        "status='PENDING'",
        (status.value, _text(row, "ticket_id")),
    )
    return _row(connection, UUID(_text(row, "workspace_id")), UUID(_text(row, "ticket_id")))


def _audit(connection: sqlite3.Connection, workspace: UUID, audit_id: UUID) -> AuditRecord:
    row = connection.execute(
        "SELECT workspace_id,subject,client_id,audit_hash,payload FROM audit_runs WHERE "
        "workspace_id=? AND audit_id=?",
        (str(workspace), str(audit_id)),
    ).fetchone()
    if row is None:
        raise AuthorizationError()
    return _audit_record(row)


def _eligible(connection: sqlite3.Connection, record: AuditRecord) -> bool:
    audit = record.audit
    latest = connection.execute(
        "SELECT max(revision) AS revision FROM audit_runs WHERE workspace_id=? AND document_id=?",
        (str(record.workspace_id), str(audit.document_id)),
    ).fetchone()
    return (
        latest is not None
        and _integer(latest, "revision") == audit.revision
        and audit.status == AuditStatus.PASS
        and audit.invoice is not None
        and audit_invoice(audit.invoice, DuplicateResult()).status == AuditStatus.PASS
    )


def _operation(record: AuditRecord, idempotency_key: str) -> str:
    import hashlib

    payload = {
        "operation": "submit_invoice",
        "workspace_id": str(record.workspace_id),
        "subject": record.subject,
        "client_id": record.client_id,
        "document_id": str(record.audit.document_id),
        "audit_id": str(record.audit.audit_id),
        "revision": record.audit.revision,
        "audit_hash": record.audit_hash,
        "policy_version": record.audit.policy_version,
        "idempotency_key": idempotency_key,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _aad(row: sqlite3.Row | dict[str, str | int]) -> bytes:
    fields = (
        "ticket_id",
        "workspace_id",
        "document_id",
        "audit_id",
        "audit_revision",
        "audit_hash",
        "policy_version",
        "subject",
        "client_id",
        "operation_digest",
        "idempotency_key",
        "created_at",
        "expires_at",
    )
    payload = {name: row[name] for name in fields}
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def _otp_hash(state_key: bytes, row: sqlite3.Row | dict[str, str | int], code: str) -> str:
    return keyed_hash(state_key, "approval-otp-v1", _aad(row).hex() + ":" + code)


def _ledger(connection: sqlite3.Connection, row: sqlite3.Row, record: AuditRecord) -> LedgerEntry:
    ledger = connection.execute(
        "SELECT ledger_id,created_at FROM ledger_entries WHERE ticket_id=? AND workspace_id=?",
        (_text(row, "ticket_id"), _text(row, "workspace_id")),
    ).fetchone()
    if ledger is None or record.audit.invoice is None:
        raise StorageError()
    return LedgerEntry(
        ledger_id=UUID(_text(ledger, "ledger_id")),
        workspace_id=record.workspace_id,
        ticket_id=UUID(_text(row, "ticket_id")),
        audit_id=record.audit.audit_id,
        subject=record.subject,
        client_id=record.client_id,
        idempotency_key=_text(row, "idempotency_key"),
        invoice=record.audit.invoice,
        created_at=datetime.fromtimestamp(_integer(ledger, "created_at"), UTC),
    )


class ApprovalService:
    def __init__(
        self, store: Store, settings: Settings, *, clock: Callable[[], float] = time
    ) -> None:
        self.store, self.settings, self._clock = store, settings, clock

    def _keys(self) -> tuple[bytes, bytes]:
        if self.settings.otp_key_file is None or self.settings.state_key_file is None:
            raise ConfigurationError("Configure distinct OTP encryption and request-state keys.")
        otp, state = _read_key(self.settings.otp_key_file), _read_key(self.settings.state_key_file)
        if hmac.compare_digest(otp, state):
            raise ConfigurationError("OTP and state keys must differ.")
        return otp, state

    def _principal(self, principal: Principal, write: bool = False) -> None:
        required = {"mcp:read", "mcp:write"} if write else {"mcp:read"}
        if (
            type(principal) is not Principal
            or principal.workspace_id not in self.settings.oauth_workspace_ids
            or not required.issubset(principal.scopes)
        ):
            raise AuthorizationError()

    def _operator(
        self, connection: sqlite3.Connection, operator: OperatorPrincipal, now: int
    ) -> None:
        require_operator(connection, operator, now)
        if operator.workspace_id not in self.settings.oauth_workspace_ids:
            raise AuthorizationError()

    def _refresh(
        self, connection: sqlite3.Connection, row: sqlite3.Row, now: int
    ) -> tuple[sqlite3.Row, AuditRecord]:
        record = _audit(connection, UUID(_text(row, "workspace_id")), UUID(_text(row, "audit_id")))
        if not hmac.compare_digest(
            _operation(record, _text(row, "idempotency_key")), _text(row, "operation_digest")
        ):
            raise ConflictError()
        if _text(row, "status") == "PENDING":
            if now >= _integer(row, "expires_at"):
                row = _terminal(connection, row, TicketStatus.EXPIRED)
            elif not _eligible(connection, record):
                row = _terminal(connection, row, TicketStatus.INVALIDATED)
        return row, record

    def _open(self, row: sqlite3.Row, otp: bytes, state: bytes) -> _Envelope:
        ciphertext: object = row["encrypted_code"]
        if (
            not isinstance(ciphertext, bytes)
            or _text(row, "otp_key_id") != key_id(otp)
            or _text(row, "state_key_id") != key_id(state)
        ):
            raise StorageError()
        try:
            envelope = _Envelope.model_validate_json(
                AESGCM(otp).decrypt(ciphertext[:12], ciphertext[12:], _aad(row))
            )
            code, request_state = (
                envelope.code.get_secret_value(),
                envelope.request_state.get_secret_value(),
            )
            if (
                not re.fullmatch(r"[0-9]{4}", code)
                or not re.fullmatch(r"[0-9a-f]{64}", request_state)
                or not hmac.compare_digest(_otp_hash(state, row, code), _text(row, "otp_hash"))
                or not hmac.compare_digest(
                    keyed_hash(state, "approval-state-v1", request_state),
                    _text(row, "request_state_hash"),
                )
            ):
                raise StorageError()
            return envelope
        except (InvalidTag, ValueError, ModelValidationError):
            raise StorageError() from None

    def _create(
        self, principal: Principal, audit_id: UUID, idempotency_key: str
    ) -> TicketPublic | DomainError:
        self._principal(principal, True)
        _identity_key(idempotency_key)
        otp, state = self._keys()
        with self.store.transaction() as connection:
            now = int(self._clock())
            record = _audit(connection, principal.workspace_id, audit_id)
            if (record.subject, record.client_id) != (principal.subject, principal.client_id):
                raise AuthorizationError()
            operation = _operation(record, idempotency_key)
            existing = connection.execute(
                "SELECT * FROM approval_tickets WHERE workspace_id=? AND idempotency_key=? "
                "ORDER BY created_at,ticket_id LIMIT 1",
                (str(principal.workspace_id), idempotency_key),
            ).fetchone()
            if existing is not None:
                _owner(existing, principal)
                if not hmac.compare_digest(_text(existing, "operation_digest"), operation):
                    raise ConflictError()
                existing, _record = self._refresh(connection, existing, now)
                return _public(existing)
            if not _eligible(connection, record):
                return DomainError(
                    "AUDIT_NOT_ELIGIBLE", "Only a current passing audit can be submitted."
                )
            pending = connection.execute(
                "SELECT * FROM approval_tickets WHERE workspace_id=? AND document_id=? AND "
                "status='PENDING'",
                (str(principal.workspace_id), str(record.audit.document_id)),
            ).fetchall()
            for previous in pending:
                refreshed, _record = self._refresh(connection, previous, now)
                if _text(refreshed, "status") == "PENDING":
                    return ConflictError()
            if not consume_rate(
                connection,
                principal.workspace_id,
                str(record.audit.document_id),
                "approval-issuance",
                now,
                3600,
                5,
            ):
                return DomainError(
                    "RATE_LIMITED", "Ticket issuance limit reached; retry later.", True
                )
            ticket_id, request_state = uuid4(), secrets.token_hex(32)
            code = str(secrets.randbelow(9000) + 1000)
            binding: dict[str, str | int] = {
                "ticket_id": str(ticket_id),
                "workspace_id": str(principal.workspace_id),
                "document_id": str(record.audit.document_id),
                "audit_id": str(audit_id),
                "audit_revision": record.audit.revision,
                "audit_hash": record.audit_hash,
                "policy_version": record.audit.policy_version,
                "subject": principal.subject,
                "client_id": principal.client_id,
                "operation_digest": operation,
                "idempotency_key": idempotency_key,
                "created_at": now,
                "expires_at": now + 300,
            }
            nonce = secrets.token_bytes(12)
            encrypted = nonce + AESGCM(otp).encrypt(
                nonce,
                json.dumps({"code": code, "request_state": request_state}).encode(),
                _aad(binding),
            )
            connection.execute(
                "INSERT INTO approval_tickets(ticket_id,workspace_id,document_id,audit_id,"
                "audit_revision,audit_hash,policy_version,subject,client_id,operation_digest,"
                "request_state_hash,idempotency_key,status,created_at,expires_at,otp_hash,"
                "encrypted_code,otp_key_id,state_key_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,"
                "'PENDING',?,?,?,?,?,?)",
                (
                    str(ticket_id),
                    str(principal.workspace_id),
                    str(record.audit.document_id),
                    str(audit_id),
                    record.audit.revision,
                    record.audit_hash,
                    record.audit.policy_version,
                    principal.subject,
                    principal.client_id,
                    operation,
                    keyed_hash(state, "approval-state-v1", request_state),
                    idempotency_key,
                    now,
                    now + 300,
                    _otp_hash(state, binding, code),
                    encrypted,
                    key_id(otp),
                    key_id(state),
                ),
            )
            return _public(_row(connection, principal.workspace_id, ticket_id))

    async def create_ticket(
        self, principal: Principal, audit_id: UUID, idempotency_key: str
    ) -> TicketPublic:
        result = await asyncio.to_thread(self._create, principal, audit_id, idempotency_key)
        if isinstance(result, DomainError):
            raise result
        return result

    def _pending(self, operator: OperatorPrincipal) -> list[OperatorTicket]:
        otp, state = self._keys()
        with self.store.transaction() as connection:
            now = int(self._clock())
            self._operator(connection, operator, now)
            rows = connection.execute(
                "SELECT * FROM approval_tickets WHERE workspace_id=? AND status='PENDING' "
                "ORDER BY created_at,ticket_id",
                (str(operator.workspace_id),),
            ).fetchall()
            result: list[OperatorTicket] = []
            for row in rows:
                row, _record = self._refresh(connection, row, now)
                if _text(row, "status") == "PENDING":
                    result.append(
                        OperatorTicket.model_validate(
                            _public(row).model_dump()
                            | {
                                "code": self._open(row, otp, state).code,
                                "idempotency_key": _text(row, "idempotency_key"),
                            }
                        )
                    )
            return result

    async def pending_for_operator(self, operator: OperatorPrincipal) -> list[OperatorTicket]:
        return await asyncio.to_thread(self._pending, operator)

    def _approve(
        self,
        operator: OperatorPrincipal,
        ticket_id: UUID,
        code: str,
        confirmed: Literal[True],
        idempotency_key: str,
    ) -> ApprovalResult | DomainError:
        _identity_key(idempotency_key)
        _otp, state = self._keys()
        with self.store.transaction() as connection:
            now = int(self._clock())
            self._operator(connection, operator, now)
            row = _row(connection, operator.workspace_id, ticket_id)
            if not hmac.compare_digest(_text(row, "idempotency_key"), idempotency_key):
                raise ConflictError()
            if confirmed is not True or not re.fullmatch(r"[0-9]{4}", code):
                if not consume_rate(
                    connection,
                    operator.workspace_id,
                    str(operator.operator_id),
                    "approval-malformed",
                    now,
                    900,
                    5,
                ):
                    return DomainError(
                        "RATE_LIMITED", "Invalid approval submission limit reached.", True
                    )
                return ValidationError()
            row, record = self._refresh(connection, row, now)
            if _text(row, "status") == "APPROVED" and _text(row, "approved_by_operator_id") != str(
                operator.operator_id
            ):
                raise AuthorizationError()
            if _text(row, "status") == "PENDING":
                if _text(row, "state_key_id") != key_id(state):
                    raise StorageError()
                attempts = _integer(row, "attempts") + 1
                if not hmac.compare_digest(_otp_hash(state, row, code), _text(row, "otp_hash")):
                    connection.execute(
                        "UPDATE approval_tickets SET attempts=?,status=?,encrypted_code=CASE "
                        "WHEN ?=3 THEN NULL ELSE encrypted_code END WHERE ticket_id=?",
                        (
                            attempts,
                            "LOCKED" if attempts == 3 else "PENDING",
                            attempts,
                            str(ticket_id),
                        ),
                    )
                else:
                    self._commit(connection, row, record, operator, now, attempts)
                row = _row(connection, operator.workspace_id, ticket_id)
            return ApprovalResult(
                ticket_id=ticket_id,
                status=TicketStatus(_text(row, "status")),
                ledger_entry=_ledger(connection, row, record)
                if _text(row, "status") == "APPROVED"
                else None,
                remaining_attempts=3 - _integer(row, "attempts"),
            )

    def _commit(
        self,
        connection: sqlite3.Connection,
        row: sqlite3.Row,
        record: AuditRecord,
        operator: OperatorPrincipal,
        now: int,
        attempts: int,
    ) -> None:
        invoice = record.audit.invoice
        if invoice is None:
            raise StorageError()
        duplicate = connection.execute(
            "SELECT 1 FROM ledger_entries WHERE workspace_id=? AND (file_hash=? OR "
            "(vendor_gstin IS NOT NULL AND vendor_gstin=? AND invoice_number=?))",
            (
                str(record.workspace_id),
                invoice.file_hash,
                invoice.vendor_gstin,
                invoice.normalized_invoice_number,
            ),
        ).fetchone()
        if duplicate:
            connection.execute(
                "UPDATE approval_tickets SET attempts=?,status='INVALIDATED',"
                "encrypted_code=NULL WHERE ticket_id=?",
                (attempts, _text(row, "ticket_id")),
            )
            return
        connection.execute(
            "INSERT INTO ledger_entries(ledger_id,workspace_id,ticket_id,document_id,audit_id,"
            "subject,client_id,idempotency_key,operator_id,file_hash,vendor_gstin,"
            "invoice_number,subtotal_paise,gst_paise,total_paise,currency,created_at) VALUES "
            "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                str(uuid4()),
                str(record.workspace_id),
                _text(row, "ticket_id"),
                str(record.audit.document_id),
                str(record.audit.audit_id),
                record.subject,
                record.client_id,
                _text(row, "idempotency_key"),
                str(operator.operator_id),
                invoice.file_hash,
                invoice.vendor_gstin,
                invoice.normalized_invoice_number,
                money_to_paise(invoice.subtotal),
                money_to_paise(invoice.gst),
                money_to_paise(invoice.total),
                "INR",
                now,
            ),
        )
        connection.execute(
            "UPDATE approval_tickets SET attempts=?,status='APPROVED',encrypted_code=NULL,"
            "approved_by_operator_id=? WHERE ticket_id=?",
            (attempts, str(operator.operator_id), _text(row, "ticket_id")),
        )

    async def approve_ticket(
        self,
        operator: OperatorPrincipal,
        ticket_id: UUID,
        code: str,
        confirmed: Literal[True],
        idempotency_key: str,
    ) -> ApprovalResult:
        result = await asyncio.to_thread(
            self._approve, operator, ticket_id, code, confirmed, idempotency_key
        )
        if isinstance(result, DomainError):
            raise result
        return result

    def _reject(self, operator: OperatorPrincipal, ticket_id: UUID) -> TicketPublic:
        with self.store.transaction() as connection:
            now = int(self._clock())
            self._operator(connection, operator, now)
            row, _record = self._refresh(
                connection, _row(connection, operator.workspace_id, ticket_id), now
            )
            if _text(row, "status") == "PENDING":
                row = _terminal(connection, row, TicketStatus.REJECTED)
            return _public(row)

    async def reject_ticket(self, operator: OperatorPrincipal, ticket_id: UUID) -> TicketPublic:
        return await asyncio.to_thread(self._reject, operator, ticket_id)

    def _result(
        self,
        principal: Principal,
        ticket_id: UUID | None = None,
        request_state: str | None = None,
        challenge: bool = False,
        decline: bool = False,
    ) -> ResumeResult | SecretStr | DomainError:
        self._principal(principal, write=decline)
        otp, state = self._keys()
        if request_state is not None and not re.fullmatch(r"[0-9a-f]{64}", request_state):
            raise AuthorizationError()
        with self.store.transaction() as connection:
            now = int(self._clock())
            if ticket_id is not None:
                row = _row(connection, principal.workspace_id, ticket_id)
            else:
                row = connection.execute(
                    "SELECT * FROM approval_tickets WHERE workspace_id=? AND request_state_hash=?",
                    (
                        str(principal.workspace_id),
                        keyed_hash(state, "approval-state-v1", request_state or ""),
                    ),
                ).fetchone()
                if row is None:
                    raise AuthorizationError()
            _owner(row, principal)
            row, record = self._refresh(connection, row, now)
            if decline and _text(row, "status") == "PENDING":
                row = _terminal(connection, row, TicketStatus.REJECTED)
            if challenge:
                if _text(row, "status") != "PENDING":
                    return DomainError(
                        "STATE_NOT_AVAILABLE", "This ticket no longer requests input."
                    )
                return self._open(row, otp, state).request_state
            return ResumeResult(
                ticket=_public(row),
                idempotency_key=_text(row, "idempotency_key"),
                ledger_entry=_ledger(connection, row, record)
                if _text(row, "status") == "APPROVED"
                else None,
            )

    async def resume_ticket(self, principal: Principal, request_state: str) -> ResumeResult:
        result = await asyncio.to_thread(self._result, principal, request_state=request_state)
        if not isinstance(result, ResumeResult):
            raise StorageError()
        return result

    async def get_ticket_result(self, principal: Principal, ticket_id: UUID) -> ResumeResult:
        result = await asyncio.to_thread(self._result, principal, ticket_id=ticket_id)
        if not isinstance(result, ResumeResult):
            raise StorageError()
        return result

    async def decline_ticket(self, principal: Principal, request_state: str) -> ResumeResult:
        result = await asyncio.to_thread(
            self._result, principal, request_state=request_state, decline=True
        )
        if not isinstance(result, ResumeResult):
            raise StorageError()
        return result

    async def request_state_for(self, principal: Principal, ticket_id: UUID) -> SecretStr:
        result = await asyncio.to_thread(
            self._result, principal, ticket_id=ticket_id, challenge=True
        )
        if isinstance(result, DomainError):
            raise result
        if not isinstance(result, SecretStr):
            raise StorageError()
        return result
