CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY CHECK (version > 0),
    checksum TEXT NOT NULL CHECK (length(checksum) = 64 AND checksum NOT GLOB '*[^0-9a-f]*'),
    applied_at INTEGER NOT NULL CHECK (applied_at >= 0)
) STRICT;

CREATE TABLE documents (
    document_id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL,
    subject TEXT NOT NULL CHECK (length(trim(subject)) > 0),
    client_id TEXT NOT NULL CHECK (length(trim(client_id)) > 0),
    file_hash TEXT NOT NULL CHECK (length(file_hash) = 64 AND file_hash NOT GLOB '*[^0-9a-f]*'),
    filename TEXT NOT NULL CHECK (length(filename) BETWEEN 1 AND 256),
    media_type TEXT NOT NULL CHECK (media_type IN (
        'application/pdf', 'image/png', 'image/jpeg', 'image/webp'
    )),
    stored_path TEXT NOT NULL CHECK (length(stored_path) > 0),
    size_bytes INTEGER NOT NULL CHECK (size_bytes BETWEEN 1 AND 10000000),
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    UNIQUE (workspace_id, document_id, file_hash)
) STRICT;

CREATE TABLE audit_runs (
    audit_id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    subject TEXT NOT NULL CHECK (length(trim(subject)) > 0),
    client_id TEXT NOT NULL CHECK (length(trim(client_id)) > 0),
    file_hash TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    policy_version TEXT NOT NULL CHECK (policy_version = 'sop-v1'),
    status TEXT NOT NULL CHECK (status IN ('PASS', 'BLOCKED', 'NEEDS_REVIEW')),
    payload TEXT NOT NULL,
    audit_hash TEXT NOT NULL CHECK (audit_hash = bh_sha256(payload)),
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    CHECK ((CASE WHEN json_valid(payload) THEN
        json_type(payload) = 'object'
        AND json_extract(payload, '$.audit_id') IS audit_id
        AND json_extract(payload, '$.document_id') IS document_id
        AND json_extract(payload, '$.revision') IS revision
        AND json_extract(payload, '$.policy_version') IS policy_version
        AND json_extract(payload, '$.status') IS status
        AND unixepoch(substr(json_extract(payload, '$.created_at'), 1, 19) || 'Z') IS created_at
        AND json_type(payload, '$.issues') = 'array'
        AND (status != 'PASS' OR (
            json_type(payload, '$.invoice') = 'object'
            AND json_array_length(payload, '$.issues') = 0
        ))
        AND (status = 'PASS' OR json_array_length(payload, '$.issues') > 0)
        AND (json_type(payload, '$.invoice') = 'null' OR (
            json_type(payload, '$.invoice') = 'object'
            AND json_extract(payload, '$.invoice.document_id') IS document_id
            AND json_extract(payload, '$.invoice.file_hash') IS file_hash
            AND json_extract(payload, '$.invoice.currency') IS 'INR'
            AND bh_money(json_extract(payload, '$.invoice.subtotal')) IS NOT NULL
            AND bh_money(json_extract(payload, '$.invoice.gst')) IS NOT NULL
            AND bh_money(json_extract(payload, '$.invoice.total')) IS NOT NULL
        ))
        ELSE 0 END) IS TRUE),
    UNIQUE (workspace_id, document_id, revision),
    UNIQUE (workspace_id, audit_id, document_id, revision, audit_hash, policy_version, subject, client_id),
    FOREIGN KEY (workspace_id, document_id, file_hash)
        REFERENCES documents (workspace_id, document_id, file_hash)
) STRICT;

CREATE TRIGGER audit_runs_no_update BEFORE UPDATE ON audit_runs BEGIN
    SELECT RAISE(ABORT, 'audit revisions are immutable');
END;
CREATE TRIGGER audit_runs_no_delete BEFORE DELETE ON audit_runs BEGIN
    SELECT RAISE(ABORT, 'audit revisions are immutable');
END;

CREATE TABLE operators (
    operator_id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL,
    username TEXT NOT NULL CHECK (length(trim(username)) BETWEEN 1 AND 256),
    password_hash BLOB NOT NULL CHECK (length(password_hash) >= 32),
    password_salt BLOB NOT NULL CHECK (length(password_salt) >= 16),
    password_kdf TEXT NOT NULL CHECK (password_kdf = 'scrypt'),
    kdf_n INTEGER NOT NULL CHECK (kdf_n >= 16384 AND (kdf_n & (kdf_n - 1)) = 0),
    kdf_r INTEGER NOT NULL CHECK (kdf_r >= 8),
    kdf_p INTEGER NOT NULL CHECK (kdf_p >= 1),
    pepper_key_id TEXT NOT NULL CHECK (length(pepper_key_id) > 0),
    disabled INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1)),
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    UNIQUE (workspace_id, username),
    UNIQUE (workspace_id, operator_id)
) STRICT;

