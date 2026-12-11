"""Schema fixtures use internal SQL, not an approval service or cryptographic proof."""

from __future__ import annotations

import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from threading import Event
from time import monotonic
from uuid import UUID, uuid4

import pytest

from bhashadesk.errors import (
    ConflictError,
    DomainError,
    StorageBusyError,
    StorageError,
    ValidationError,
)
from bhashadesk.models import (
    AuditIssue,
    AuditRecord,
    AuditResult,
    AuditStatus,
    DocumentRecord,
    Invoice,
    IssueCode,
    RateLimitResult,
    money_to_paise,
)
from bhashadesk.store import SCHEMA_VERSION, TABLES, Store, audit_digest

SqlValue = str | int | bytes | None


@pytest.fixture
def store(tmp_path: Path) -> Store:
    instance = Store(tmp_path / "store.sqlite3")
    instance.initialize()
    return instance


def document(workspace: UUID | None = None, file_hash: str = "a" * 64) -> DocumentRecord:
    return DocumentRecord(
        document_id=uuid4(),
        workspace_id=workspace or uuid4(),
        subject="synthetic-actor",
        client_id="cli",
        file_hash=file_hash,
        filename="synthetic.pdf",
        media_type="application/pdf",
        stored_path=Path("var/synthetic.pdf"),
        size_bytes=17,
        created_at=datetime.now(UTC),
    )


def audit_record(
    source: DocumentRecord,
    invoice_number: str = "Synthetic-01",
    gstin: str | None = "27SYNTHETIC1Z0",
    revision: int = 1,
    review: bool = False,
) -> AuditRecord:
    invoice = Invoice.model_validate(
        {
            "document_id": source.document_id,
            "file_hash": source.file_hash,
            "vendor_name": "Synthetic vendor",
            "vendor_gstin": gstin,
            "invoice_number": invoice_number,
            "invoice_date": "2026-01-01",
            "subtotal": "1200.00",
            "gst": "216.00",
            "total": "1416.00",
        }
    )
    audit = AuditResult(
        audit_id=uuid4(),
        document_id=source.document_id,
        revision=revision,
        status=AuditStatus.NEEDS_REVIEW if review else AuditStatus.PASS,
        invoice=None if review else invoice,
        issues=(AuditIssue(code=IssueCode.MISSING_EVIDENCE, message="Missing evidence."),)
        if review
        else (),
        created_at=datetime.now(UTC),
    )
    return AuditRecord(
        workspace_id=source.workspace_id,
        subject=source.subject,
        client_id=source.client_id,
        audit_hash=audit_digest(audit),
        audit=audit,
    )


@dataclass(frozen=True)
class BoundFixture:
    document: DocumentRecord
    audit: AuditRecord
    ticket_id: UUID
    operator_id: UUID
    ledger_id: UUID
    idempotency_key: str


def prepare(
    store: Store,
    workspace: UUID | None = None,
    file_hash: str = "a" * 64,
    invoice_number: str = "Synthetic-01",
    gstin: str | None = "27SYNTHETIC1Z0",
    idempotency_key: str | None = None,
) -> BoundFixture:
    source = document(workspace, file_hash)
    record = audit_record(source, invoice_number, gstin)
    store.persist_document(source)
    store.persist_audit(record)
    fixture = BoundFixture(
        source, record, uuid4(), uuid4(), uuid4(), idempotency_key or uuid4().hex
    )
    now = int(datetime.now(UTC).timestamp())
    with store.transaction() as connection:
        connection.execute(
            """INSERT INTO operators
            (operator_id,workspace_id,username,password_hash,password_salt,password_kdf,
             kdf_n,kdf_r,kdf_p,pepper_key_id,created_at)
            VALUES (?,?,?,?,?,'scrypt',16384,8,1,?,?)""",
            (
                str(fixture.operator_id),
                str(source.workspace_id),
                fixture.operator_id.hex,
                b"synthetic hash" * 4,
                b"synthetic salt" * 2,
                "pepper-v1",
                now,
            ),
        )
        connection.execute(
            """INSERT INTO approval_tickets
            (ticket_id,workspace_id,document_id,audit_id,audit_revision,audit_hash,policy_version,
             subject,client_id,operation_digest,request_state_hash,idempotency_key,status,
             created_at,expires_at,otp_hash,encrypted_code,otp_key_id,state_key_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'PENDING',?,?,?,?,?,?)""",
            (
                str(fixture.ticket_id),
                str(source.workspace_id),
                str(source.document_id),
                str(record.audit.audit_id),
                record.audit.revision,
                record.audit_hash,
                "sop-v1",
                source.subject,
                source.client_id,
                record.audit_hash,
                hashlib.sha256(fixture.ticket_id.bytes).hexdigest(),
                fixture.idempotency_key,
                now,
                now + 300,
                "d" * 64,
                b"synthetic-ciphertext-not-a-real-code",
                "otp-v1",
                "state-v1",
            ),
        )
    return fixture


