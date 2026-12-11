"""Synchronous SQLite boundaries; async callers offload an entire operation.

Each context owns one connection in its calling thread. SQL normalization
functions enforce C2 even for internal direct writes; use Store connections for
all writes. No connection or transaction is retained on the Store instance.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path
from time import time
from typing import Final
from uuid import UUID

from pydantic import ValidationError as ModelValidationError

from bhashadesk.errors import (
    ConflictError,
    DomainError,
    StorageBusyError,
    StorageError,
    ValidationError,
)
from bhashadesk.models import (
    AuditRecord,
    AuditResult,
    DocumentRecord,
    DuplicateResult,
    Principal,
    money_to_paise,
    parse_money,
)

SCHEMA_VERSION: Final = 1
TABLES: Final = frozenset(
    {
        "schema_migrations",
        "documents",
        "audit_runs",
        "approval_tickets",
        "ledger_entries",
        "operators",
        "operator_sessions",
        "rate_limits",
        "demo_runs",
    }
)


def _payload(audit: AuditResult) -> str:
    value: object = json.loads(audit.model_dump_json())
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def audit_digest(audit: AuditResult) -> str:
    """SHA-256 of the canonical UTF-8 audit snapshot persisted by this module."""
    return hashlib.sha256(_payload(audit).encode("utf-8")).hexdigest()


def _hash(value: object) -> str | None:
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if isinstance(value, str) else None


def _gstin(value: object) -> str | None:
    return value.strip().upper() if isinstance(value, str) else None


def _invoice_number(value: object) -> str | None:
    return unicodedata.normalize("NFKC", value.strip()).upper() if isinstance(value, str) else None


def _money(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        return money_to_paise(parse_money(value))
    except ValueError:
        return None


def _text(row: sqlite3.Row, key: str) -> str:
    value: object = row[key]
    if not isinstance(value, str):
        raise StorageError()
    return value


def _integer(row: sqlite3.Row, key: str) -> int:
    value: object = row[key]
    if not isinstance(value, int):
        raise StorageError()
    return value


def _audit_record(row: sqlite3.Row) -> AuditRecord:
    try:
        audit = AuditResult.model_validate_json(_text(row, "payload"))
        digest = _text(row, "audit_hash")
        if audit_digest(audit) != digest:
            raise StorageError()
        return AuditRecord(
            workspace_id=UUID(_text(row, "workspace_id")),
            subject=_text(row, "subject"),
            client_id=_text(row, "client_id"),
            audit_hash=digest,
            audit=audit,
        )
    except (ModelValidationError, ValueError):
        raise StorageError() from None


def _storage_error(error: sqlite3.Error) -> DomainError:
    if isinstance(error, sqlite3.IntegrityError):
        return ConflictError()
    code = getattr(error, "sqlite_errorcode", 0)
    if isinstance(code, int) and code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return StorageBusyError()
    return StorageError()


def _statements(script: str) -> tuple[str, ...]:
    statements: list[str] = []
    pending = ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            statements.append(pending)
            pending = ""
    if pending.strip():
        raise StorageError()
    return tuple(statements)


def _validate_schema(connection: sqlite3.Connection, script: str) -> None:
    expected: dict[str, str] = {}
    for statement in _statements(script):
        match = re.match(r"\s*CREATE (?:UNIQUE )?(?:TABLE|INDEX|TRIGGER) (\w+)", statement)
        if match is None:
            raise StorageError()
        expected[match[1]] = " ".join(statement.split()).rstrip(";")
    actual = {
        _text(row, "name"): " ".join(_text(row, "sql").split()).rstrip(";")
        for row in connection.execute("SELECT name,sql FROM sqlite_schema WHERE sql IS NOT NULL")
    }
    if actual != expected:
        raise StorageError()


class Store:
    def __init__(self, path: Path) -> None:
        if str(path) == ":memory:" or str(path).startswith("file:"):
            raise ValidationError()
        self.path = path.absolute()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        connection: sqlite3.Connection | None = None
        try:
            if self.path.is_symlink() or not self.path.stat().st_mode & stat.S_IWUSR:
                raise StorageError()
            connection = sqlite3.connect(
                self.path.as_uri() + "?mode=rw",
                uri=True,
                timeout=5,
                isolation_level=None,
            )
            connection.row_factory = sqlite3.Row
            connection.create_function("bh_sha256", 1, _hash, deterministic=True)
            connection.create_function("bh_gstin", 1, _gstin, deterministic=True)
            connection.create_function("bh_invoice_number", 1, _invoice_number, deterministic=True)
            connection.create_function("bh_money", 1, _money, deterministic=True)
            connection.execute("PRAGMA busy_timeout=5000")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA synchronous=FULL")
            journal = connection.execute("PRAGMA journal_mode=WAL").fetchone()
            if journal is None or journal[0] != "wal":
                raise StorageError()
            yield connection
        except sqlite3.Error as error:
            raise _storage_error(error) from None
        except OSError:
            raise StorageError() from None
        finally:
            if connection is not None:
                try:
                    connection.close()
                except sqlite3.Error:
                    raise StorageError() from None

    @contextmanager
    def transaction(self, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            try:
                yield connection
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def initialize(self) -> None:
        try:
            script = files("bhashadesk").joinpath("migrations/001_initial.sql").read_text("utf-8")
            checksum = hashlib.sha256(script.encode("utf-8")).hexdigest()
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass  # Existing database contents are validated below, never replaced.
            else:
                os.close(descriptor)
        except OSError:
            raise StorageError() from None
        with self.transaction() as connection:
            names = {
                _text(row, "name")
                for row in connection.execute(
                    "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
            version = connection.execute("PRAGMA user_version").fetchone()
            if version is None or version[0] not in (0, SCHEMA_VERSION):
                raise StorageError()
            if not names:
                if version[0] != 0:
                    raise StorageError()
                # executescript commits implicitly; execute complete statements instead
                # so schema, triggers and version row share this one transaction.
                for statement in _statements(script):
                    connection.execute(statement)
                connection.execute(
                    "INSERT INTO schema_migrations(version,checksum,applied_at) VALUES (?,?,?)",
                    (SCHEMA_VERSION, checksum, int(time())),
                )
                connection.execute("PRAGMA user_version=1")
            else:
                if names != TABLES or version[0] != SCHEMA_VERSION:
                    raise StorageError()
                migrations = connection.execute(
                    "SELECT version,checksum FROM schema_migrations ORDER BY version"
                ).fetchall()
                if (
                    len(migrations) != 1
                    or _integer(migrations[0], "version") != SCHEMA_VERSION
                    or _text(migrations[0], "checksum") != checksum
                ):
                    raise StorageError()
            _validate_schema(connection, script)

    def persist_document(self, document: DocumentRecord) -> None:
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO documents
                (document_id,workspace_id,subject,client_id,file_hash,filename,media_type,
                 stored_path,size_bytes,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    str(document.document_id),
                    str(document.workspace_id),
                    document.subject,
                    document.client_id,
                    document.file_hash,
                    document.filename,
                    document.media_type,
                    str(document.stored_path),
                    document.size_bytes,
                    int(document.created_at.timestamp()),
                ),
            )

    def get_document(self, principal: Principal, document_id: UUID) -> DocumentRecord:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM documents WHERE workspace_id=? AND document_id=? "
                "AND subject=? AND client_id=?",
                (
                    str(principal.workspace_id),
                    str(document_id),
                    principal.subject,
                    principal.client_id,
                ),
            ).fetchone()
            if row is None:
                raise DomainError("DOCUMENT_NOT_FOUND", "The document is not available.")
            try:
                return DocumentRecord.model_validate(dict(row))
            except ModelValidationError:
                raise StorageError() from None

    def latest_audit(self, principal: Principal, document_id: UUID) -> AuditRecord | None:
        self.get_document(principal, document_id)
        with self.connection() as connection:
            row = connection.execute(
                "SELECT workspace_id,subject,client_id,audit_hash,payload FROM audit_runs "
                "WHERE workspace_id=? AND document_id=? ORDER BY revision DESC LIMIT 1",
                (str(principal.workspace_id), str(document_id)),
            ).fetchone()
            return None if row is None else _audit_record(row)

    def persist_audit(
        self,
        audit: AuditRecord,
        *,
        expected_revision: int | None = None,
        invalidate_pending: bool = False,
    ) -> None:
        if audit.audit_hash != audit_digest(audit.audit):
            raise ValidationError()
        with self.transaction() as connection:
            document = connection.execute(
                "SELECT file_hash,subject,client_id FROM documents "
                "WHERE workspace_id=? AND document_id=?",
                (str(audit.workspace_id), str(audit.audit.document_id)),
            ).fetchone()
            if document is None:
                raise ConflictError()
            if expected_revision is not None:
                if audit.subject != _text(document, "subject") or audit.client_id != _text(
                    document, "client_id"
                ):
                    raise ConflictError()
                latest = connection.execute(
                    "SELECT coalesce(max(revision),0) FROM audit_runs "
                    "WHERE workspace_id=? AND document_id=?",
                    (str(audit.workspace_id), str(audit.audit.document_id)),
                ).fetchone()
                if (
                    latest is None
                    or latest[0] != expected_revision
                    or audit.audit.revision != expected_revision + 1
                ):
                    raise ConflictError()
            if audit.audit.candidate is not None and audit.audit.candidate.file_hash != _text(
                document, "file_hash"
            ):
                raise ValidationError()
            connection.execute(
                """INSERT INTO audit_runs
                (audit_id,workspace_id,document_id,subject,client_id,file_hash,revision,
                 policy_version,status,payload,audit_hash,created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    str(audit.audit.audit_id),
                    str(audit.workspace_id),
                    str(audit.audit.document_id),
                    audit.subject,
                    audit.client_id,
                    _text(document, "file_hash"),
                    audit.audit.revision,
                    audit.audit.policy_version,
                    audit.audit.status.value,
                    _payload(audit.audit),
                    audit.audit_hash,
                    int(audit.audit.created_at.timestamp()),
                ),
            )
            if invalidate_pending:
                connection.execute(
                    "UPDATE approval_tickets SET status='INVALIDATED',encrypted_code=NULL "
                    "WHERE workspace_id=? AND document_id=? AND status='PENDING' "
                    "AND audit_revision<?",
                    (str(audit.workspace_id), str(audit.audit.document_id), audit.audit.revision),
                )

    def get_audit(self, workspace_id: UUID, audit_id: UUID) -> AuditRecord:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT workspace_id,subject,client_id,audit_hash,payload FROM audit_runs "
                "WHERE workspace_id=? AND audit_id=?",
                (str(workspace_id), str(audit_id)),
            ).fetchone()
            if row is None:
                raise DomainError("AUDIT_NOT_FOUND", "The audit is not available.")
            return _audit_record(row)

    def find_duplicates(
        self,
        workspace_id: UUID,
        file_hash: str,
        gstin: str | None,
        invoice_number: str,
    ) -> DuplicateResult:
        with self.connection() as connection:
            file_matches = connection.execute(
                "SELECT ledger_id FROM ledger_entries WHERE workspace_id=? AND file_hash=? "
                "ORDER BY ledger_id",
                (str(workspace_id), file_hash),
            ).fetchall()
            invoice_matches = (
                ()
                if gstin is None
                else connection.execute(
                    "SELECT ledger_id FROM ledger_entries WHERE workspace_id=? "
                    "AND vendor_gstin=? AND invoice_number=? ORDER BY ledger_id",
                    (str(workspace_id), _gstin(gstin), _invoice_number(invoice_number)),
                ).fetchall()
            )
            try:
                return DuplicateResult(
                    file_matches=tuple(UUID(_text(row, "ledger_id")) for row in file_matches),
                    invoice_matches=tuple(UUID(_text(row, "ledger_id")) for row in invoice_matches),
                )
            except ValueError:
                raise StorageError() from None