CREATE TABLE operator_sessions (
    session_id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL,
    operator_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE
        CHECK (length(token_hash) = 64 AND token_hash NOT GLOB '*[^0-9a-f]*'),
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    expires_at INTEGER NOT NULL CHECK (expires_at = created_at + 1800),
    revoked_at INTEGER CHECK (revoked_at IS NULL OR revoked_at >= created_at),
    FOREIGN KEY (workspace_id, operator_id) REFERENCES operators (workspace_id, operator_id)
) STRICT;

CREATE TABLE approval_tickets (
    ticket_id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    audit_id TEXT NOT NULL,
    audit_revision INTEGER NOT NULL CHECK (audit_revision >= 1),
    audit_hash TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    subject TEXT NOT NULL,
    client_id TEXT NOT NULL,
    operation_digest TEXT NOT NULL
        CHECK (length(operation_digest) = 64 AND operation_digest NOT GLOB '*[^0-9a-f]*'),
    request_state_hash TEXT NOT NULL
        CHECK (length(request_state_hash) = 64 AND request_state_hash NOT GLOB '*[^0-9a-f]*'),
    idempotency_key TEXT NOT NULL CHECK (length(idempotency_key) BETWEEN 1 AND 256),
    status TEXT NOT NULL CHECK (status IN (
        'PENDING', 'APPROVED', 'LOCKED', 'EXPIRED', 'REJECTED', 'INVALIDATED'
    )),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 3),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts = 3),
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    expires_at INTEGER NOT NULL CHECK (expires_at = created_at + 300),
    otp_hash TEXT NOT NULL CHECK (length(otp_hash) = 64 AND otp_hash NOT GLOB '*[^0-9a-f]*'),
    encrypted_code BLOB,
    otp_key_id TEXT NOT NULL CHECK (length(otp_key_id) > 0),
    state_key_id TEXT NOT NULL CHECK (length(state_key_id) > 0),
    approved_by_operator_id TEXT,
    CHECK ((status = 'PENDING' AND attempts < 3
            AND encrypted_code IS NOT NULL AND length(encrypted_code) > 0)
        OR (status != 'PENDING' AND encrypted_code IS NULL)),
    CHECK (status != 'LOCKED' OR attempts = 3),
    CHECK (status != 'APPROVED' OR approved_by_operator_id IS NOT NULL),
    UNIQUE (workspace_id, request_state_hash),
    UNIQUE (ticket_id, workspace_id, status),
    UNIQUE (ticket_id, workspace_id, document_id, audit_id, subject, client_id, idempotency_key),
    FOREIGN KEY (
        workspace_id, audit_id, document_id, audit_revision, audit_hash, policy_version, subject, client_id
    ) REFERENCES audit_runs (
        workspace_id, audit_id, document_id, revision, audit_hash, policy_version, subject, client_id
    ),
    FOREIGN KEY (workspace_id, approved_by_operator_id)
        REFERENCES operators (workspace_id, operator_id)
) STRICT;

CREATE UNIQUE INDEX one_pending_bound_operation ON approval_tickets (
    workspace_id, subject, client_id, document_id, audit_id, operation_digest
) WHERE status = 'PENDING';

CREATE TRIGGER ticket_requires_passing_audit BEFORE INSERT ON approval_tickets BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM audit_runs WHERE audit_id = NEW.audit_id
        AND workspace_id = NEW.workspace_id AND status = 'PASS'
    ) THEN RAISE(ABORT, 'ticket requires passing audit') END;
END;

CREATE TRIGGER ticket_binding_immutable BEFORE UPDATE ON approval_tickets
WHEN NEW.ticket_id IS NOT OLD.ticket_id OR NEW.workspace_id IS NOT OLD.workspace_id
    OR NEW.document_id IS NOT OLD.document_id OR NEW.audit_id IS NOT OLD.audit_id
    OR NEW.audit_revision IS NOT OLD.audit_revision OR NEW.audit_hash IS NOT OLD.audit_hash
    OR NEW.policy_version IS NOT OLD.policy_version OR NEW.subject IS NOT OLD.subject
    OR NEW.client_id IS NOT OLD.client_id OR NEW.operation_digest IS NOT OLD.operation_digest
    OR NEW.request_state_hash IS NOT OLD.request_state_hash
    OR NEW.idempotency_key IS NOT OLD.idempotency_key OR NEW.created_at IS NOT OLD.created_at
    OR NEW.expires_at IS NOT OLD.expires_at OR NEW.otp_hash IS NOT OLD.otp_hash
    OR NEW.otp_key_id IS NOT OLD.otp_key_id OR NEW.state_key_id IS NOT OLD.state_key_id
    OR NEW.max_attempts IS NOT OLD.max_attempts
BEGIN
    SELECT RAISE(ABORT, 'ticket binding is immutable');
END;

CREATE TRIGGER ticket_terminal_immutable BEFORE UPDATE ON approval_tickets
WHEN OLD.status != 'PENDING' BEGIN
    SELECT RAISE(ABORT, 'terminal ticket is immutable');