def ledger_values(fixture: BoundFixture) -> dict[str, SqlValue]:
    invoice = fixture.audit.audit.invoice
    assert invoice is not None
    return {
        "ledger_id": str(fixture.ledger_id),
        "workspace_id": str(fixture.document.workspace_id),
        "ticket_id": str(fixture.ticket_id),
        "document_id": str(fixture.document.document_id),
        "audit_id": str(fixture.audit.audit.audit_id),
        "subject": fixture.document.subject,
        "client_id": fixture.document.client_id,
        "idempotency_key": fixture.idempotency_key,
        "operator_id": str(fixture.operator_id),
        "file_hash": fixture.document.file_hash,
        "vendor_gstin": invoice.vendor_gstin,
        "invoice_number": invoice.normalized_invoice_number,
        "subtotal_paise": money_to_paise(invoice.subtotal),
        "gst_paise": money_to_paise(invoice.gst),
        "total_paise": money_to_paise(invoice.total),
        "currency": "INR",
        "created_at": int(datetime.now(UTC).timestamp()),
    }


def insert_ledger(connection: sqlite3.Connection, values: dict[str, SqlValue]) -> None:
    connection.execute(
        """INSERT INTO ledger_entries
        (ledger_id,workspace_id,ticket_id,document_id,audit_id,subject,client_id,idempotency_key,
         operator_id,file_hash,vendor_gstin,invoice_number,subtotal_paise,gst_paise,
         total_paise,currency,created_at)
        VALUES (:ledger_id,:workspace_id,:ticket_id,:document_id,:audit_id,:subject,
                :client_id,:idempotency_key,
                :operator_id,:file_hash,:vendor_gstin,:invoice_number,:subtotal_paise,:gst_paise,
                :total_paise,:currency,:created_at)""",
        values,
    )


def commit_fixture_ledger(store: Store, fixture: BoundFixture) -> None:
    with store.transaction() as connection:
        insert_ledger(connection, ledger_values(fixture))
        connection.execute(
            "UPDATE approval_tickets SET status='APPROVED',encrypted_code=NULL,"
            "approved_by_operator_id=? "
            "WHERE ticket_id=?",
            (str(fixture.operator_id), str(fixture.ticket_id)),
        )


def count(store: Store, table: str) -> int:
    assert table in TABLES
    with store.connection() as connection:
        value: object = connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        assert isinstance(value, int)
        return value


def test_wal_constraints_and_restart(store: Store) -> None:
    source = document()
    store.persist_document(source)
    for instance in (store, Store(store.path)):
        instance.initialize()
        with instance.connection() as connection:
            expected = {
                "journal_mode": "wal",
                "foreign_keys": 1,
                "busy_timeout": 5000,
                "synchronous": 2,
                "user_version": SCHEMA_VERSION,
            }
            for name, value in expected.items():
                assert connection.execute(f"PRAGMA {name}").fetchone()[0] == value
            row = connection.execute("SELECT document_id,size_bytes FROM documents").fetchone()
            assert row is not None and row[0] == str(source.document_id) and row[1] == 17
            migration = connection.execute(
                "SELECT version,checksum FROM schema_migrations"
            ).fetchone()
            script = files("bhashadesk").joinpath("migrations/001_initial.sql").read_bytes()
            assert migration[0] == 1 and migration[1] == hashlib.sha256(script).hexdigest()
            assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert count(store, "schema_migrations") == 1


