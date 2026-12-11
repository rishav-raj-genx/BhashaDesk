from __future__ import annotations

import asyncio
import hashlib
import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import SecretStr
from test_policy import invoice

from bhashadesk.approvals import ApprovalService
from bhashadesk.errors import (
    AuthorizationError,
    ConflictError,
    DomainError,
    StorageError,
    ValidationError,
)
from bhashadesk.models import (
    ApprovalInput,
    AuditIssue,
    AuditRecord,
    AuditStatus,
    DocumentRecord,
    DuplicateResult,
    IssueCode,
    OperatorPrincipal,
    Principal,
    RejectionInput,
    TicketPublic,
    TicketStatus,
)
from bhashadesk.operator_auth import OperatorAuth
from bhashadesk.policy import audit_invoice
from bhashadesk.settings import Settings
from bhashadesk.store import Store, audit_digest

PASSWORD = SecretStr("synthetic operator passphrase")
BAD_PASSWORD = SecretStr("incorrect synthetic passphrase")


@dataclass
class Rig:
    store: Store
    settings: Settings
    auth: OperatorAuth
    approvals: ApprovalService
    principal: Principal
    operator: OperatorPrincipal
    token: SecretStr
    clock: list[float]
    audit: AuditRecord


def add_audit(
    store: Store, principal: Principal, *, file_hash: str | None = None, number: str = "SYN-01"
) -> AuditRecord:
    source = invoice(
        file_hash=file_hash or hashlib.sha256(uuid4().bytes).hexdigest(), invoice_number=number
    )
    document = DocumentRecord(
        document_id=source.document_id,
        workspace_id=principal.workspace_id,
        subject=principal.subject,
        client_id=principal.client_id,
        file_hash=source.file_hash,
        filename="synthetic.pdf",
        media_type="application/pdf",
        stored_path=store.path.parent / "synthetic.pdf",
        size_bytes=17,
        created_at=datetime.fromtimestamp(1_800_000_000, UTC),
    )
    store.persist_document(document)
    audit = audit_invoice(source, DuplicateResult())
    record = AuditRecord(
        workspace_id=principal.workspace_id,
        subject=principal.subject,
        client_id=principal.client_id,
        audit_hash=audit_digest(audit),
        audit=audit,
    )
    assert audit.status == AuditStatus.PASS
    store.persist_audit(record)
    return record


@pytest_asyncio.fixture
async def rig(server_settings: Settings, tmp_path: Path) -> Rig:
    store = Store(tmp_path / "approvals.sqlite3")
    await asyncio.to_thread(store.initialize)
    clock = [1_800_000_000.0]
    auth = OperatorAuth(store, server_settings, clock=lambda: clock[0])
    workspace = server_settings.oauth_workspace_ids[0]
    await asyncio.to_thread(auth.create_operator, "operator-one", PASSWORD, workspace)
    session = await auth.login("operator-one", PASSWORD, "127.0.0.1")
    principal = Principal(
        subject="synthetic-submitter",
        client_id="desktop",
        workspace_id=workspace,
        scopes=frozenset({"mcp:read", "mcp:write"}),
    )
    audit = await asyncio.to_thread(add_audit, store, principal)
    return Rig(
        store,
        server_settings,
        auth,
        ApprovalService(store, server_settings, clock=lambda: clock[0]),
        principal,
        session.principal,
        session.token,
        clock,
        audit,
    )


async def ticket_and_code(
    rig: Rig, *, key: str = "submit-one", record: AuditRecord | None = None
) -> tuple[TicketPublic, str]:
    ticket = await rig.approvals.create_ticket(
        rig.principal, (record or rig.audit).audit.audit_id, key
    )
    pending = await rig.approvals.pending_for_operator(rig.operator)
    human = next(item for item in pending if item.ticket_id == ticket.ticket_id)
    assert human.idempotency_key == key
    return ticket, human.code.get_secret_value()


def snapshot(rig: Rig, ticket_id: UUID) -> tuple[str, int, bool, int]:
    with rig.store.connection() as connection:
        row = connection.execute(
            "SELECT status,attempts,encrypted_code FROM approval_tickets WHERE ticket_id=?",
            (str(ticket_id),),
        ).fetchone()
        assert row is not None
        return (
            str(row[0]),
            int(row[1]),
            row[2] is None,
            int(connection.execute("SELECT count(*) FROM ledger_entries").fetchone()[0]),
        )