END;

CREATE TABLE ledger_entries (
    ledger_id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL,
    ticket_id TEXT NOT NULL UNIQUE,
    document_id TEXT NOT NULL,
    audit_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    client_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    operator_id TEXT NOT NULL,
    file_hash TEXT NOT NULL CHECK (length(file_hash) = 64 AND file_hash NOT GLOB '*[^0-9a-f]*'),
    vendor_gstin TEXT CHECK (vendor_gstin IS NULL OR (
        length(vendor_gstin) > 0 AND vendor_gstin IS bh_gstin(vendor_gstin)
    )),
    invoice_number TEXT NOT NULL CHECK (
        length(invoice_number) > 0 AND invoice_number IS bh_invoice_number(invoice_number)
    ),
    subtotal_paise INTEGER NOT NULL CHECK (subtotal_paise >= 0),
    gst_paise INTEGER NOT NULL CHECK (gst_paise >= 0),
    total_paise INTEGER NOT NULL CHECK (total_paise >= 0),
    currency TEXT NOT NULL CHECK (currency = 'INR'),
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    required_ticket_status TEXT NOT NULL DEFAULT 'APPROVED' CHECK (required_ticket_status = 'APPROVED'),
    UNIQUE (workspace_id, file_hash),
    UNIQUE (workspace_id, idempotency_key),
    FOREIGN KEY (ticket_id, workspace_id, document_id, audit_id, subject, client_id, idempotency_key)
        REFERENCES approval_tickets (
            ticket_id, workspace_id, document_id, audit_id, subject, client_id, idempotency_key
        ),
    FOREIGN KEY (ticket_id, workspace_id, required_ticket_status)
        REFERENCES approval_tickets (ticket_id, workspace_id, status) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (workspace_id, operator_id) REFERENCES operators (workspace_id, operator_id)
) STRICT;

CREATE UNIQUE INDEX unique_gstin_invoice ON ledger_entries (
    workspace_id, vendor_gstin, invoice_number
) WHERE vendor_gstin IS NOT NULL;

CREATE TRIGGER ledger_requires_audit_snapshot BEFORE INSERT ON ledger_entries BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM audit_runs AS audit WHERE audit.audit_id = NEW.audit_id
        AND audit.workspace_id = NEW.workspace_id AND audit.status = 'PASS'
        AND audit.file_hash = NEW.file_hash
        AND bh_gstin(json_extract(audit.payload, '$.invoice.vendor_gstin')) IS NEW.vendor_gstin
        AND bh_invoice_number(json_extract(audit.payload, '$.invoice.invoice_number')) IS NEW.invoice_number
        AND bh_money(json_extract(audit.payload, '$.invoice.subtotal')) IS NEW.subtotal_paise
        AND bh_money(json_extract(audit.payload, '$.invoice.gst')) IS NEW.gst_paise
        AND bh_money(json_extract(audit.payload, '$.invoice.total')) IS NEW.total_paise
    ) THEN RAISE(ABORT, 'ledger must match immutable audit') END;
END;

CREATE TRIGGER ledger_entries_no_update BEFORE UPDATE ON ledger_entries BEGIN
    SELECT RAISE(ABORT, 'ledger entries are immutable');
END;
CREATE TRIGGER ledger_entries_no_delete BEFORE DELETE ON ledger_entries BEGIN
    SELECT RAISE(ABORT, 'ledger entries are immutable');
END;

CREATE TRIGGER approved_ticket_requires_ledger BEFORE UPDATE OF status ON approval_tickets
WHEN NEW.status = 'APPROVED' BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM ledger_entries WHERE ticket_id = NEW.ticket_id
        AND workspace_id = NEW.workspace_id AND operator_id = NEW.approved_by_operator_id
    ) THEN RAISE(ABORT, 'approved ticket requires matching ledger') END;
END;

CREATE TABLE rate_limits (
    workspace_id TEXT NOT NULL,
    actor TEXT NOT NULL CHECK (length(actor) > 0),
    action TEXT NOT NULL CHECK (length(action) > 0),
    window_start INTEGER NOT NULL CHECK (window_start >= 0),
    window_seconds INTEGER NOT NULL CHECK (window_seconds > 0),
    count INTEGER NOT NULL CHECK (count >= 0),
    PRIMARY KEY (workspace_id, actor, action, window_start)
) STRICT;

CREATE TABLE demo_runs (
    run_id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL,
    operator_id TEXT NOT NULL,
    directory_name TEXT NOT NULL UNIQUE CHECK (
        length(directory_name) = 32 AND directory_name NOT GLOB '*[^0-9a-f]*'
    ),
    status TEXT NOT NULL CHECK (status IN ('RUNNING', 'COMPLETE', 'FAILED', 'EXPIRED')),
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    expires_at INTEGER NOT NULL CHECK (expires_at = created_at + 1800),
    FOREIGN KEY (workspace_id, operator_id) REFERENCES operators (workspace_id, operator_id)
) STRICT;