def test_audit_roundtrip_immutable_revision_and_workspace_isolation(store: Store) -> None:
    source = document()
    store.persist_document(source)
    original = audit_record(source)
    store.persist_audit(original)
    assert Store(store.path).get_audit(source.workspace_id, original.audit.audit_id) == original
    with pytest.raises(DomainError) as captured:
        store.get_audit(uuid4(), original.audit.audit_id)
    assert captured.value.code == "AUDIT_NOT_FOUND"
    with pytest.raises(ConflictError):
        store.persist_audit(audit_record(source))
    revised = audit_record(source, revision=2, review=True)
    store.persist_audit(revised)
    assert store.get_audit(source.workspace_id, revised.audit.audit_id) == revised
    for statement in ("UPDATE audit_runs SET revision=3", "DELETE FROM audit_runs"):
        with pytest.raises(ConflictError), store.transaction() as connection:
            connection.execute(statement)
    assert count(store, "audit_runs") == 2


def test_audit_hash_and_document_binding_cannot_be_forged(store: Store) -> None:
    source = document()
    record = audit_record(source)
    with pytest.raises(ConflictError):
        store.persist_audit(record)
    store.persist_document(source)
    with pytest.raises(ValidationError):
        store.persist_audit(record.model_copy(update={"audit_hash": "0" * 64}))
    other_workspace = record.model_copy(update={"workspace_id": uuid4()})
    with pytest.raises(ConflictError):
        store.persist_audit(other_workspace)
    invoice = record.audit.invoice
    assert invoice is not None
    altered = record.audit.model_copy(
        update={"invoice": invoice.model_copy(update={"file_hash": "b" * 64})}
    )
    with pytest.raises(ConflictError):
        store.persist_audit(
            record.model_copy(update={"audit": altered, "audit_hash": audit_digest(altered)})
        )
    assert count(store, "audit_runs") == 0


def test_transaction_rollback_and_connection_closure(store: Store) -> None:
    with pytest.raises(RuntimeError, match="injected"), store.transaction() as connection:
        connection.execute(
            "INSERT INTO rate_limits VALUES (?,?,?,?,?,?)",
            (str(uuid4()), "actor", "test", 1, 60, 1),
        )
        raise RuntimeError("injected failure")
    assert count(store, "rate_limits") == 0
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")
    with store.connection() as read_connection:
        assert read_connection.execute("SELECT 1").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError):
        read_connection.execute("SELECT 1")


def test_returned_negative_outcome_commits_accounting(store: Store) -> None:
    workspace = uuid4()

    def record_denial() -> RateLimitResult:
        with store.transaction() as connection:
            connection.execute(
                "INSERT INTO rate_limits VALUES (?,?,?,?,?,?)",
                (str(workspace), "actor", "issue", 1, 60, 1),
            )
            return RateLimitResult(allowed=False, remaining=0, resets_at=datetime.now(UTC))

    assert record_denial().allowed is False
    assert count(store, "rate_limits") == 1


def test_identical_hash_rejected_only_at_committed_ledger(store: Store) -> None:
    first = prepare(store)
    commit_fixture_ledger(store, first)
    second = prepare(store, first.document.workspace_id, invoice_number="Different-02")
    with pytest.raises(ConflictError):
        commit_fixture_ledger(store, second)
    assert count(store, "documents") == 2 and count(store, "ledger_entries") == 1
    duplicates = store.find_duplicates(first.document.workspace_id, "a" * 64, None, "unused")
    assert duplicates.file_matches == (first.ledger_id,) and duplicates.invoice_matches == ()


def test_normalized_gstin_invoice_pair_rejected_and_lookup_normalizes(store: Store) -> None:
    first = prepare(store, invoice_number="  \uff41\uff42-01  ", gstin=" 27synthetic1z0 ")
    commit_fixture_ledger(store, first)
    second = prepare(store, first.document.workspace_id, "b" * 64, "ab-01", "27SYNTHETIC1Z0")
    with pytest.raises(ConflictError):
        commit_fixture_ledger(store, second)
    duplicates = store.find_duplicates(
        first.document.workspace_id, "b" * 64, " 27synthetic1z0 ", " \uff41b-01 "
    )
    assert duplicates.file_matches == () and duplicates.invoice_matches == (first.ledger_id,)