@pytest.mark.asyncio
async def test_otp_generation_ttl_and_attempt_limits(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def random_code(upper: int) -> int:
        calls.append(upper)
        return 8999

    monkeypatch.setattr("bhashadesk.approvals.secrets.randbelow", random_code)
    ticket, code = await ticket_and_code(rig)
    assert code == "9999" and calls == [9000]
    assert (ticket.expires_at - ticket.created_at).total_seconds() == 300
    state = await rig.approvals.request_state_for(rig.principal, ticket.ticket_id)
    assert re.fullmatch(r"[0-9a-f]{64}", state.get_secret_value())
    for attempt in range(1, 4):
        result = await rig.approvals.approve_ticket(
            rig.operator, ticket.ticket_id, "1000", True, "submit-one"
        )
        assert result.remaining_attempts == 3 - attempt
        assert result.status == (TicketStatus.LOCKED if attempt == 3 else TicketStatus.PENDING)
    assert snapshot(rig, ticket.ticket_id) == ("LOCKED", 3, True, 0)
    fourth = await rig.approvals.approve_ticket(
        rig.operator, ticket.ticket_id, code, True, "submit-one"
    )
    assert fourth.status == TicketStatus.LOCKED and fourth.remaining_attempts == 0
    assert snapshot(rig, ticket.ticket_id) == ("LOCKED", 3, True, 0)


@pytest.mark.asyncio
async def test_correct_third_code_and_bound_authorized_replays(rig: Rig) -> None:
    ticket, code = await ticket_and_code(rig)
    wrong = "1000" if code != "1000" else "1001"
    state = (
        await rig.approvals.request_state_for(rig.principal, ticket.ticket_id)
    ).get_secret_value()
    for _ in range(2):
        await rig.approvals.approve_ticket(
            rig.operator, ticket.ticket_id, wrong, True, "submit-one"
        )
    result = await rig.approvals.approve_ticket(
        rig.operator, ticket.ticket_id, code, True, "submit-one"
    )
    assert result.status == TicketStatus.APPROVED and result.remaining_attempts == 0
    assert result.ledger_entry is not None
    repeated = await rig.approvals.approve_ticket(
        rig.operator, ticket.ticket_id, wrong, True, "submit-one"
    )
    assert repeated == result
    resumed = await rig.approvals.resume_ticket(rig.principal, state)
    assert resumed.ledger_entry == result.ledger_entry
    assert snapshot(rig, ticket.ticket_id) == ("APPROVED", 3, True, 1)
    restarted = Store(rig.store.path)
    restarted.initialize()
    service = ApprovalService(restarted, rig.settings, clock=lambda: rig.clock[0])
    assert (await service.resume_ticket(rig.principal, state)).ledger_entry == result.ledger_entry
    assert (
        await service.create_ticket(rig.principal, rig.audit.audit.audit_id, "submit-one")
    ).ticket_id == ticket.ticket_id


@pytest.mark.asyncio
async def test_wrong_attempts_persist_after_error_and_restart(rig: Rig) -> None:
    ticket, code = await ticket_and_code(rig)
    with pytest.raises(DomainError, match="Incorrect approval code"):
        result = await rig.approvals.approve_ticket(
            rig.operator, ticket.ticket_id, "1000" if code != "1000" else "1001", True, "submit-one"
        )
        assert result.status == TicketStatus.PENDING and result.remaining_attempts == 2
        raise DomainError("WRONG_CODE", "Incorrect approval code")
    store = Store(rig.store.path)
    store.initialize()
    service = ApprovalService(store, rig.settings, clock=lambda: rig.clock[0])
    assert (await service.pending_for_operator(rig.operator))[0].attempts == 1
    assert snapshot(rig, ticket.ticket_id) == ("PENDING", 1, False, 0)


@pytest.mark.parametrize("elapsed", [299, 300, 301])
@pytest.mark.asyncio
async def test_expiry_exact_boundary(rig: Rig, elapsed: int) -> None:
    ticket, code = await ticket_and_code(rig)
    rig.clock[0] += elapsed
    result = await rig.approvals.approve_ticket(
        rig.operator, ticket.ticket_id, code, True, "submit-one"
    )
    assert result.status == (TicketStatus.APPROVED if elapsed < 300 else TicketStatus.EXPIRED)
    assert snapshot(rig, ticket.ticket_id) == (
        ("APPROVED", 1, True, 1) if elapsed < 300 else ("EXPIRED", 0, True, 0)
    )


@pytest.mark.asyncio
async def test_expiry_checked_after_lock(rig: Rig) -> None:
    ticket, code = await ticket_and_code(rig)
    locked, release, attempted = threading.Event(), threading.Event(), threading.Event()
    reads: list[float] = []

    class WaitingStore(Store):
        @contextmanager
        def transaction(self, immediate: bool = True) -> Iterator[sqlite3.Connection]:
            attempted.set()
            with super().transaction(immediate) as connection:
                yield connection

    def clock() -> float:
        reads.append(rig.clock[0])
        return rig.clock[0]

    def hold_lock() -> None:
        with Store(rig.store.path).transaction():
            locked.set()
            if not release.wait(4):
                raise RuntimeError("Lock release deadline exceeded")

    holder = asyncio.create_task(asyncio.to_thread(hold_lock))
    assert await asyncio.to_thread(locked.wait, 2)
    service = ApprovalService(WaitingStore(rig.store.path), rig.settings, clock=clock)
    pending = asyncio.create_task(
        service.approve_ticket(rig.operator, ticket.ticket_id, code, True, "submit-one")
    )
    try:
        assert await asyncio.to_thread(attempted.wait, 2)
        assert reads == []
        rig.clock[0] += 300
    finally:
        release.set()
    result = await pending
    await holder
    assert reads == [rig.clock[0]] and result.status == TicketStatus.EXPIRED
    assert snapshot(rig, ticket.ticket_id) == ("EXPIRED", 0, True, 0)


@pytest.mark.asyncio
async def test_two_connections_approve_once(rig: Rig) -> None:
    ticket, code = await ticket_and_code(rig)
    other = ApprovalService(Store(rig.store.path), rig.settings, clock=lambda: rig.clock[0])
    first, second = await asyncio.gather(
        rig.approvals.approve_ticket(rig.operator, ticket.ticket_id, code, True, "submit-one"),
        other.approve_ticket(rig.operator, ticket.ticket_id, code, True, "submit-one"),
    )
    assert first == second and first.status == TicketStatus.APPROVED
    assert snapshot(rig, ticket.ticket_id) == ("APPROVED", 1, True, 1)


@pytest.mark.parametrize("duplicate", ["hash", "invoice"])
@pytest.mark.asyncio
async def test_concurrent_duplicate_has_one_ledger_entry(rig: Rig, duplicate: str) -> None:
    first, first_code = await ticket_and_code(rig)
    record = add_audit(
        rig.store,
        rig.principal,
        file_hash=rig.audit.audit.invoice.file_hash
        if duplicate == "hash" and rig.audit.audit.invoice
        else None,
        number="SYN-OTHER" if duplicate == "hash" else "SYN-01",
    )
    second, second_code = await ticket_and_code(rig, key="submit-two", record=record)
    other = ApprovalService(Store(rig.store.path), rig.settings, clock=lambda: rig.clock[0])
    results = await asyncio.gather(
        rig.approvals.approve_ticket(rig.operator, first.ticket_id, first_code, True, "submit-one"),
        other.approve_ticket(rig.operator, second.ticket_id, second_code, True, "submit-two"),
    )
    assert sorted(item.status.value for item in results) == ["APPROVED", "INVALIDATED"]
    assert snapshot(rig, first.ticket_id)[3] == 1
    assert snapshot(rig, first.ticket_id)[2] and snapshot(rig, second.ticket_id)[2]


@pytest.mark.asyncio
async def test_atomic_commit_and_injected_rollback(rig: Rig) -> None:
    ticket, code = await ticket_and_code(rig)
    with rig.store.connection() as connection:
        connection.execute(
            "CREATE TRIGGER injected_failure BEFORE UPDATE OF status ON approval_tickets WHEN "
            "NEW.status='APPROVED' BEGIN SELECT RAISE(ABORT,'injected failure'); END"
        )
    with pytest.raises(ConflictError):
        await rig.approvals.approve_ticket(rig.operator, ticket.ticket_id, code, True, "submit-one")
    assert snapshot(rig, ticket.ticket_id) == ("PENDING", 0, False, 0)
    with rig.store.connection() as connection:
        connection.execute("DROP TRIGGER injected_failure")
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    rig.store.initialize()
    assert (
        await rig.approvals.approve_ticket(rig.operator, ticket.ticket_id, code, True, "submit-one")
    ).status == TicketStatus.APPROVED


@pytest.mark.asyncio
async def test_changed_idempotency_payload_rejected(rig: Rig) -> None:
    ticket, code = await ticket_and_code(rig)
    another = add_audit(rig.store, rig.principal, number="OTHER")
    with pytest.raises(ConflictError):
        await rig.approvals.create_ticket(rig.principal, another.audit.audit_id, "submit-one")
    with pytest.raises(ConflictError):
        await rig.approvals.approve_ticket(rig.operator, ticket.ticket_id, code, True, "changed")
    with pytest.raises(ConflictError):
        await rig.approvals.create_ticket(rig.principal, rig.audit.audit.audit_id, "replacement")
    assert snapshot(rig, ticket.ticket_id) == ("PENDING", 0, False, 0)


@pytest.mark.asyncio
async def test_pending_ticket_and_state_reused_across_restart(rig: Rig) -> None:
    ticket, _code = await ticket_and_code(rig)
    state = await rig.approvals.request_state_for(rig.principal, ticket.ticket_id)
    rig.clock[0] += 10
    other = ApprovalService(Store(rig.store.path), rig.settings, clock=lambda: rig.clock[0])
    assert (
        await other.create_ticket(rig.principal, rig.audit.audit.audit_id, "submit-one") == ticket
    )
    assert await other.request_state_for(rig.principal, ticket.ticket_id) == state
    assert (await other.resume_ticket(rig.principal, state.get_secret_value())).ticket == ticket
    with rig.store.connection() as connection:
        assert connection.execute("SELECT count(*) FROM approval_tickets").fetchone()[0] == 1
        assert (
            connection.execute(
                "SELECT sum(count) FROM rate_limits WHERE action='approval-issuance'"
            ).fetchone()[0]
            == 1
        )


@pytest.mark.asyncio
async def test_issuance_limit_survives_replacements_and_restart(rig: Rig) -> None:
    for number in range(5):
        ticket = await rig.approvals.create_ticket(
            rig.principal, rig.audit.audit.audit_id, f"submit-{number}"
        )
        await rig.approvals.reject_ticket(rig.operator, ticket.ticket_id)
    other = ApprovalService(Store(rig.store.path), rig.settings, clock=lambda: rig.clock[0])
    with pytest.raises(DomainError) as caught:
        await other.create_ticket(rig.principal, rig.audit.audit.audit_id, "submit-six")
    assert caught.value.code == "RATE_LIMITED"
    rig.clock[0] += 3600
    assert (
        await other.create_ticket(rig.principal, rig.audit.audit.audit_id, "after-window")
    ).status == TicketStatus.PENDING


@pytest.mark.parametrize("change", ["workspace_id", "subject", "client_id"])
@pytest.mark.asyncio
async def test_resume_owner_binding_and_cross_actor_rejection(rig: Rig, change: str) -> None:
    ticket, _code = await ticket_and_code(rig)
    state = (
        await rig.approvals.request_state_for(rig.principal, ticket.ticket_id)
    ).get_secret_value()
    impostor = rig.principal.model_copy(
        update={change: uuid4() if change == "workspace_id" else "other"}
    )
    with pytest.raises(AuthorizationError):
        await rig.approvals.resume_ticket(impostor, state)
    with pytest.raises(AuthorizationError):
        await rig.approvals.get_ticket_result(impostor, ticket.ticket_id)
    assert snapshot(rig, ticket.ticket_id) == ("PENDING", 0, False, 0)


@pytest.mark.parametrize("state", ["", "x" * 64, "0" * 64, "a.b.c", "0" * 63])
@pytest.mark.asyncio
async def test_modified_or_forged_request_state_rejected(rig: Rig, state: str) -> None:
    ticket, _code = await ticket_and_code(rig)
    with pytest.raises(AuthorizationError):
        await rig.approvals.resume_ticket(rig.principal, state)
    assert snapshot(rig, ticket.ticket_id) == ("PENDING", 0, False, 0)


@pytest.mark.asyncio
async def test_policy_and_changed_revision_cannot_be_overridden(rig: Rig) -> None:
    ticket, code = await ticket_and_code(rig)
    original = rig.audit.audit
    changed = original.model_copy(
        update={
            "audit_id": uuid4(),
            "revision": 2,
            "status": AuditStatus.NEEDS_REVIEW,
            "issues": (
                AuditIssue(code=IssueCode.MISSING_EVIDENCE, message="Human review required."),
            ),
        }
    )
    record = rig.audit.model_copy(update={"audit": changed, "audit_hash": audit_digest(changed)})
    rig.store.persist_audit(record, expected_revision=1, invalidate_pending=True)
    assert snapshot(rig, ticket.ticket_id) == ("INVALIDATED", 0, True, 0)
    assert (
        await rig.approvals.approve_ticket(rig.operator, ticket.ticket_id, code, True, "submit-one")
    ).status == TicketStatus.INVALIDATED
    with pytest.raises(DomainError) as caught:
        await rig.approvals.create_ticket(rig.principal, changed.audit_id, "new-audit")
    assert caught.value.code == "AUDIT_NOT_ELIGIBLE"


@pytest.mark.asyncio
async def test_pending_queue_expiry_rejection_and_terminal_code_cleanup(rig: Rig) -> None:
    ticket, _code = await ticket_and_code(rig)
    rig.clock[0] += 300
    assert await rig.approvals.pending_for_operator(rig.operator) == []
    assert snapshot(rig, ticket.ticket_id) == ("EXPIRED", 0, True, 0)
    rejected, _code = await ticket_and_code(rig, key="replacement")
    assert (
        await rig.approvals.reject_ticket(rig.operator, rejected.ticket_id)
    ).status == TicketStatus.REJECTED
    assert snapshot(rig, rejected.ticket_id) == ("REJECTED", 0, True, 0)


@pytest.mark.parametrize("code", ["", "123", "12345", "१२३४", "abcd", " 1234"])
@pytest.mark.asyncio
async def test_malformed_codes_do_not_consume_otp_attempts(rig: Rig, code: str) -> None:
    ticket, _code = await ticket_and_code(rig)
    with pytest.raises(ValidationError):
        await rig.approvals.approve_ticket(rig.operator, ticket.ticket_id, code, True, "submit-one")
    assert snapshot(rig, ticket.ticket_id) == ("PENDING", 0, False, 0)


@pytest.mark.asyncio
async def test_malformed_submission_limits_and_explicit_confirmation(rig: Rig) -> None:
    ticket, code = await ticket_and_code(rig)
    unchecked = ApprovalInput(
        operator=rig.operator,
        ticket_id=ticket.ticket_id,
        code=SecretStr(code),
        confirmed=True,
        idempotency_key="submit-one",
    ).model_copy(update={"confirmed": False})
    for number in range(6):
        with pytest.raises(DomainError) as caught:
            await rig.approvals.approve_ticket(
                rig.operator, ticket.ticket_id, code, unchecked.confirmed, "submit-one"
            )
        assert caught.value.code == ("VALIDATION_FAILED" if number < 5 else "RATE_LIMITED")
    assert snapshot(rig, ticket.ticket_id) == ("PENDING", 0, False, 0)


@pytest.mark.asyncio
async def test_code_secrecy_across_public_models_logs_and_storage(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    ticket, code = await ticket_and_code(rig)
    state = await rig.approvals.request_state_for(rig.principal, ticket.ticket_id)
    public_json = ticket.model_dump_json()
    human = (await rig.approvals.pending_for_operator(rig.operator))[0]
    assert '"code"' not in public_json and "debugPreviewCode" not in public_json
    assert code not in repr(human) and '"code"' not in human.model_dump_json()
    assert state.get_secret_value() not in public_json
    assert code not in caplog.text and rig.token.get_secret_value() not in caplog.text
    with rig.store.connection() as connection:
        row = connection.execute(
            "SELECT otp_hash,request_state_hash,encrypted_code FROM approval_tickets"
        ).fetchone()
        assert row is not None and row[0] != code and row[1] != state.get_secret_value()
        assert isinstance(row[2], bytes) and row[2] != code.encode()
        assert state.get_secret_value().encode() not in row[2]
        stored_session = connection.execute("SELECT token_hash FROM operator_sessions").fetchone()
        assert stored_session[0] != rig.token.get_secret_value()
    assert PASSWORD.get_secret_value() not in repr(rig.auth)


@pytest.mark.asyncio
async def test_tampered_ciphertext_fails_closed(rig: Rig) -> None:
    ticket, _code = await ticket_and_code(rig)
    with rig.store.connection() as connection:
        connection.execute(
            "UPDATE approval_tickets SET encrypted_code=? WHERE ticket_id=?",
            (b"tampered", str(ticket.ticket_id)),
        )
    with pytest.raises(StorageError):
        await rig.approvals.pending_for_operator(rig.operator)
    assert snapshot(rig, ticket.ticket_id)[3] == 0


@pytest.mark.asyncio
async def test_operator_login_session_expiry_logout_and_separate_credentials(rig: Rig) -> None:
    assert await rig.auth.authenticate(rig.token.get_secret_value()) == rig.operator
    for token in ("eyJhbGciOiJSUzI1NiJ9.eyJvcGVyYXRvciI6dHJ1ZX0.signature", "operator", "0" * 64):
        with pytest.raises(AuthorizationError):
            await rig.auth.authenticate(token)
    session = await rig.auth.login("OPERATOR-ONE", PASSWORD, "127.0.0.1")
    assert session.principal.operator_id == rig.operator.operator_id
    assert session.token.get_secret_value() not in session.model_dump_json()
    assert int(session.expires_at.timestamp()) == int(rig.clock[0]) + 1800
    await rig.auth.logout(session.token.get_secret_value())
    with pytest.raises(AuthorizationError):
        await rig.auth.authenticate(session.token.get_secret_value())
    rig.clock[0] += 1800
    with pytest.raises(AuthorizationError):
        await rig.auth.authenticate(rig.token.get_secret_value())


@pytest.mark.asyncio
async def test_five_login_failures_persist_by_account_and_peer(rig: Rig) -> None:
    for number in range(5):
        with pytest.raises(DomainError) as caught:
            await rig.auth.login("operator-one", BAD_PASSWORD, f"peer-{number}")
        assert caught.value.code == "OPERATOR_LOGIN_FAILED"
    other = OperatorAuth(Store(rig.store.path), rig.settings, clock=lambda: rig.clock[0])
    with pytest.raises(DomainError, match="Operator login failed"):
        await other.login("operator-one", PASSWORD, "new-peer")
    rig.clock[0] += 900
    await other.login("operator-one", PASSWORD, "new-peer")
    for number in range(5):
        with pytest.raises(DomainError):
            await other.login(f"missing-{number}", BAD_PASSWORD, "shared-peer")
    with pytest.raises(DomainError, match="Operator login failed"):
        await other.login("operator-one", PASSWORD, "shared-peer")


@pytest.mark.asyncio
async def test_revoked_disabled_foreign_and_forged_operator_cannot_consume_attempt(
    rig: Rig,
) -> None:
    ticket, code = await ticket_and_code(rig)
    for changes in (
        {"workspace_id": uuid4()},
        {"operator_id": uuid4()},
        {"session_id": uuid4()},
        {"subject": "other"},
        {"subject": "अन्य"},
    ):
        with pytest.raises(AuthorizationError):
            await rig.approvals.approve_ticket(
                rig.operator.model_copy(update=changes), ticket.ticket_id, code, True, "submit-one"
            )
    await rig.auth.logout(rig.token.get_secret_value())
    with pytest.raises(AuthorizationError):
        await rig.approvals.approve_ticket(rig.operator, ticket.ticket_id, code, True, "submit-one")
    with pytest.raises(AuthorizationError):
        unchecked = RejectionInput(operator=rig.operator, ticket_id=ticket.ticket_id).model_copy(
            update={"operator": rig.principal}
        )
        await rig.approvals.pending_for_operator(unchecked.operator)
    assert snapshot(rig, ticket.ticket_id) == ("PENDING", 0, False, 0)


def test_operator_password_policy_and_global_name_binding(rig: Rig) -> None:
    with pytest.raises(ValidationError):
        rig.auth.create_operator("short-password", SecretStr("short"), rig.principal.workspace_id)
    with pytest.raises(ValidationError):
        rig.auth.create_operator("other-workspace", PASSWORD, uuid4())
    with pytest.raises(DomainError) as caught:
        rig.auth.create_operator("OPERATOR-ONE", PASSWORD, rig.principal.workspace_id)
    assert caught.value.code == "OPERATOR_EXISTS"
    with rig.store.connection() as connection:
        record = connection.execute(
            "SELECT password_hash,password_salt,password_kdf FROM operators"
        ).fetchone()
        assert record[2] == "scrypt" and len(record[0]) == 32 and len(record[1]) == 16
        assert record[0] != PASSWORD.get_secret_value().encode()


@pytest.mark.asyncio
async def test_real_foreign_operator_session_has_no_ticket_access(rig: Rig) -> None:
    ticket, code = await ticket_and_code(rig)
    workspace = uuid4()
    settings = rig.settings.model_copy(
        update={"oauth_workspace_ids": (rig.principal.workspace_id, workspace)}
    )
    auth = OperatorAuth(rig.store, settings, clock=lambda: rig.clock[0])
    await asyncio.to_thread(auth.create_operator, "foreign-operator", PASSWORD, workspace)
    session = await auth.login("foreign-operator", PASSWORD, "127.0.0.2")
    service = ApprovalService(Store(rig.store.path), settings, clock=lambda: rig.clock[0])
    assert await service.pending_for_operator(session.principal) == []
    with pytest.raises(AuthorizationError):
        await service.approve_ticket(session.principal, ticket.ticket_id, code, True, "submit-one")
    with pytest.raises(AuthorizationError):
        await service.reject_ticket(session.principal, ticket.ticket_id)
    assert snapshot(rig, ticket.ticket_id) == ("PENDING", 0, False, 0)


@pytest.mark.asyncio
async def test_disabled_and_expired_operator_cannot_approve_with_old_principal(rig: Rig) -> None:
    ticket, code = await ticket_and_code(rig)
    with rig.store.connection() as connection:
        connection.execute(
            "UPDATE operators SET disabled=1 WHERE operator_id=?", (str(rig.operator.operator_id),)
        )
    with pytest.raises(AuthorizationError):
        await rig.auth.authenticate(rig.token.get_secret_value())
    with pytest.raises(AuthorizationError):
        await rig.approvals.approve_ticket(rig.operator, ticket.ticket_id, code, True, "submit-one")
    with rig.store.connection() as connection:
        connection.execute(
            "UPDATE operators SET disabled=0 WHERE operator_id=?", (str(rig.operator.operator_id),)
        )
    rig.clock[0] += 1800
    with pytest.raises(AuthorizationError):
        await rig.approvals.approve_ticket(rig.operator, ticket.ticket_id, code, True, "submit-one")
    assert snapshot(rig, ticket.ticket_id) == ("PENDING", 0, False, 0)


@pytest.mark.parametrize("status", [AuditStatus.BLOCKED, AuditStatus.PASS])
@pytest.mark.asyncio
async def test_blocked_or_fabricated_pass_snapshot_never_issues_ticket(
    rig: Rig, status: AuditStatus
) -> None:
    bad_invoice = invoice(subtotal="15000.01", gst="0.00", total="15000.01")
    prior = rig.audit.audit
    # New revision keeps the real document identity while testing a forged PASS label.
    bad_invoice = bad_invoice.model_copy(
        update={
            "document_id": prior.document_id,
            "file_hash": prior.invoice.file_hash if prior.invoice else "a" * 64,
        }
    )
    audited = audit_invoice(bad_invoice, DuplicateResult())
    altered = audited.model_copy(
        update={
            "revision": 2,
            "status": status,
            "issues": () if status == AuditStatus.PASS else audited.issues,
        }
    )
    record = rig.audit.model_copy(update={"audit": altered, "audit_hash": audit_digest(altered)})
    rig.store.persist_audit(record, expected_revision=1)
    with pytest.raises(DomainError) as caught:
        await rig.approvals.create_ticket(rig.principal, record.audit.audit_id, "blocked")
    assert caught.value.code == "AUDIT_NOT_ELIGIBLE"
    with rig.store.connection() as connection:
        assert connection.execute("SELECT count(*) FROM approval_tickets").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_approval_rechecks_latest_revision_even_without_eager_invalidation(rig: Rig) -> None:
    ticket, code = await ticket_and_code(rig)
    revised = rig.audit.audit.model_copy(update={"audit_id": uuid4(), "revision": 2})
    record = rig.audit.model_copy(update={"audit": revised, "audit_hash": audit_digest(revised)})
    rig.store.persist_audit(record, expected_revision=1, invalidate_pending=False)
    result = await rig.approvals.approve_ticket(
        rig.operator, ticket.ticket_id, code, True, "submit-one"
    )
    assert result.status == TicketStatus.INVALIDATED
    assert snapshot(rig, ticket.ticket_id) == ("INVALIDATED", 0, True, 0)


@pytest.mark.asyncio
async def test_expired_replacements_cannot_reset_issuance_budget(rig: Rig) -> None:
    for number in range(5):
        await rig.approvals.create_ticket(
            rig.principal, rig.audit.audit.audit_id, f"expired-{number}"
        )
        rig.clock[0] += 300
    restarted = ApprovalService(Store(rig.store.path), rig.settings, clock=lambda: rig.clock[0])
    with pytest.raises(DomainError) as caught:
        await restarted.create_ticket(rig.principal, rig.audit.audit.audit_id, "sixth")
    assert caught.value.code == "RATE_LIMITED"
    with rig.store.connection() as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM approval_tickets WHERE encrypted_code IS NULL"
            ).fetchone()[0]
            == 5
        )