def test_null_gstin_dedups_only_by_hash_and_workspaces_are_isolated(store: Store) -> None:
    first = prepare(store, gstin=None)
    second = prepare(store, first.document.workspace_id, "b" * 64, gstin=None)
    third = prepare(store, gstin=None)
    for fixture in (first, second, third):
        commit_fixture_ledger(store, fixture)
    assert count(store, "ledger_entries") == 3
    result = store.find_duplicates(first.document.workspace_id, "a" * 64, None, "Synthetic-01")
    assert result.file_matches == (first.ledger_id,) and result.invoice_matches == ()
    assert store.find_duplicates(uuid4(), "a" * 64, None, "Synthetic-01").file_matches == ()


@pytest.mark.parametrize(
    "updates",
    [
        {"total_paise": -1},
        {"subtotal_paise": -1},
        {"gst_paise": -1},
        {"total_paise": 141601},
        {"currency": "USD"},
        {"total_paise": None},
        {"vendor_gstin": "27synthetic1z0"},
        {"invoice_number": " synthetic-01 "},
        {"subject": "another-actor"},
        {"client_id": "other-client"},
        {"workspace_id": str(uuid4())},
        {"audit_id": str(uuid4())},
        {"operator_id": str(uuid4())},
    ],
)
def test_ledger_constraints_and_audit_binding(store: Store, updates: dict[str, SqlValue]) -> None:
    fixture = prepare(store)
    with pytest.raises(ConflictError), store.transaction() as connection:
        insert_ledger(connection, {**ledger_values(fixture), **updates})
    assert count(store, "ledger_entries") == 0


def test_ledger_requires_approved_ticket_at_transaction_commit(store: Store) -> None:
    fixture = prepare(store)
    with pytest.raises(ConflictError), store.transaction() as connection:
        insert_ledger(connection, ledger_values(fixture))
    assert count(store, "ledger_entries") == 0
    with pytest.raises(ConflictError), store.transaction() as connection:
        connection.execute(
            "UPDATE approval_tickets SET status='APPROVED', encrypted_code=NULL,"
            "approved_by_operator_id=?",
            (str(fixture.operator_id),),
        )


def test_ledger_ticket_id_idempotency_and_immutability_constraints(store: Store) -> None:
    fixture = prepare(store)
    commit_fixture_ledger(store, fixture)
    for statement in ("UPDATE ledger_entries SET total_paise=0", "DELETE FROM ledger_entries"):
        with pytest.raises(ConflictError), store.transaction() as connection:
            connection.execute(statement)
    with pytest.raises(ConflictError), store.transaction() as connection:
        insert_ledger(connection, {**ledger_values(fixture), "ledger_id": str(uuid4())})
    second = prepare(store, fixture.document.workspace_id, "b" * 64, "Different-02")
    with store.transaction() as connection:
        row = connection.execute("PRAGMA index_list(ledger_entries)").fetchall()
        columns = {
            tuple(item[2] for item in connection.execute(f"PRAGMA index_info('{entry[1]}')"))
            for entry in row
            if entry[2]
        }
        assert ("workspace_id", "idempotency_key") in columns
    # Binding also rejects borrowing another operation's key.
    with pytest.raises(ConflictError), store.transaction() as connection:
        insert_ledger(
            connection, {**ledger_values(second), "idempotency_key": fixture.idempotency_key}
        )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE approval_tickets SET attempts=-1",
        "UPDATE approval_tickets SET attempts=4",
        "UPDATE approval_tickets SET status='UNKNOWN'",
        "UPDATE approval_tickets SET max_attempts=4",
        "UPDATE approval_tickets SET status='LOCKED',encrypted_code=NULL,attempts=2",
        "UPDATE approval_tickets SET status='EXPIRED'",
        "UPDATE approval_tickets SET attempts=3",
        "UPDATE approval_tickets SET audit_hash='"
        "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff'",
        "UPDATE approval_tickets SET subject='other'",
        "UPDATE approval_tickets SET expires_at=expires_at+1",
        "UPDATE approval_tickets SET request_state_hash='"
        "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff'",
    ],
)
def test_ticket_constraints_and_binding_are_enforced(store: Store, statement: str) -> None:
    prepare(store)
    with pytest.raises(ConflictError), store.transaction() as connection:
        connection.execute(statement)


def test_terminal_tickets_clear_ciphertext_and_cannot_be_reopened(store: Store) -> None:
    prepare(store)
    with store.transaction() as connection:
        connection.execute(
            "UPDATE approval_tickets SET status='LOCKED',attempts=3,encrypted_code=NULL"
        )
    with pytest.raises(ConflictError), store.transaction() as connection:
        connection.execute(
            "UPDATE approval_tickets SET status='PENDING',attempts=0,encrypted_code=x'01'"
        )


def test_nonpassing_audit_cannot_issue_ticket(store: Store) -> None:
    fixture = prepare(store)
    review = audit_record(fixture.document, revision=2, review=True)
    store.persist_audit(review)
    with pytest.raises(ConflictError), store.transaction() as connection:
        connection.execute(
            """INSERT INTO approval_tickets SELECT ?,workspace_id,document_id,?,?,?,policy_version,
            subject,client_id,operation_digest,?,?,'PENDING',0,3,created_at,expires_at,otp_hash,
            encrypted_code,otp_key_id,state_key_id,NULL FROM approval_tickets WHERE ticket_id=?""",
            (
                str(uuid4()),
                str(review.audit.audit_id),
                2,
                review.audit_hash,
                "f" * 64,
                uuid4().hex,
                str(fixture.ticket_id),
            ),
        )


def test_operator_session_rate_and_demo_constraints(store: Store) -> None:
    fixture = prepare(store)
    now = int(datetime.now(UTC).timestamp())
    with store.transaction() as connection:
        connection.execute(
            "INSERT INTO operator_sessions VALUES (?,?,?,?,?,?,NULL)",
            (
                str(uuid4()),
                str(fixture.document.workspace_id),
                str(fixture.operator_id),
                "e" * 64,
                now,
                now + 1800,
            ),
        )
        connection.execute(
            "INSERT INTO demo_runs VALUES (?,?,?,?,?,?,?)",
            (
                str(uuid4()),
                str(fixture.document.workspace_id),
                str(fixture.operator_id),
                uuid4().hex,
                "RUNNING",
                now,
                now + 1800,
            ),
        )
    for statement in (
        "UPDATE operators SET password_salt=x'01'",
        "UPDATE operators SET password_kdf='plain'",
        "UPDATE operator_sessions SET expires_at=created_at+9999",
        "UPDATE operator_sessions SET workspace_id='another-workspace'",
        "UPDATE demo_runs SET directory_name='../unsafe'",
        "UPDATE demo_runs SET status='INVALID'",
    ):
        with pytest.raises(ConflictError), store.transaction() as connection:
            connection.execute(statement)
    with pytest.raises(ConflictError), store.transaction() as connection:
        connection.execute("INSERT INTO rate_limits VALUES ('workspace','actor','login',1,60,-1)")


def test_two_connection_contention_is_retryable_and_readers_continue(store: Store) -> None:
    started = Event()

    def contend() -> float:
        started.set()
        before = monotonic()
        with pytest.raises(StorageBusyError) as captured, Store(store.path).transaction():
            pytest.fail("Contending writer unexpectedly acquired the lock")
        assert captured.value.retryable
        return monotonic() - before

    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.transaction() as connection:
            connection.execute(
                "INSERT INTO rate_limits VALUES ('workspace','actor','login',1,60,1)"
            )
            future = pool.submit(contend)
            assert started.wait(2)
            with store.connection() as reader:
                assert reader.execute("SELECT count(*) FROM rate_limits").fetchone()[0] == 0
            elapsed = future.result(timeout=8)
        assert 4.5 <= elapsed < 8
    assert count(store, "rate_limits") == 1


def test_deferred_transaction_and_integrity_failure_roll_back(store: Store) -> None:
    with pytest.raises(ConflictError), store.transaction(immediate=False) as connection:
        connection.execute("INSERT INTO rate_limits VALUES ('w','a','login',1,60,1)")
        connection.execute("INSERT INTO rate_limits VALUES ('w','a','login',1,60,2)")
    assert count(store, "rate_limits") == 0