@pytest.mark.asyncio
async def test_opaque_state_cannot_fake_human_completion_and_changes_are_rejected(rig: Rig) -> None:
    ticket, _code = await ticket_and_code(rig)
    state = (
        await rig.approvals.request_state_for(rig.principal, ticket.ticket_id)
    ).get_secret_value()
    first = "a" if state[0] != "a" else "b"
    with pytest.raises(AuthorizationError):
        await rig.approvals.resume_ticket(rig.principal, first + state[1:])
    resumed = await rig.approvals.resume_ticket(rig.principal, state)
    assert resumed.ticket.status == TicketStatus.PENDING and resumed.ledger_entry is None
    assert resumed.idempotency_key == "submit-one"
    assert snapshot(rig, ticket.ticket_id) == ("PENDING", 0, False, 0)


@pytest.mark.asyncio
async def test_password_salts_and_session_tokens_are_distinct_and_not_plaintext_in_wal(
    rig: Rig,
) -> None:
    await asyncio.to_thread(
        rig.auth.create_operator, "operator-two", PASSWORD, rig.principal.workspace_id
    )
    second = await rig.auth.login("operator-two", PASSWORD, "127.0.0.2")
    assert second.token != rig.token
    with rig.store.connection() as observer:
        observer.execute("BEGIN")
        passwords = observer.execute("SELECT password_hash,password_salt FROM operators").fetchall()
        assert (
            len(passwords) == 2
            and passwords[0][0] != passwords[1][0]
            and passwords[0][1] != passwords[1][1]
        )
        ticket, _code = await ticket_and_code(rig)
        state = await rig.approvals.request_state_for(rig.principal, ticket.ticket_id)
        wal = Path(str(rig.store.path) + "-wal")

        def read_files() -> bytes:
            assert wal.is_file()
            return rig.store.path.read_bytes() + wal.read_bytes()

        raw = await asyncio.to_thread(read_files)
        for value in (
            PASSWORD.get_secret_value(),
            rig.token.get_secret_value(),
            second.token.get_secret_value(),
            state.get_secret_value(),
        ):
            assert value.encode() not in raw


@pytest.mark.asyncio
async def test_global_username_binding_prevents_ambiguous_workspace_login(rig: Rig) -> None:
    workspace = uuid4()
    settings = rig.settings.model_copy(
        update={"oauth_workspace_ids": (rig.principal.workspace_id, workspace)}
    )
    auth = OperatorAuth(rig.store, settings, clock=lambda: rig.clock[0])
    with pytest.raises(DomainError) as caught:
        await asyncio.to_thread(auth.create_operator, "operator-one", PASSWORD, workspace)
    assert caught.value.code == "OPERATOR_EXISTS"
    assert (
        await auth.login("operator-one", PASSWORD, "peer")
    ).principal.workspace_id == rig.principal.workspace_id