@pytest.mark.parametrize("tamper", ["checksum", "newer_version", "user_version", "missing_table"])
def test_migration_drift_and_unknown_versions_fail_without_destroying_data(
    store: Store, tamper: str
) -> None:
    source = document()
    store.persist_document(source)
    with store.transaction() as connection:
        if tamper == "checksum":
            connection.execute("UPDATE schema_migrations SET checksum=?", ("0" * 64,))
        elif tamper == "newer_version":
            connection.execute("INSERT INTO schema_migrations VALUES (2,?,1)", ("f" * 64,))
        elif tamper == "user_version":
            connection.execute("PRAGMA user_version=2")
        else:
            connection.execute("DROP TABLE demo_runs")
    with pytest.raises(StorageError):
        store.initialize()
    assert count(store, "documents") == 1


def test_unversioned_foreign_database_is_never_replaced(tmp_path: Path) -> None:
    path = tmp_path / "foreign.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE unrelated(value TEXT)")
        connection.execute("INSERT INTO unrelated VALUES ('preserved')")
    connection.close()
    with pytest.raises(StorageError):
        Store(path).initialize()
    with sqlite3.connect(path) as check:
        assert check.execute("SELECT value FROM unrelated").fetchone()[0] == "preserved"
    check.close()


def test_corrupt_readonly_and_missing_database_errors_are_safe(
    store: Store, tmp_path: Path
) -> None:
    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"synthetic-sensitive-content-not-sqlite")
    with pytest.raises(StorageError) as captured:
        Store(corrupt).initialize()
    assert not captured.value.retryable and "sensitive" not in str(captured.value)
    store.path.chmod(0o400)
    try:
        with pytest.raises(StorageError):
            store.initialize()
    finally:
        store.path.chmod(0o600)
    with pytest.raises(StorageError), store.transaction() as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("INSERT INTO rate_limits VALUES ('w','a','read-only',1,60,1)")
    with pytest.raises(StorageError), Store(tmp_path / "missing.sqlite3").connection():
        pytest.fail("A missing database should not be created by connection()")
    assert not (tmp_path / "missing.sqlite3").exists()


def test_no_in_memory_database_or_connection_thread_sharing(store: Store) -> None:
    with pytest.raises(ValidationError):
        Store(Path(":memory:"))
    with store.connection() as connection, ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(connection.execute, "SELECT 1")
        with pytest.raises(sqlite3.ProgrammingError):
            future.result(timeout=2)


def test_failed_migration_rolls_back_ddl_and_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import bhashadesk.store as module

    original = module._statements

    def broken(script: str) -> tuple[str, ...]:
        return (*original(script), "INSERT INTO missing_table VALUES (1)")

    monkeypatch.setattr(module, "_statements", broken)
    instance = Store(tmp_path / "migration.sqlite3")
    with pytest.raises(StorageError):
        instance.initialize()
    with instance.connection() as connection:
        assert (
            connection.execute("SELECT name FROM sqlite_schema WHERE type='table'").fetchall() == []
        )
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
    monkeypatch.setattr(module, "_statements", original)
    instance.initialize()


def test_schema_has_only_contract_tables_and_no_plaintext_secret_columns(store: Store) -> None:
    with store.connection() as connection:
        names = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_schema WHERE type='table'")
        }
        assert names == TABLES
        for table in ("approval_tickets", "operators", "operator_sessions"):
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            assert not columns & {"otp", "code", "password", "token", "request_state"}


def test_parameterized_queries_do_not_interpret_invoice_text(store: Store) -> None:
    fixture = prepare(store, invoice_number="'; DROP TABLE documents; --")
    commit_fixture_ledger(store, fixture)
    matches = store.find_duplicates(
        fixture.document.workspace_id, "a" * 64, "27SYNTHETIC1Z0", "'; DROP TABLE documents; --"
    )
    assert matches.invoice_matches == (fixture.ledger_id,)
    assert count(store, "documents") == 1


def test_duplicate_idempotency_key_rolls_back_approval_and_ledger_together(store: Store) -> None:
    first = prepare(store)
    commit_fixture_ledger(store, first)
    second = prepare(
        store,
        first.document.workspace_id,
        "b" * 64,
        "Distinct-invoice",
        idempotency_key=first.idempotency_key,
    )
    with pytest.raises(ConflictError):
        commit_fixture_ledger(store, second)
    with store.connection() as connection:
        row = connection.execute(
            "SELECT status,encrypted_code FROM approval_tickets WHERE ticket_id=?",
            (str(second.ticket_id),),
        ).fetchone()
        assert row[0] == "PENDING" and row[1] is not None
    assert count(store, "ledger_entries") == 1


def test_pending_operation_is_unique_and_audit_binding_is_checked_on_insert(store: Store) -> None:
    fixture = prepare(store)
    with store.connection() as connection:
        row: sqlite3.Row | None = connection.execute(
            "SELECT * FROM approval_tickets WHERE ticket_id=?",
            (str(fixture.ticket_id),),
        ).fetchone()
        assert row is not None
        original: dict[str, SqlValue] = {}
        for key in tuple(row.keys()):
            value: object = row[key]
            assert isinstance(value, (str, int, bytes)) or value is None
            original[key] = value
    for binding in (
        {},
        {"audit_hash": "0" * 64},
        {"policy_version": "sop-v2"},
        {"audit_revision": 2},
        {"subject": "another-subject"},
        {"workspace_id": str(uuid4())},
        {"client_id": "another-client"},
    ):
        values: dict[str, SqlValue] = {
            **original,
            "ticket_id": str(uuid4()),
            "request_state_hash": hashlib.sha256(uuid4().bytes).hexdigest(),
            "idempotency_key": uuid4().hex,
            **binding,
        }
        # Change the operation digest only for binding tests, isolating the FK
        # failure from the separate pending-operation uniqueness constraint.
        if binding:
            values["operation_digest"] = "f" * 64
        columns = ",".join(values)
        placeholders = ",".join("?" for _ in values)
        with pytest.raises(ConflictError), store.transaction() as connection:
            connection.execute(
                f"INSERT INTO approval_tickets ({columns}) VALUES ({placeholders})",
                tuple(values.values()),
            )
    assert count(store, "approval_tickets") == 1


@pytest.mark.parametrize("payload", ["{}", "not json", '{"status":"PASS"}'])
def test_audit_payload_check_rejects_missing_or_malformed_fields(
    store: Store, payload: str
) -> None:
    fixture = prepare(store)
    with pytest.raises(ConflictError), store.transaction() as connection:
        connection.execute(
            """INSERT INTO audit_runs SELECT ?,workspace_id,document_id,subject,client_id,file_hash,
            2,policy_version,status,?,?,created_at FROM audit_runs WHERE audit_id=?""",
            (
                str(uuid4()),
                payload,
                hashlib.sha256(payload.encode()).hexdigest(),
                str(fixture.audit.audit.audit_id),
            ),
        )


def test_ledger_insert_and_ticket_update_rollback_after_injected_failure(store: Store) -> None:
    fixture = prepare(store)
    with pytest.raises(RuntimeError), store.transaction() as connection:
        insert_ledger(connection, ledger_values(fixture))
        connection.execute(
            "UPDATE approval_tickets SET status='APPROVED',encrypted_code=NULL,"
            "approved_by_operator_id=? WHERE ticket_id=?",
            (str(fixture.operator_id), str(fixture.ticket_id)),
        )
        raise RuntimeError("synthetic crash after both writes")
    with store.connection() as connection:
        row = connection.execute("SELECT status FROM approval_tickets").fetchone()
        assert row[0] == "PENDING"
    assert count(store, "ledger_entries") == 0


@pytest.mark.parametrize(
    "tamper",
    [
        "DROP INDEX unique_gstin_invoice",
        "DROP TRIGGER audit_runs_no_update",
        "DROP INDEX unique_gstin_invoice; "
        "CREATE INDEX unique_gstin_invoice ON ledger_entries(file_hash)",
    ],
)
def test_startup_rejects_missing_or_replaced_schema_guards(store: Store, tamper: str) -> None:
    source = document()
    store.persist_document(source)
    with store.transaction() as connection:
        for statement in tamper.split(";"):
            connection.execute(statement)
    with pytest.raises(StorageError):
        store.initialize()
    assert count(store, "documents") == 1
