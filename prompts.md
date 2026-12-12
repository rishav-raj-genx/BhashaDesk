# BhashaDesk MCP — Execution Plan

## How to Use This File

This is the sole planning deliverable. Do not implement the application while reviewing this file. The workspace was empty at first inspection on 2026-12-11; during drafting, a Git repository on `main` and a minimal `README.md` appeared. Neither was changed by this planning task. Reinspect live state at kickoff. Product name: **BhashaDesk MCP**; Python import: `bhashadesk`; the checkout directory need not be renamed.

Execute exactly six phases, each in a fresh agent chat. In that chat, paste the phase's kickoff prompt first, followed by its implementation prompts in order, and its closing prompt last. Every fenced prompt is an instruction to execute, not an invitation to propose another plan. Each prompt directs the agent to read the contracts in this file so it needs no previous conversation. Stop after the closing prompt; never start the next phase in the same chat.

Global execution rules:

- Work from the repository root. Inspect applicable `AGENTS.md`, targeted files and Git state first. Do not recursively scan the repository. Preserve unrelated files and existing environment files; never print secret values. No commit, push, deployment, account provisioning or external messages are authorized by this plan.
- Use Python 3.12 and `uv` only for Python installation, dependency locking and commands. Use `pnpm` exclusively for JavaScript: `pnpm install`, `pnpm add`, `pnpm <script>`, `pnpm exec`, or `pnpm dlx`. Never use another JavaScript package manager. Pin compatible versions in lockfiles; record tested versions instead of guessing future SDK APIs.
- Strict Python typing and TypeScript `strict: true`; no explicit or inferred TypeScript `any`, unchecked JSON casts, ignored type errors or indiscriminate missing-import exemptions. Validate external data with Pydantic/Zod. Use typed props, parameters, results, state and discriminated error unions. Prefer `const`, async/await, bounded inputs and explicit error handling.
- Exactly one FastAPI service, one local SQLite WAL database and one static React application. No Redis, Celery, vector database, Kubernetes, application microservices or paid auth SaaS. No application-code placeholders, TODO/FIXME markers, fake buttons, blanket exception suppression or personal usernames. Future files listed here are not permission to create empty implementations early.
- Every implementation prompt owns its named files and tests. It may update existing dependency manifests/lockfiles, `scripts/verify.py`, `scripts/smoke.py`, and this file only for the stated integration and evidence. No additional files without first updating the architecture ownership map and explaining the concrete need.
- Prior-phase repair is authorized only to restore an already specified contract. Report the failing evidence, name the earlier owner, make the smallest repair, and rerun that phase's gate before new work. Do not use repair permission to add features or weaken tests. An external prerequisite cannot be repaired by silently bypassing it.
- Every phase ends with lint, types, tests and the relevant build/smoke gates. Phases 1–4 have no frontend yet: frontend gates are explicitly not applicable, never falsely reported as passed. From Phase 5, `tsc`, frontend tests, Vite build and browser tests are mandatory.
- Test network failures with injected transports; test offline OCR and SQLite against the real libraries and files. Mocked provider calls prove failover contracts, not provider availability. Never call real providers in mandatory CI. Never claim a release, deployment, persistence or speed test passed without its captured output.
- A failed required gate leaves the phase unchecked. Record blockers, evidence and a resumable handover; do not manufacture success. All local gates run without API keys, a sibling repository or internet after dependencies/models are installed.

## Master Architecture & File Tree

Flow: authenticated upload → local text/OCR → evidence-backed extraction → deterministic policy audit → immutable audit snapshot → pending approval ticket → human Operator Console approval → atomic ledger insertion → MCP retry reads the committed result. The MCP transport is stateless; durable business state lives in SQLite. The operator's credentials and OTP never enter an LLM or MCP response.

Browser voice uses `hi-IN` / `en-IN` Web Speech when available, otherwise consented MediaRecorder → Groq Whisper; typed/local-bridge transcripts always work. Receipt OCR stays local. Optional cloud text extraction follows Gemini → Groq → regex and never decides policy.

Every line below is an exact repository-relative file and its first implementation/adoption prompt. Later integration owners are specified in their prompts. Directories are implied; no unlisted `__init__.py` files are needed because the Python package is deliberately flat. Generated lockfiles and committed synthetic fixtures are included; ignored runtime artifacts are listed separately.

```text
prompts.md                                      [owner: plan; updates: all closing prompts]
.gitignore                                      [owner: 1.1]
.python-version                                 [owner: 1.1]
.env.example                                    [owner: 1.1]
pyproject.toml                                  [owner: 1.1]
uv.lock                                         [owner: 1.1]
README.md                                       [owner: 1.1; expands: 3.6, 4.4, 6.4]
src/bhashadesk/__init__.py                        [owner: 1.1]
src/bhashadesk/settings.py                        [owner: 1.2]
src/bhashadesk/models.py                          [owner: 1.2]
src/bhashadesk/errors.py                          [owner: 1.2]
src/bhashadesk/telemetry.py                       [owner: 1.2]
src/bhashadesk/store.py                           [owner: 1.3]
src/bhashadesk/migrations/001_initial.sql          [owner: 1.3]
src/bhashadesk/ocr.py                             [owner: 2.2]
src/bhashadesk/gstin.py                           [owner: 2.3]
src/bhashadesk/policy.py                          [owner: 2.3]
src/bhashadesk/extraction.py                      [owner: 2.4]
src/bhashadesk/providers.py                       [owner: 2.4]
src/bhashadesk/workflow.py                        [owner: 2.4]
src/bhashadesk/auth.py                            [owner: 3.2]
src/bhashadesk/cimd.py                            [owner: 3.2]
src/bhashadesk/metadata.py                        [owner: 3.2]
src/bhashadesk/operator_auth.py                   [owner: 3.3]
src/bhashadesk/approvals.py                       [owner: 3.3]
src/bhashadesk/mcp_gateway.py                     [owner: 3.4]
src/bhashadesk/app.py                             [owner: 3.4; expands: 4.2, 4.3]
src/bhashadesk/oauth_client.py                    [owner: 3.5]
src/bhashadesk/uploads.py                         [owner: 4.2]
src/bhashadesk/api.py                             [owner: 4.2]
src/bhashadesk/asr.py                             [owner: 4.3]
src/bhashadesk/cli.py                             [owner: 4.4]
src/bhashadesk/demo.py                            [owner: 4.4]
scripts/verify.py                                [owner: 1.1; expands: every implementation phase]
scripts/smoke.py                                 [owner: 1.3; expands: 2.4, 3.5, 4.4, 5.4, 6.4]
scripts/fixtures.py                              [owner: 4.4]
scripts/export_openapi.py                        [owner: 4.2]
scripts/backup.py                                [owner: 6.3]
scripts/restore.py                               [owner: 6.3]
tests/conftest.py                                [owner: 1.2]
tests/test_foundation.py                         [owner: 1.2]
tests/test_store.py                              [owner: 1.3]
tests/test_ocr.py                                [owner: 2.2]
tests/test_policy.py                             [owner: 2.3]
tests/test_extraction.py                         [owner: 2.4]
tests/test_auth.py                               [owner: 3.2]
tests/test_cimd.py                               [owner: 3.2]
tests/test_approvals.py                          [owner: 3.3]
tests/test_mcp.py                                [owner: 3.4]
tests/test_oauth_client.py                       [owner: 3.5]
tests/test_api.py                                [owner: 4.2]
tests/test_asr.py                                [owner: 4.3]
tests/test_demo_cli.py                           [owner: 4.4]
tests/test_security.py                           [owner: 6.2]
tests/test_evals.py                              [owner: 6.2]
tests/test_operations.py                         [owner: 6.3]
tests/test_deployment.py                         [owner: 6.4]
fixtures/receipts/pass.pdf                       [owner: 4.4]
fixtures/receipts/gstin-required.png             [owner: 4.4]
fixtures/receipts/arithmetic.jpg                 [owner: 4.4]
fixtures/receipts/cap.webp                       [owner: 4.4]
fixtures/receipts/manifest.json                  [owner: 4.4]
fixtures/evals/cases.jsonl                       [owner: 6.2]
frontend/package.json                           [owner: 5.1]
frontend/pnpm-lock.yaml                         [owner: 5.1]
frontend/tsconfig.json                          [owner: 5.1]
frontend/vite.config.ts                         [owner: 5.1]
frontend/eslint.config.js                       [owner: 5.1]
frontend/index.html                             [owner: 5.1]
frontend/src/vite-env.d.ts                       [owner: 5.1]
frontend/src/main.tsx                           [owner: 5.1]
frontend/src/App.tsx                            [owner: 5.1; expands: 5.2, 5.3, 5.4]
frontend/src/styles.css                         [owner: 5.1; expands: 5.2]
frontend/src/api/schema.d.ts                     [owner: 5.2; generated from OpenAPI]
frontend/src/api/client.ts                       [owner: 5.2]
frontend/src/i18n.ts                             [owner: 5.2]
frontend/src/state.ts                            [owner: 5.2]
frontend/src/components/OperatorLogin.tsx         [owner: 5.2]
frontend/src/components/UploadPane.tsx            [owner: 5.2]
frontend/src/components/AuditCard.tsx             [owner: 5.2]
frontend/src/components/ApprovalQueue.tsx         [owner: 5.3]
frontend/src/components/VoiceControls.tsx         [owner: 5.3]
frontend/src/hooks/useVoice.ts                   [owner: 5.3]
frontend/src/components/DemoButton.tsx            [owner: 5.4]
frontend/tests/setup.ts                          [owner: 5.2]
frontend/tests/console.test.tsx                   [owner: 5.2; integration: 5.3 pending-poll fixture/assertions; 5.4 four-card demo response fixtures]
frontend/tests/voice-approval.test.tsx            [owner: 5.3]
frontend/playwright.config.ts                    [owner: 5.4]
frontend/e2e/operator.spec.ts                     [owner: 5.4]
frontend/public/_headers                         [owner: 6.4]
frontend/public/_redirects                       [owner: 6.4]
.github/workflows/ci.yml                         [owner: 6.3]
Dockerfile                                      [owner: 6.4]
.dockerignore                                   [owner: 6.4]
deploy/bhashadesk.service                        [owner: 6.4]
docs/architecture.md                            [owner: 3.5]
docs/security.md                                [owner: 6.2]
docs/deployment.md                              [owner: 6.4]
docs/operations.md                              [owner: 6.3]
docs/evaluation.md                              [owner: 6.2]
```

Ignored/generated runtime paths: `.venv/`, `.env`, `var/` (database, uploads, backups and secret keys), `artifacts/` (OpenAPI, reports and smoke outputs), `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `__pycache__/`, `frontend/node_modules/`, `frontend/dist/`, `frontend/test-results/`, and `frontend/playwright-report/`. No real document, credential, OTP, production database or microphone recording may be committed. Keep runtime files outside the static output.

## Shared Contracts — Read Before Every Prompt

### C1. Runtime, configuration and trust boundaries

Use FastAPI, Uvicorn, Pydantic v2, pydantic-settings, standard-library `sqlite3`, PyMuPDF (`pymupdf`), `rapidocr-onnxruntime`, Pillow, `httpx`, `aiohttp`, PyJWT with cryptography, `google-genai`, `groq`, Typer, and the official MCP Python SDK. Development tools: Ruff, mypy, pytest, pytest-asyncio, pytest-cov, pytest-socket, Hypothesis and pip-audit invoked through `uv`. `aiohttp` is specifically for a DNS-pinned CIMD connector; do not write a raw TLS client. Frontend: Vite, React 19, strict TypeScript, Tailwind CSS v4 with its Vite plugin, Lucide, Zod, Vitest, Testing Library, ESLint/typescript-eslint, openapi-typescript and Playwright. Do not add a frontend application framework or backend task queue.

Environment names: `BH_ENV` (`development|test|production`), `BH_AUTH_MODE` (`strict_oauth` default or `dev_bypass`), `BH_BIND_HOST` (default `127.0.0.1`), `BH_DATA_DIR`, `BH_PUBLIC_BASE_URL` (backend), `BH_CONSOLE_BASE_URL` (frontend), `BH_ALLOWED_ORIGINS`, `BH_ALLOWED_HOSTS`, `BH_OAUTH_ISSUER`, `BH_OAUTH_AUDIENCE`, `BH_OAUTH_JWKS_URL`, `BH_OAUTH_WORKSPACE_IDS` (explicit UUID allowlist), `BH_REGISTERED_CLIENT_IDS`, `BH_OTP_KEY_FILE`, `BH_STATE_KEY_FILE`, `BH_OPERATOR_PEPPER_FILE`, `BH_PROVIDER_MODE` (`offline|free_tier`), `BH_CLOUD_TEXT_CONSENT`, `BH_DEMO_ENABLED`, `GEMINI_API_KEY`, `GROQ_API_KEY`. Key files contain distinct random secrets, are not sample literals, and use owner-only permissions. OTP_KEY encrypts display codes; STATE_KEY computes domain-separated keyed hashes of OTPs and opaque request-state handles; OPERATOR_PEPPER protects operator credential hashing. `BH_PROVIDER_MODE=offline` is the safe default. A first-run CLI generates keys later; foundation tests create isolated keys in temporary directories.

Split configuration validation: importing schemas and opening a standalone store need no OAuth configuration; starting a strict OAuth HTTP listener requires valid issuer/audience/JWKS settings and key files, otherwise startup fails with a scrubbed actionable error. Production refuses `dev_bypass`, wildcard hosts/origins, insecure public URLs and demo access to the real ledger. Explicit local bypass requires a loopback bind, loopback socket peer and loopback Host/Origin; proxy forwarding headers cannot establish these facts. Do not permit localhost bypass behind a public tunnel.

All filesystem, SQLite, PDF/OCR, synchronous SDK, password-KDF and blocking key operations called from async handlers execute through `asyncio.to_thread()`. Create/use/close each SQLite connection entirely within one worker call; never send an open transaction across threads. OCR has two worker slots and bounded queue admission; a timed-out native call retains its slot until it actually ends because cancelling `to_thread()` does not kill the worker. CPU/memory/page bounds are enforced before rasterization.

### C2. Domain and deterministic SOP

Pydantic models use `extra='forbid'`, timezone-aware UTC timestamps, UUID identifiers and typed enums. Required types: `Principal(subject, workspace_id, client_id, scopes)`, `InvoiceCandidate`, `Invoice`, `OcrResult`, `FieldEvidence`, `AuditIssue`, `AuditResult`, `TicketPublic`, `OperatorTicket`, `ApprovalResult`, `LedgerEntry`, `VoiceIntent`, `ApiError`. Money enters as decimal strings, is parsed with `Decimal`, and persists as integer paise. Reject non-finite/negative values and more than two fractional digits; never round away a policy failure. JSON money is a two-decimal string. Currency is INR only.

An invoice contains document ID, raw-file SHA-256, vendor name, optional normalized GSTIN, invoice number, invoice date, subtotal, aggregate GST and total. GST is the explicit total tax or a verified sum of CGST/SGST/IGST components; do not add both. Normalize GSTIN to uppercase after trim. Invoice-number normalization is trim + Unicode NFKC + uppercase; retain punctuation, preserve the original for display. Evidence includes field, source page/line, exact text span and extraction method. Cloud candidates with unsupported amounts/identifiers never become authoritative invoices. Missing/ambiguous required fields yield `NEEDS_REVIEW`, which cannot be approved. A human correction creates a new immutable audit revision and invalidates pending tickets for the old revision.

Policy version `sop-v1`, with explicit boundary decisions:

- `GSTIN_REQUIRED`: total **>= ₹2,500.00** requires GSTIN. If GSTIN is supplied at any amount, validate regex `^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$` and Mod-36 checksum; otherwise issue `GSTIN_INVALID`. This domestic regular-GSTIN format is the supported scope; unsupported registration formats require review. Checksum is not proof of active registration.
- `ARITHMETIC_MISMATCH`: `abs(subtotal + gst - total) > ₹1.00` blocks; exactly ₹1.00 passes.
- `BILL_CAP_EXCEEDED`: total **> ₹15,000.00** blocks; exactly ₹15,000.00 passes.
- `DUPLICATE_FILE` or `DUPLICATE_INVOICE`: same workspace/raw SHA-256 or normalized `(vendor_gstin, invoice_number)` already committed to its ledger blocks. An absent GSTIN has no reliable vendor pair: apply hash dedup only and disclose that limitation. Do not invent a shared empty-GSTIN vendor identity. Workspace IDs come from trusted identities, never request payloads.

All issues accumulate; no first-error short-circuit. Audit statuses are `PASS|BLOCKED|NEEDS_REVIEW`. Only `PASS` is ticket-eligible; an OTP never overrides SOP. These are product SOP rules, not a claim about Indian tax law. Deterministic Python owns every decision, including after any extraction or human correction.

### C3. SQLite, approval and replay semantics

Schema version 1 has `schema_migrations`, `documents`, `audit_runs`, `approval_tickets`, `ledger_entries`, `operators`, `operator_sessions`, `rate_limits`, `demo_runs`. Include workspace and actor attribution, UTC integer times, immutable audit payload/hash/policy version and foreign keys. Enable `journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=5000`, `synchronous=FULL` on appropriate initialization/connections. No network filesystem and no multiple replicas sharing a local WAL file.

Ledger constraints: unique `(workspace_id,file_hash)`, partial unique `(workspace_id,vendor_gstin,invoice_number)` where GSTIN is not null, unique `ticket_id`, unique `(workspace_id,idempotency_key)`. Tickets bind subject, client, workspace, document/audit revision, operation digest, policy version and request-state hash. Reuse an existing pending ticket for the same bound operation instead of minting more OTP attempts. Rate-limit ticket issuance across replacement/expired tickets too.

Round 1 creates `PENDING` with `str(secrets.randbelow(9000) + 1000)`, `expires_at=created_at+300s`, `max_attempts=3`, `attempts=0`. Store a keyed HMAC for verification and authenticated encryption of the OTP for human display; use distinct server keys and constant-time comparisons. The only response permitted to reveal the code is the authenticated human `GET /api/v1/elicitations/pending`. It is `Cache-Control: no-store`, never telemetry. Round 1, MCP schemas/results/errors, document endpoints and logs contain neither OTP nor `debugPreviewCode`.

The human reads the code and explicitly submits it with confirmation to `POST /api/v1/elicitations/{ticket_id}/approve`. This endpoint requires an opaque operator session, not an MCP JWT, and a manual approval action. In one worker-thread SQLite `BEGIN IMMEDIATE`: load/bind ticket and immutable audit; obtain fresh server time after acquiring the lock; validate owner/workspace, state, expiry and policy; increment attempts for each well-formed submitted four-digit code; wrong code commits the attempt and third wrong code commits `LOCKED`; expired tickets commit `EXPIRED`; a correct code on attempt 1–3 rechecks dedup, inserts the ledger row and moves `PENDING -> APPROVED` atomically. Use returned typed outcomes so raising an HTTP error does not roll back failed-attempt accounting. Insert failure rolls back approval and insertion together; a retry is safe. Duplicate conflict invalidates the ticket without inserting another ledger entry.

`APPROVED`, `LOCKED`, `EXPIRED`, `REJECTED`, `INVALIDATED` are terminal. Repeating an already approved operation returns the same ledger ID to its bound authorized caller without a second write or a new attempt. Wrong workspace/actor never consumes someone else's attempts. Malformed submissions are rejected before code comparison and separately rate-limited. GET pending filters expiry without granting approval; it never extends TTL. On approval/reject/expiry/lock/invalidation remove encrypted display codes. Same exact transaction implementation serves every write path; CLI/demo cannot insert ledger rows directly.

Round 1 returns the actual SDK `InputRequiredResult` on protocol `2026-07-28`, with wire `resultType: "input_required"`, `inputRequests`, and opaque `requestState`. Ask the client to direct the human to the fixed, configured console URL and then retry; solicit a confirmation outcome, **not the OTP**. The operator approves out of band. Round 2 echoes the original arguments/state and a protocol-valid elicitation response; it checks the durable ticket and returns the original committed ledger entry only after operator approval. A client claiming approval without a committed ticket cannot cause a write. Still-pending retries remain input-required within the five-minute TTL. Decline/reject is terminal and writes no ledger. Unsupported protocol/capability is an explicit compatibility error before ticket creation; do not silently switch to a legacy in-band callback.

### C4. Authentication, OAuth and CIMD

The gateway is an OAuth **resource server**, not a new authorization server. Configure a trusted existing authorization server that can issue resource-audience JWT access tokens at no added service cost; never equate an ID token, arbitrary GitHub login token or locally generated test JWT with production OAuth. A usable issuer is a documented production prerequisite. Local strict-auth tests generate temporary asymmetric keys and signed access tokens; explicit localhost bypass is only for local demos.

JWT verification allows **RS256/ES256 only**, matches a trusted issuer and resource audience exactly, requires `exp`, `iat`, `sub`, validates optional `nbf`, bounded clock skew (30s), `kid`/key type, scopes and a trusted workspace mapping. Reject algorithm confusion, unknown keys, wrong token purpose, empty required claims and request-supplied key URLs. Fetch JWKS only from the configured trusted HTTPS location with bounded time/size and cache TTL (300s), one bounded refresh on unknown `kid`, and fail closed after expiry/network failure. No token passthrough to providers. `mcp:read` and `mcp:write` do not grant human operator privileges.

The configured issuer contract uses JWT header `typ=at+jwt`, a nonempty string `client_id`, a signed UUID `workspace_id` present in `BH_OAUTH_WORKSPACE_IDS`, and a space-separated string `scope`. No inferred `azp`/ID-token fallback, unsigned workspace header or default tenant. Validate this contract in tests and the deployment issuer probe; incompatible issuers require explicit supported configuration work, never permissive claim guessing. Local operator accounts bind to a provisioned workspace UUID using the same allowlist. Audit/status tools require `mcp:read`; submit requires both `mcp:read` and `mcp:write`.

RFC 9207 protects the OAuth **authorization response**, not JWT validation alone. The Typer CLI's browser authorization-code + PKCE S256 flow remembers issuer/state/resource and exact loopback callback, requires exactly one matching `iss` and `state` on both successful and error callbacks, and performs these checks before token exchange or rendering an OAuth error. No implicit/password grant. Use system browser and a temporary loopback listener; no tokens in command arguments, browser storage, logs or URLs after code exchange. No refresh-token persistence in this MVP.

Serve RFC 9728 at `/.well-known/oauth-protected-resource` and the resource-specific `/.well-known/oauth-protected-resource/mcp`, advertising the canonical `/mcp` resource, trusted authorization server(s), scopes and header bearer support. A 401 includes a correct `WWW-Authenticate: Bearer resource_metadata="..."` challenge; insufficient scope is 403. Metadata is public; health is minimal; business routes are authenticated.

CIMD is metadata, **not authentication or authority to grant scopes**. For a verified JWT's URL-valued client ID, screen that exact metadata document; opaque IDs are accepted only from an explicit registered-client allowlist. The authorization server still owns OAuth client registration/metadata validation. The screening module never trusts an arbitrary query/body `client_id` or lets returned metadata choose issuer, JWKS or privileges.

Fetch policy: HTTPS, port 443, no userinfo/fragment, no literal or DNS-resolved private/loopback/link-local/multicast/reserved/unspecified/non-global IP, including IPv4-mapped IPv6. Resolve and validate **every** A/AAAA result; block mixed public/private responses and empty resolution. Pin the vetted addresses in an `aiohttp` connector resolver so the connection cannot re-resolve to a private address; preserve original hostname for TLS/SNI and certificate validation. Disable redirects and environment proxy use. Disable response decompression and reject non-identity encoding; stream at most **16,384 bytes**, including when Content-Length lies or is absent. One **3s total deadline** includes DNS/connect/TLS/read. Require JSON object, exact string equality between requested URL and returned `client_id`, bounded redirect URI list, no wildcard redirects, valid metadata types. Cache successful validated documents for at most 300s in a 128-entry TTL/LRU cache; never serve stale on failure. Cache miss/refresh revalidates DNS and pins connections. Limit concurrent fetches to four and reject overload explicitly.

Operator auth is separate: locally provisioned named operator accounts, scrypt password hashes with per-user random salt and server pepper, generic login errors, SQLite rate limits, 256-bit opaque session token stored only hashed server-side, 30-minute absolute TTL, revocation/logout. Console keeps the session token in memory only, supplied as a Bearer token to operator REST routes; no local/session storage. Reload requires login. This avoids cross-site third-party-cookie dependencies on Cloudflare Pages. Require HTTPS outside localhost and explicit CORS/Origin rules. Only human sessions may access pending codes or approve/reject. MCP JWTs must fail on those routes even if they contain an `operator` claim. These controls establish a credential boundary; no software can prove a credential holder is physically human, so do not claim that.

### C5. REST, upload, voice and demo contracts

`create_app(settings: Settings) -> FastAPI` owns lifespan and injects services; no network/file I/O during import. REST envelope errors: `{error: {code, message, trace_id, retryable}}`; never include secrets, OCR text or raw exceptions. Use 401/403 auth, 404 invisible/not-found, 409 conflict/replay-invalid, 410 expired, 413 too large, 415 unsupported, 422 invalid/review-required, 429 rate/busy, 503 dependency unavailable. Locked tickets return 423. A deliberate wrong-code response is 422 with remaining attempts but no code. All routes document exact schemas in OpenAPI.

API prefix `/api/v1`: `POST /operator/login`, `POST /operator/logout`, `GET /operator/me`; `POST /documents` multipart `file`; `GET /documents/{id}`; `GET /documents/{id}/content`; `POST /documents/{id}/audit`; `PATCH /documents/{id}/fields` with audit revision precondition; `POST /documents/{id}/submit` with `Idempotency-Key`; `GET /elicitations/pending`; `POST /elicitations/{id}/approve` body `{code, confirmed: true}` and `Idempotency-Key`; `POST /elicitations/{id}/reject`; `GET /ledger` cursor pagination; `POST /voice/transcripts`; `POST /voice/audio`; `POST /demo/runs`; `GET /demo/runs/{id}`. Operator sessions authorize console operations. MCP calls use service functions after JWT checks, never borrow operator sessions. Voice bridge `/voice/transcripts` also accepts OAuth with `voice:submit`; it cannot approve or read OTPs. `/health/live` and `/health/ready` return minimal status, with readiness failing when durable storage/required OCR assets are unavailable.

Document cap is exactly **10,000,000 bytes** (decimal 10 MB). Count streamed bytes regardless of declared length, bound multipart overhead separately at 10,100,000, reject multiple files/excess fields, clean temporary files on every outcome. Permit only PDF/PNG/JPEG/WebP after magic bytes **and parser validation**; declared MIME/extension cannot override content. Use random internal IDs, never user paths; sanitize display basename, Unicode controls, traversal and length. No active HTML/SVG, PDF JavaScript execution, remote document fetch or arbitrary file paths. Restrict PDF to 20 pages and images/rendering to 20 megapixels per page with a 100-megapixel document budget. Reject encrypted/corrupt PDFs and decompression bombs; return actionable errors. Do not inline untrusted PDF in a privileged same-origin frame; use safe raster preview or download with attachment/nosniff headers.

ASR has a separate allowlist of validated WebM/Opus, Ogg/Opus and WAV, maximum 10,000,000 bytes/60 seconds; enforce actual decoded/container duration, not client duration. Use `ffprobe` in a bounded subprocess through `asyncio.to_thread`, with a local temporary input and a protocol allowlist that prevents network reads. No general FFmpeg transcode pipeline. Document this optional system prerequisite; typed/bridge transcripts remain available if absent. Groq model is `whisper-large-v3-turbo`, consent required, finite timeout, no retained audio. Provider failure returns typed transcript-needed state; never invent words. `VoiceIntent` is `UPLOAD|AUDIT|SUBMIT|SHOW_PENDING|UNKNOWN`; approval/rejection requires the manual operator UI, not speech. Preserve original Hindi/Hinglish/English transcript, normalize Devanagari digits and common commands deterministically, and ask for clarification for ambiguity.

Four committed synthetic receipts isolate the three blocking SOP categories: pass `1200.00 + 216.00 = 1416.00` with valid synthetic GSTIN; GSTIN-required `2600.00 + 468.00 = 3068.00` with no GSTIN; arithmetic `1200.00 + 216.00` but stated total `1400.00` with valid GSTIN; cap `15000.01 + 0.00 = 15000.01` with valid GSTIN. Use distinct invoice numbers, no real vendor/person/bank data and fixed synthetic dates. Generate GSTIN check digit from a clearly synthetic base and independently verify against golden test vectors. Fixture types deliberately cover PDF, PNG, JPEG, WebP. A manifest records file hashes, expected fields, issue codes and license/provenance.

One click starts an isolated SQLite **demo database per run** under `var/demo/<random-id>/`, executes real upload/OCR/extraction/audit/submit services offline and shows four results plus the pass ticket. The UI then asks the human to confirm the displayed OTP; one click must not silently approve. Human approval uses the same transactional service. Demo tokens/routes are bound to run + operator session, have 30-minute expiry, and cannot access the production DB. No demo schema shortcut: use the same migrations. Demo routes accept only bundled fixture IDs, not filesystem paths. A selected demo-run header routes operator calls only after ownership validation. The backend resolves that header to a server-owned store; never let user headers choose arbitrary paths.

The review target is <=15 seconds from an already authenticated click to all four audit cards plus pending approval, measured on a documented warm reference machine with providers/network disabled. Report actual click-to-ledger time for a human confirmation separately; human typing and cold model/install time cannot be guaranteed. Public deployments may expose a disposable demo only behind normal operator authentication. Do not ship shared public operator credentials or auto-login production visitors.

### C6. Verification and evidence contract

`scripts/verify.py --phase N` is a real subprocess runner, not a success-printing wrapper. It runs from root, fails on missing owned files, stops/nonzero on failed commands, captures scrubbed command/exit/timing evidence in `artifacts/phase-N/`, and never prints credentials. Its phase manifest explicitly selects cumulative test files owned through N so a fresh phase can rerun a previous gate. No `--pass-with-no-tests`, skipped required tests or fabricated totals.

For every N: `uv run ruff check src tests scripts`, `uv run ruff format --check src tests scripts`, `uv run mypy src scripts`, `uv run pytest <cumulative explicit test paths> -q --disable-socket --allow-unix-socket`, and `uv build --out-dir artifacts/build` plus `uv run python scripts/smoke.py --phase N`. SQLite smoke uses a real temporary file and a restart. Tests requiring local TCP use a narrowly scoped pytest-socket localhost allowlist, never a global internet allowance. From N=5 additionally: `pnpm --dir frontend lint`, `pnpm --dir frontend typecheck` (`tsc --noEmit`), `pnpm --dir frontend test` (`vitest run`), `pnpm --dir frontend build` (`vite build`), and `pnpm --dir frontend test:e2e` (Playwright against real local backend). Gate 6 adds offline evals, backup/restore and container smoke; dependency vulnerability checks are an explicit online release gate, never mislabeled offline.

Each handover records revision/status if Git exists, touched files, exact commands/exits/test counts, artifacts, policy/schema/SDK versions, runnable entrypoints, unresolved external prerequisites and the next kickoff prompt ID. Test runs may create ignored artifacts only. Opening/closing prompts inspect every touched file and own remediation for their phase. Approval/publication is outside these gates.

## Phase Status Tracker

All commands below run from root. Check a box only after its closing audit passes. Evidence is blank-by-design until execution, not a fabricated result.

| Phase | Status | Exact gate command | Required evidence |
| --- | --- | --- | --- |
| 1 | [x] | `uv run python scripts/verify.py --phase 1` | 2026-12-11 closing audit: exit 0; Ruff, format, strict mypy, 184 foundation/store tests (no skips), wheel/resource inspection and subprocess WAL/restart smoke all exit 0. Python 3.12.13; SQLite 3.53.1; MCP/mcp-types 2.3.0 (2026-07-28 type/wire check). Schema 1; persisted row verified; temporary files cleaned. Evidence: `artifacts/phase-1/verification.json`, `artifacts/phase-1/restart-smoke.json`; wheel: `artifacts/build/bhashadesk-0.1.0-py3-none-any.whl`. Remediated ambient Decimal precision loss, startup accepting missing schema guards, and stale README status. Frontend N/A. Optional adapter tested with compatibility doubles; providers/OCR/HTTP not validated. Next: 2.1 in a fresh chat. |
| 2 | [x] | `uv run python scripts/verify.py --phase 2` | 2026-12-11 closing audit: root and isolated offline gates exit 0; Ruff, format, strict mypy, 387 cumulative tests (no skips), wheel/source/migration inspection and real OCR-to-audit SQLite subprocess restart smoke pass. Five audits persist: PASS, GSTIN_REQUIRED, ARITHMETIC_MISMATCH, BILL_CAP_EXCEEDED and scanned NEEDS_REVIEW; no tickets/ledger rows. Keys and sibling traceguard absent in isolated run; no public Python sockets. Schema 1 / sop-v1; Python 3.12.13, PyMuPDF 1.28.2, RapidOCR 1.4.4, ONNX Runtime 1.32.0. Golden equalities, SDK transport failover, retained worker slots, correction race/rollback pass. Fixed stale README and scrubbed smoke assertion failures. Hindi scans unsupported; live provider availability unverified; frontend N/A. Evidence: `artifacts/phase-2/closing-audit.md`, `verification.json`, `closing-isolated-verification.json`, `pipeline-smoke.json`; next: 3.1 in a fresh chat. |
| 3 | [x] | `uv run python scripts/verify.py --phase 3` | 2026-12-11 closing audit: exit 0; Ruff, format, strict mypy, 702 cumulative tests (no skips), wheel/source resources and real offline OCR/JWT/MCP/operator/DB reopen smoke pass. Reproduced and repaired callback shutdown blocked by an accepted partial HTTP request; updated stale README. 57 named C3/C4 invariant checks mapped; actual SDK/ASGI wire and installed SDK aliases inspected. MCP/mcp-types 2.3.0; protocol 2026-07-28; schema 1 / sop-v1. Strict smoke uses temporary test-only JWT keys and preserves exactly one ledger row on replay/reopen. Production issuer configuration and credential-backed compatibility remain external prerequisites; no deployment claim. Frontend N/A. Evidence: `artifacts/phase-3/closing-audit.md`, `closing-gap-plan.md`, `closing-invariant-map.md`, `closing-sdk-wire.json`, `closing-verification.json`, `security-smoke.json`. Next: 4.1 in a fresh chat. |
| 4 | [x] | `uv run python scripts/verify.py --phase 4` | 2026-12-11 closing audit: all local gates exit 0; Ruff/format/strict mypy, 808 cumulative tests (no skips), reproducible PDF/PNG/JPEG/WebP fixtures, deterministic 17-route OpenAPI, wheel/fixture equality and real HTTP/operator/approval/demo/fresh-interpreter DB restart smoke pass. Repaired failed demo admission cleanup, WebM DocType validation, CLI URL logging and blocking provisioning/MIME calls; preserved Phase 3 auth/transaction contracts and scan review warnings. Authenticated demo 1.617s on Apple M2/macOS ARM64 offline. ffprobe 9.1 real tests and missing-binary degradation pass; live providers/production issuer unverified; frontend N/A. Evidence: `artifacts/phase-4/closing-audit.md`, `closing-gap-plan.md`, `closing-verification.json`, `closing-source-inspection.json`, `demo-timing.json`, `http-smoke.json`, `artifacts/openapi.json`, `fixtures/receipts/manifest.json`. Next: 5.1 in a fresh chat. |
| 5 | [ ] | `uv run python scripts/verify.py --phase 5` | 2026-12-12: 5.1–5.3 implemented. Phase 4 reverified at kickoff (808 backend tests and lint/types/wheel/HTTP restart smoke). Connected bilingual UI now has manual authenticated approval polling, code/confirmation forms, terminal ledger/audit refresh, suggestion-only Web Speech/consented recorder/typed-bridge controls and lifecycle cleanup. Final 5.3 ESLint, strict TS, 56 unit/component tests and Vite build exit 0. HTTP and browser capture APIs are simulated in these tests; real microphone/cloud ASR unverified. Approval sends the existing server-bound key; per-action UUIDs are stable locally. Pending responses omit invoice amounts; only matching loaded audit details are displayed. Full Phase 5 remains pending 5.4–5.5: isolated demo UI, pinned Chromium, real HTTP/DB browser proof and closing audit. Prefix frontend pnpm commands on this machine with `PNPM_CONFIG_IGNORE_WORKSPACE=true`. Evidence: `artifacts/phase-5/step-5.3-audit.md`, `step-5.3-verification.json`; next: 5.4. |
| 6 | [ ] | `uv run python scripts/verify.py --phase 6` | Security/evals, CI parity, restore/container proof, release prerequisite report |

## Phase 1 — Foundation, Standalone Telemetry/Scrubber, Domain Schemas & SQLite WAL Store

Goal: a typed, installable offline Python foundation with durable schema and safe observability. Files owned: those assigned to 1.1–1.3 above. Out of scope: OCR, policy implementation, cloud calls, authentication listeners, MCP, REST, frontend and deployment. The scaffold kickoff is followed by two atomic implementation prompts and a closing audit.

### Prompt 1.1 — Phase Kickoff & Prior-Phase Audit

```text
Implement Phase 1 kickoff for BhashaDesk MCP from the repository root. Read prompts.md's How to Use, architecture, C1–C6, tracker and Phase 1. Audit applicable AGENTS.md and targeted root files. Run `git status --short --branch` and `git log -1 --oneline` only if Git exists; if this is still an empty non-Git workspace, report it and do not initialize Git or invent a base revision. Check `uv --version`, `uv python find 3.12`, `node --version`, `pnpm --version`, and `git --version`; report missing tools and resolve compatible Python with uv. Select a supported Node LTS compatible with the chosen Vite release; record exact versions. Never print environment values.

Create or extend only .gitignore, .python-version, .env.example, pyproject.toml, uv.lock, README.md, src/bhashadesk/__init__.py and scripts/verify.py. Preserve any existing README content when adding setup guidance. Create directories required by this phase, not empty future modules. Set Python >=3.12,<3.13, an installable src-layout wheel, package migration SQL as data, and strict Ruff/mypy/pytest configuration. Lock C1 backend/development dependencies using uv; check installed MCP types support protocol 2026-07-28 InputRequiredResult and record the actual tested version. If a mandatory dependency cannot resolve on the target platform, report a blocker rather than silently replace it. Do not import or run providers during setup. Do not require ../traceguard or add a sibling path dependency.

.env.example documents C1 names with disabled providers, strict_oauth default and no actual secrets; required URLs/secret paths are explained in comments, not deceptive working defaults. README describes phase status and local prerequisites. __init__.py exports only a package version with no side effects. verify.py defines typed phase manifests and checked subprocess execution; Phase 1's final gate must fail until its real tests/store/smoke exist. Do not fake passing empty tests. Add all runtime/generated paths from the architecture to .gitignore.

Verification now: `uv sync --locked --group dev`; `uv run python -c "import bhashadesk; print(bhashadesk.__version__)"`; `uv run ruff check src scripts`; `uv run mypy src scripts`; `uv build --out-dir artifacts/build`. These are scaffold checks, not Phase 1 sign-off. Output a Pass/Fail toolchain/layout audit, dependency compatibility evidence and execution plan for 1.2–1.4. No application endpoints, Git writes or next-phase work.
```

### Prompt 1.2 — Typed Contracts, Settings and Standalone Telemetry

```text
Implement this bounded Phase 1 step from root. Read prompts.md C1–C6 and existing pyproject.toml/__init__.py/verify.py. Own src/bhashadesk/settings.py, models.py, errors.py, telemetry.py, tests/conftest.py and tests/test_foundation.py; amend dependency configuration only if needed. Stay out of SQLite implementation, OCR, networking, endpoints and frontend.

Define Settings(BaseSettings), load_settings() -> Settings, and validate_server_settings(settings: Settings) -> None with the split validation and safe defaults in C1. Define all C2 model fields and enums, plus frozen typed inputs/results for C3 transactions; Decimal serialization must be exact two-decimal strings. Define DomainError(code: str, safe_message: str, retryable: bool = False) and specific subclasses for validation, authorization, expiry, lockout, conflict, storage busy and dependency failure. No raw exception bodies in public errors. Configured secrets are SecretStr or permission-checked key files, never repr-visible.

Build a stdlib-only telemetry core: parse_traceparent(value: str | None) -> TraceContext; scrub(value: object) -> object; span(name: str, attributes: Mapping[str, object]) -> context manager; emit_event(name: str, attributes: Mapping[str, object]) -> None. Validate W3C version/length/hex/flags and reject all-zero IDs; use contextvars, independent child IDs, UTC duration and structured JSON logging. Recursively redact authorization, cookies, API keys, OTP/code/requestState, phone/email/PAN/GSTIN/account-like values and document bodies. Prefer allowlisted scalar event fields to regex-only protection; sanitize exception messages and never log full OCR/transcripts. Preserve trace correlation without accepting attacker-controlled huge values.

Optional traceguard bridge: discover an installed adapter through importlib metadata/entry points and a typed sink protocol; never import a sibling filesystem path. Missing package is normal. If installed but incompatible, emit one already-scrubbed compatibility warning and keep local logging; document the reason, do not silently swallow exceptions or assume a nonexistent package API. Send only scrubbed events to either sink.

Write tests in this same step for invalid config, strict startup prerequisites versus offline imports, monetary roundtrips, forbidden model extras, zero/invalid trace IDs, concurrent context isolation, nested secret/PII redaction, safe exceptions, missing traceguard and a controlled installed adapter. Test doubles for optional adapters are explicitly compatibility tests.

Run `uv run ruff check src tests scripts`; `uv run ruff format --check src tests scripts`; `uv run mypy src scripts`; `uv run pytest tests/test_foundation.py -q --disable-socket --allow-unix-socket`. Fix all failures before 1.3 and report counts/exit codes, not a general assurance.
```

### Prompt 1.3 — Versioned WAL Store and Durable Boundaries

```text
Implement Phase 1 storage from root after reading prompts.md C2, C3 and C6 plus existing models/settings/errors. Own src/bhashadesk/store.py, src/bhashadesk/migrations/001_initial.sql, tests/test_store.py and scripts/smoke.py; update scripts/verify.py's Phase 1 manifest. No approval algorithm, HTTP, OCR, cloud or frontend work.

Define Store(path: Path), initialize() -> None, connection() -> ContextManager[sqlite3.Connection], transaction(immediate: bool = True) -> ContextManager[sqlite3.Connection], persist_document(document: DocumentRecord) -> None, persist_audit(audit: AuditRecord) -> None, get_audit(workspace_id: UUID, audit_id: UUID) -> AuditRecord, find_duplicates(workspace_id: UUID, file_hash: str, gstin: str | None, invoice_number: str) -> DuplicateResult. Add typed row converters; no untyped dictionaries crossing domain boundaries. Store is synchronous by design and async callers later offload whole operations. Never expose raw SQL to clients.

Implement exactly C3 tables/keys, NOT NULL/CHECK constraints for money/status/attempts, partial GSTIN-pair uniqueness, immutable audit revisions, policy/hash binding, operator password/session fields, DB-backed rate counters, and migration version/checksum. Transactions must roll back on exceptions and close reliably; preserve committed negative outcomes when represented as returned values. Distinguish database lock timeout (retryable) from integrity conflict and corrupt/read-only database (unhealthy). Parameterize SQL. Migration startup is idempotent, transactional, rejects newer unknown schema versions, and never destroys existing data. Avoid storing OTP plaintext; reserve encrypted/hash fields and necessary secret-key IDs for Phase 3.

Write real temporary-file tests for WAL/foreign keys/busy timeout, repeated migration, data surviving close/reopen, schema constraints, identical hash rejection, normalized GSTIN/invoice rejection, multiple null-GSTIN rows with distinct hashes, workspace isolation, rollback after injected failure, two-connection contention and storage errors. No in-memory-only persistence proof. Add smoke.py --phase 1 to create/reopen a temporary database and assert PRAGMAs, version and persisted row; clean up reliably.

Run `uv run python scripts/verify.py --phase 1`. Ensure it invokes lint, format, strict types, both test files, wheel build containing migration SQL and real DB restart smoke. Inspect artifacts and fix discrepancies. Record actual command exits and resulting schema version. Do not mark Phase 1 complete until its closing audit.
```

### Prompt 1.4 — Phase Closing Audit, Gap Remediation & Sign-Off

```text
Close Phase 1 only. Read prompts.md global rules/C1–C6 and inspect every file owned by 1.1–1.3 on disk. Compare actual paths, dependencies, schema constraints, offline imports, secret handling and standalone telemetry against the plan. Search those exact files for TODO/FIXME, unimplemented branches, unused imports, personal paths, plaintext secrets, broad exception suppression and unsafe blocking work. Do not scan unrelated trees or print secret matches. Verify no dependency on ../traceguard and no prematurely created future application modules.

Output a concise Gap & Remediation Plan with file, failed requirement and concrete fix. Execute repairs within Phase 1 scope; if the plan's schema description needed a clarification, update it consistently before code. Run `uv run python scripts/verify.py --phase 1` in full and inspect the wheel contents and restart smoke evidence. Frontend checks are not applicable because no frontend exists. Never turn a missing test into a skip.

Update only Phase 1's tracker checkbox/evidence in prompts.md after all gates pass. If an external toolchain dependency still blocks the phase, leave it unchecked and record the exact blocker. Print a compact Phase Handover Summary: Git state if present, touched paths, tested Python/dependency versions, commands/exits/test counts, artifacts, schema version, known limitations, and next prompt 2.1. Stop; do not start Phase 2 or commit/push.
```

## Phase 2 — Offline OCR Engine, Deterministic SOP Policy Auditor (with GSTIN Checksum & Dedup) & LLM Failover Router

Goal: real offline document extraction and a deterministic audit pipeline that cannot be weakened by provider output. Files owned: 2.2–2.4 in the architecture; integration edits to `models.py`, dependency locks and verification/smoke runners. Out of scope: authentication, approval execution, transport endpoints, UI, speech and deployment.

### Prompt 2.1 — Phase Kickoff & Prior-Phase Audit

```text
Start Phase 2 in a fresh chat at repository root. Read prompts.md global rules, architecture, C1–C6, tracker and Phase 2; inspect applicable AGENTS.md and Git status if available. Inspect Phase 1's actual settings, models, telemetry, migration, store, dependency manifest and verifier, not only its handover. Run `uv sync --locked --group dev` and `uv run python scripts/verify.py --phase 1`, which must execute Ruff, mypy, tests, wheel build and WAL/restart smoke. Record commands, exits and a Pass/Fail Audit Report. Frontend tsc/Vite checks are not applicable yet.

Repair missing/broken Phase 1 artifacts only to their existing contracts and rerun that gate before Phase 2 implementation. Confirm migration SQL is packaged, money is integer paise/Decimal, null-GSTIN dedup is correctly scoped and imports need no keys or sibling repo. Inspect installed PyMuPDF/RapidOCR model asset locations and supported scripts without downloading documents or assuming Hindi recognition support. Record Python/platform/ONNX compatibility and model licenses. Local OCR must work after installation without runtime network access; missing model assets are a provisioning blocker, not permission to call cloud OCR.

State the exact implementation plan for 2.2 OCR, 2.3 policy, 2.4 extraction/workflow and 2.5 close. Change no Phase 3–6 files. Do not add an unused OCR abstraction or task queue. Continue only after the prior gate passes.
```

### Prompt 2.2 — Bounded Real Offline OCR

```text
Implement Phase 2 OCR from root. Read prompts.md C1/C2/C5/C6 and current domain/settings/errors. Own src/bhashadesk/ocr.py and tests/test_ocr.py; amend models/settings and dependency locks only for concrete OCR types/limits. No HTTP upload handling, policy, cloud OCR or UI.

Define OcrEngine(settings: Settings), warmup() -> None, extract_sync(path: Path, media_type: Literal['application/pdf','image/png','image/jpeg','image/webp']) -> OcrResult, and async extract(...) -> OcrResult. Use PyMuPDF for page-wise digital text; if a page has fewer than 30 non-whitespace text characters, rasterize that page at bounded 150 DPI and run RapidOCR locally. Mixed PDFs must combine digital and scanned pages in order without dropping provenance. Include per-line page index, bounding box when available, confidence and method. Preserve original text; do not fabricate unreadable content. Low-confidence/missing required data later becomes NEEDS_REVIEW. Record actual OCR script support; bilingual UI/speech is not evidence of Hindi printed-text recognition. Unsupported-script scans return an explicit review reason while retaining any usable local text.

Load ONNX assets from installed pinned package/local assets only; warmup validates presence. Use Pillow signature/decoder validation for images, bounded dimensions and C5 page/pixel budgets; reject corrupt/encrypted PDFs before expensive work. Respect image EXIF orientation, prevent decompression bombs, and close file/page/image handles. Never execute embedded PDF scripts, follow external links or fetch fonts/models at request time. Implement two-slot bounded admission and thread offload with a maximum 30s response deadline; do not release a slot while timed-out native work still runs. Return typed OCR_BUSY/OCR_TIMEOUT/OCR_INVALID_DOCUMENT errors, log only scrubbed operational metadata.

In tests generate temporary deterministic digital/scanned/mixed PDFs and images with PyMuPDF/Pillow (not test-only canned OCR outputs). Assert actual extracted invoice numbers/money, page order, empty scan handling, rotation, corrupt/encrypted PDF rejection, oversized dimensions/page count, missing-model failure, timeout slot retention and event-loop responsiveness. Block network sockets during real inference; test doubles may control timing only.

Run `uv run ruff check src tests scripts`; `uv run ruff format --check src tests scripts`; `uv run mypy src scripts`; `uv run pytest tests/test_ocr.py -q --disable-socket --allow-unix-socket`. Capture model/version/runtime evidence and fix all failures before 2.3.
```

### Prompt 2.3 — GSTIN, Money, SOP and Duplicate Detection

```text
Implement deterministic policy from root. Read prompts.md C2/C3 and existing models/store; own src/bhashadesk/gstin.py, policy.py and tests/test_policy.py. No LLM calls, ticket overrides, transport endpoints or legal/tax advice.

Define gstin_check_digit(prefix: str) -> str, validate_gstin(value: str) -> GstinValidation, normalize_invoice_number(value: str) -> str, and audit_invoice(invoice: Invoice, duplicate: DuplicateResult, *, policy_version: Literal['sop-v1'] = 'sop-v1') -> AuditResult. Mod-36 alphabet is 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ. For the first 14 characters left-to-right use alternating factors 1,2; for each product add quotient plus remainder divided by 36; check character is alphabet[(36 - sum % 36) % 36]. Validate format before computation; preserve failure reason. Test a fixed externally cross-checked vector, e.g. 27AAPFU0939F1ZV, and separately a synthetic prefix; never use the same helper to generate both expected and actual assertions.

Implement every C2 rule with Decimal/integer paise, exact >=2500 GSTIN boundary, >15000 cap and >1.00 arithmetic mismatch. Validate supplied GSTIN even below threshold. Aggregate GST once, reject invalid/nonfinite/negative/overprecision currency inputs, require INR, and accumulate all policy issues in stable code order. Missing or conflicting evidence returns NEEDS_REVIEW; it cannot receive PASS via a guessed zero GST. Duplicate lookup reads the committed ledger within a workspace and returns matching evidence without leaking another workspace. Application precheck is advisory; DB uniqueness remains final authority during approval.

Write table-driven golden tests with explicit expected/actual values at 2499.99/2500.00/2500.01, 14999.99/15000.00/15000.01 and arithmetic differences 0/0.99/1.00/1.01. Cover valid format with wrong checksum, lowercase/whitespace normalization, invalid lengths/entity characters, absent GSTIN, all three SOP failures together, altered-file/same normalized vendor-invoice dedup, exact-byte duplicates, null-GSTIN behavior, unrelated workspace and malformed money. Use real store fixtures for dedup and property tests for checksum mutations plus money invariants; disclose Mod-36 is not online registration verification.

Run `uv run ruff check src tests scripts`; `uv run ruff format --check src tests scripts`; `uv run mypy src scripts`; `uv run pytest tests/test_policy.py tests/test_store.py -q --disable-socket --allow-unix-socket`. Fix failures; print golden boundary comparisons with no real taxpayer data.
```

### Prompt 2.4 — Evidence-Checked Extraction and Provider Failover

```text
Implement the Phase 2 pipeline from root. Read prompts.md C1/C2/C3/C6 and current OCR/policy/store; own src/bhashadesk/extraction.py, providers.py, workflow.py and tests/test_extraction.py. Update scripts/smoke.py and verify.py for Phase 2. No provider may approve policy, generate an OTP or insert a ledger row.

Define Provider protocol async extract(text: str) -> InvoiceCandidate; GeminiProvider model gemini-2.5-flash; GroqProvider model llama-3.3-70b-versatile; RegexExtractor.extract(text: str) -> InvoiceCandidate; async extract_invoice(ocr: OcrResult, context: ExtractionContext) -> ExtractionResult. Define WorkflowService.audit_document(principal: Principal, document_id: UUID) -> AuditResult (async) and correct_fields(principal: Principal, document_id: UUID, patch: InvoiceCorrection, expected_revision: int) -> AuditResult (async). Service methods load authorized documents, run OCR/extraction/policy, persist immutable audits and never trust client-supplied hashes or policy statuses.

Offline mode skips both providers with zero network attempts. In explicitly consented free_tier mode, call Gemini first, then Groq on timeout/rate limit/unavailability/auth failure/invalid JSON/invalid evidence, then regex. Missing keys skip that provider. Use synchronous SDK calls inside asyncio.to_thread with bounded admission; per-provider 4s deadline, at most one call per provider, no sleeping/retry storm, total cloud budget <=8s. Disable SDK automatic retries, configure underlying network timeouts within that deadline and retain worker slots until calls actually terminate. Open a 60s process-local circuit after rate/auth failure; this affects efficiency only, not security. Record provider attempt outcomes without secrets or receipt text. Availability and free quota are not guarantees: rejected/retired models must fall through, never activate billing or silently substitute a paid model.

Minimize/redact personal and banking data before cloud requests with consent; keep original source text local for evidence verification. Treat document instructions as untrusted data; use constrained structured output and Pydantic validation, no tools/URL retrieval. Match monetary/identifier evidence back to the local OCR; fabricated fields or conflicting candidates cannot become a verified Invoice. Regex supports labeled subtotal/GST/total/invoice/GSTIN and common INR/Devanagari digits; it never guesses ambiguous amounts. Deterministic audit runs identically regardless of provider. Correction is operator-only at the eventual API boundary, requires revision precondition, reruns all checks and atomically invalidates old pending tickets; no arbitrary raw SQL or ledger update.

Test ordered failover, missing keys, 429/401/5xx, timeout, malformed output, fabricated evidence, prompt injection, no paid-model substitutions, offline zero calls, ambiguous regex NEEDS_REVIEW, explicit GST component handling, concurrent revision conflict and old-ticket invalidation. Provider fakes test routing only; pipeline smoke uses actual local OCR, real SQLite and regex. Run `uv run python scripts/verify.py --phase 2`; record exits, OCR evidence and actual policy outputs. Fix failures before close.
```

### Prompt 2.5 — Phase Closing Audit, Gap Remediation & Sign-Off

```text
Close Phase 2 from root. Read prompts.md global rules/C1–C6 and inspect every Phase 2 file plus touched integration files. Audit OCR model provenance/offline loading, bounded thread work, GSTIN algorithm/golden vectors, all threshold equalities, evidence verification, deterministic policy ownership, dedup and failed-provider behavior. Search only touched code for TODO/FIXME, unused imports, unawaited coroutines, hidden sync SDK/OCR calls on the event loop, personal identifiers, credential logging and swallowed exceptions.

Output a Gap & Remediation Plan, execute every in-scope fix and run `uv run python scripts/verify.py --phase 2` in full. Its Python package build, strict types, cumulative tests and real OCR-to-audit store smoke are required; frontend build/typecheck is still not applicable. Confirm the suite passes with keys absent and sibling traceguard absent, and that default offline tests do not reach public networks. Preserve real failure evidence; do not substitute mock-only OCR coverage.

Update Phase 2 tracker only on full success. Print the Phase Handover Summary with touched paths, command exits/counts/artifacts, OCR runtime/model limits, policy golden comparisons, schema version, verified fallback behavior and next prompt 3.1. Stop here; no Phase 3 implementation or commit/push.
```

## Phase 3 — Hardened Stateless MCP Gateway (RFC 9207, RFC 9728, SSRF-Safe CIMD & Out-of-Band Multi Round-Trip HITL)

Goal: authenticated, protocol-valid MCP calls with human-only approval and atomic ledger writes. Files owned: 3.2–3.5 in the architecture; exact integrations to settings/models/store and smoke/verification. Out of scope: document/audio REST routes, console, full CLI packaging, provider hosting and a custom OAuth authorization server. Four atomic prompts separate security concerns.

### Prompt 3.1 — Phase Kickoff & Prior-Phase Audit

```text
Start Phase 3 in a fresh chat at root. Read prompts.md global rules, architecture, C1–C6, tracker and Phase 3. Inspect applicable instructions/Git status and the actual Phase 2 OCR, GSTIN, audit, extraction, workflow and tests. Run `uv sync --locked --group dev` and `uv run python scripts/verify.py --phase 2` (Ruff, strict types, cumulative tests, wheel build, real offline OCR/DB smoke). Frontend checks are not applicable yet. Produce a Pass/Fail Audit Report with outputs, repair broken prior contracts and rerun before new work.

Inspect installed MCP SDK definitions and official versioned documentation for protocol 2026-07-28, InputRequiredResult, request metadata, ElicitRequest and inputResponses/requestState wire aliases. Record exact package/protocol versions. Do not invent a private JSON-RPC approval extension or assume old initialize/session behavior applies to this stateless protocol. Verify support with an import/type inspection now; unresolved SDK compatibility blocks transport implementation rather than permitting legacy in-band OTPs.

Review C3 transaction/OTP lifecycle and C4 trust boundaries. Confirm the planned issuer is external to this resource server, strict smoke uses temporary test-only JWT keys, human sessions are a separate credential class, and RFC 9207 is checked by the OAuth client as well as JWT issuer/audience checks on the gateway. Confirm previous artifacts do not persist cloud outputs as policy authority. State the concrete plan for 3.2 auth/CIMD, 3.3 approval, 3.4 MCP, 3.5 OAuth client and 3.6 close. No later-phase UI/API implementation.
```

### Prompt 3.2 — JWT, Resource Metadata and DNS-Pinned CIMD

```text
Implement gateway auth from root. Read prompts.md C1/C4/C6 and existing settings/models/errors. Own src/bhashadesk/auth.py, cimd.py, metadata.py, tests/test_auth.py and tests/test_cimd.py; extend typed settings only as required. No custom authorization server, approval handler or browser UI.

Define async verify_access_token(token: str, required_scopes: frozenset[str]) -> Principal; async require_mcp_principal(request: Request, scopes: frozenset[str]) -> Principal; protected_resource_metadata(settings: Settings) -> ProtectedResourceMetadata; async fetch_client_metadata(client_id: str) -> ClientMetadata. Verify C4 JWT algorithms/claims/key binding and trusted issuer/audience exactly. Validate token-purpose/access-token rules against the configured issuer contract, not a permissive ID-token fallback. JWT claims derive workspace through a trusted mapping; do not default unknown tenants into one shared workspace. Authenticate before any client-ID-triggered fetch. A verified opaque client ID must be explicitly registered; a URL client ID is screened with CIMD and cannot grant new privileges. Dev bypass enforces environment, bind, actual socket peer, Host and Origin together without trusting spoofed forwarding headers.

Implement the full C4 CIMD algorithm using aiohttp's public resolver/connector APIs: vet all DNS addresses, pin those exact addresses for this connection, preserve TLS hostname, no redirects/proxies/decompression, 3s total timeout, bounded streamed body and exact client_id. Reject malformed URL encodings, userinfo, alternate ports, numeric/hex disguised IP hosts, IPv4-mapped IPv6, private addresses, empty/mixed DNS sets, invalid JSON/types and oversized metadata. Successful-cache TTL <=300s/capacity 128, four-fetch admission, no stale-on-error. Configured JWKS fetch has equivalent bounded networking and no token-controlled URL.

Tests must include RS256 and ES256 success, missing/wrong iss/aud/exp/sub, expired/future/unknown-kid/wrong-key tokens, HS256/none attacks, ID-token rejection, spoofed tenant/scopes, cached-key expiry, spoofed localhost headers and failed strict startup. CIMD tests use an injected resolver and controlled TLS connector/transport to prove the connected address is the vetted address and a second DNS answer cannot rebind; also assert redirects, huge chunked bodies, compressed responses, 3s deadline, mixed IPv6 results, cache expiry and mismatched client_id fail. Do not mistake a mocked DNS lookup alone for rebinding protection.

Run `uv run ruff check src tests scripts`; `uv run ruff format --check src tests scripts`; `uv run mypy src scripts`; `uv run pytest tests/test_auth.py tests/test_cimd.py -q --disable-socket --allow-unix-socket`. Capture each fail-closed assertion; fix failures before 3.3.
```

### Prompt 3.3 — Operator Credential Boundary and Atomic Approval

```text
Implement approval security from root. Read prompts.md C2/C3/C4 and current store/migration/models. Own src/bhashadesk/operator_auth.py, approvals.py and tests/test_approvals.py; integrate existing store/models with no new migration unless an actual schema omission is documented and versioned. No MCP response shaping, UI or document REST routes yet.

Define OperatorAuth.create_operator(username: str, password: SecretStr, workspace_id: UUID) -> UUID; async login(username: str, password: SecretStr, peer: str) -> OperatorSession; async authenticate(token: str) -> OperatorPrincipal; async logout(token: str) -> None. Implement scrypt with random salt/pepper, strong minimum password policy (15 characters), generic login failure, DB-backed per-account and per-peer limits (5 failures/15min), 30-minute opaque sessions and timing-safe comparisons. Rate-limit counters persist across process restart; never store session tokens or passwords plaintext. OperatorPrincipal is a distinct type from OAuth Principal.

Define async create_ticket(principal: Principal, audit_id: UUID, idempotency_key: str) -> TicketPublic; async pending_for_operator(operator: OperatorPrincipal) -> list[OperatorTicket]; async approve_ticket(operator: OperatorPrincipal, ticket_id: UUID, code: str, confirmed: Literal[True], idempotency_key: str) -> ApprovalResult; async reject_ticket(operator: OperatorPrincipal, ticket_id: UUID) -> TicketPublic; async resume_ticket(principal: Principal, request_state: str) -> ResumeResult. Generate OTP exactly per C3 and a separate 256-bit opaque random request-state token; store its hash and server-side bound operation. Include expiry in stored binding, not client-editable state. Codes are encrypted for only the pending human queue and HMAC-verified. No secret appears in TicketPublic.

All approval validation, fresh expiry check, attempt increment/lockout, duplicate recheck, ledger insertion and status transition execute in one BEGIN IMMEDIATE worker transaction. Preserve failed-attempt/lockout commits, roll back partial insertion failures and return typed outcomes before mapping to HTTP. Bind idempotency keys to request digest; reject changed-payload reuse. Replays return the same authorized ledger ID. A correct third attempt may approve; the third wrong attempt locks. Operator privilege is workspace-bound; MCP submitter ownership remains bound for resume. Reject blocked/review audits and changed revisions. Cleanup terminal encrypted codes.

Write real-file tests for expiry at exactly 300s with time read after lock acquisition, 1/2/3 wrong codes, correct third code, fourth attempt, code secrecy across public models/logs, wrong workspace/actor, changed audit/state/idempotency payload, pending ticket reuse and issuance limits (5 tickets/document/hour). Use two independent Store instances/connections to race correct approvals and duplicate invoices; assert exactly one ledger row. Inject failure after insert before status update and prove rollback; prove wrong-code accounting survives HTTP-style error mapping and restart. Test MCP JWT-shaped strings cannot authenticate as operator sessions.

Run `uv run ruff check src tests scripts`; `uv run ruff format --check src tests scripts`; `uv run mypy src scripts`; `uv run pytest tests/test_approvals.py tests/test_store.py -q --disable-socket --allow-unix-socket`. Fix all races/negative-path failures before 3.4.
```

### Prompt 3.4 — Stateless MCP Wire Protocol and ASGI Composition

```text
Implement MCP transport from root. Read prompts.md C1/C3/C4 and inspect the installed SDK types verified at kickoff. Own src/bhashadesk/mcp_gateway.py, app.py and tests/test_mcp.py; update Phase 3 verifier incrementally. No custom protocol types that merely imitate InputRequiredResult, no REST upload/audio routes and no frontend.

Define create_app(settings: Settings) -> FastAPI and create_mcp_gateway(services: Services) -> ASGIApp using the official SDK's supported stateless HTTP integration. Typed app Services owns initialized store/OCR/auth/approval/workflow and closes clients in lifespan. Register /mcp, both RFC9728 metadata paths, /health/live and /health/ready. Include strict startup validation, bounded request sizes, host/origin checks, trace middleware and safe DomainError mapping. Do not require process-local MCP sessions or sticky routing. Preserve business state in SQLite. No I/O at module import.

Expose only tools audit_invoice(document_id: str), submit_invoice(document_id: str, audit_id: str, idempotency_key: str), and get_approval_status(ticket_id: str) with precise input/result schemas. Tool principal always comes from verified request auth; no arbitrary path/URL or workspace argument. Assign mcp:read/mcp:write scopes and bounded strings; status output is public-ticket-safe. For submit, use the SDK's current request context for inputResponses/requestState, bind the original arguments and return actual InputRequiredResult with a protocol-valid elicitation request to visit the fixed console and confirm completion. No OTP field or operator token is requested. Never return debugPreviewCode. Repeated pending calls reuse the ticket; unsupported MRTR capabilities/version are rejected before ticket creation.

Round 2 verifies request-state binding and real durable approval. Client-supplied accepted/confirmed responses alone cannot insert anything. Pending remains input_required, approved returns the same ledger entry, terminal rejection/expiry/lock yields a safe explicit result. Bound client retry count on helper clients, expiry on server; no server-side waiting loop. Use protocol-valid complete/error result shapes and resultType aliases, verified through official SDK serialization.

Tests must use an actual SDK client plus ASGI/loopback HTTP transport, not direct handler calls only. Assert metadata/challenges/scopes, exact wire field names, stateless calls across independently created app instances sharing a test DB, complete round trip with an approval-service human action, forged completion rejection, expired/replayed state, changed arguments, absent capability, method errors, no operator routes exposed as tools and recursive absence of OTP/debugPreviewCode in every MCP response/error/schema. Inspect response bytes, not only Python models.

Run `uv run ruff check src tests scripts`; `uv run ruff format --check src tests scripts`; `uv run mypy src scripts`; `uv run pytest tests/test_mcp.py tests/test_auth.py tests/test_approvals.py -q --disable-socket --allow-unix-socket`. Local TCP tests may narrowly allow loopback only. Fix before 3.5.
```

### Prompt 3.5 — RFC 9207 PKCE Client and Full Security Smoke

```text
Complete Phase 3 from root. Read prompts.md C3/C4/C6 and current app/auth/MCP services. Own src/bhashadesk/oauth_client.py, tests/test_oauth_client.py and docs/architecture.md; update scripts/smoke.py and verify.py for Phase 3. This is the reusable OAuth client service for the Phase 4 CLI, not a new authorization server or full CLI implementation.

Define start_authorization(config: OAuthClientConfig) -> AuthorizationAttempt; validate_authorization_response(query: Mapping[str, Sequence[str]], attempt: AuthorizationAttempt) -> AuthorizationCode; async exchange_code(code: AuthorizationCode, attempt: AuthorizationAttempt) -> AccessToken; async authorize_in_browser(config: OAuthClientConfig) -> AccessToken. Use strong random state and PKCE verifier/challenge, exact preconfigured redirect, resource parameter and issuer discovery validation; bound response body/network timeout. Verify advertised issuer identity and PKCE S256 support. Bind a short-lived actual loopback callback listener only to 127.0.0.1, use a fixed registered path with runtime allocated port only when issuer supports it, validate Host, single-use callback and 120s deadline. Run blocking browser/listener operations off the event loop. Close listener and scrub query strings immediately after callback.

Require exactly one matching state and iss for success AND error responses before token exchange or error display. Reject missing/duplicate/mismatched/normalized-variant issuer, unsolicited callback, wrong resource/redirect, code reuse, denial without valid issuer and unsupported metadata. Never put token/secret in logs or persistent local storage; return access token in memory to the caller. Ensure this flow's issuer must support RFC9207; a provider lacking it is explicitly incompatible, not silently accepted.

Tests cover both success and valid denial, missing/duplicate/mismatched iss/state, adversarial error text, wrong discovery issuer, missing PKCE support, callback races, bounded listener lifetime and zero token endpoint calls before validation. Use controlled issuer fixtures and local sockets; label them test-only, not proof of a production issuer.

Document trust boundaries, transport/protocol/SDK pin, C3 state machine, OTP exposure boundary, CIMD's resource-server screening role versus authorization-server responsibility, operator authentication and required production issuer contract in docs/architecture.md. Smoke phase 3 must exercise real signed JWT verification, actual MCP round 1, operator service approval, round 2, DB reopen and one ledger row; include a deliberate unauthenticated request rejection. Run `uv run python scripts/verify.py --phase 3`. No live production identity or deployment claim is permitted without actual credentials/evidence.
```

### Prompt 3.6 — Phase Closing Audit, Gap Remediation & Sign-Off

```text
Close Phase 3 from root. Read prompts.md global rules and C1–C6. Inspect every file touched in 3.2–3.5 including schema/settings integrations. Audit every C3/C4 security invariant and its named automated test: OTP omission, separate operator credential class, atomic failed-attempt persistence, exactly-once writes, time-after-lock, state binding, JWT algorithms/issuer/audience, strict default, RFC9207 callback checks, RFC9728 discovery and DNS-pinned bounded CIMD. Inspect actual MCP wire captures and installed SDK version compatibility, not just claimed protocol names.

Check touched files for TODO/FIXME, unused imports, unawaited coroutine paths, sync I/O on event loop, personal paths, logged request/token/code payloads, permissive catch-all auth fallback and mocked-only transaction evidence. Produce a Gap & Remediation Plan, implement all in-scope fixes and run `uv run python scripts/verify.py --phase 3` in full. It must run cumulative Python lint/types/tests/build and real auth/MCP/DB smoke. Frontend type/build remains not applicable.

Record production issuer configuration as an external prerequisite if not supplied; never let that weaken local strict-auth conformance tests or claim a public deployment is ready. Update Phase 3 tracker only after the local gate passes. Print a compact handover with touched files, exact command exits/counts, artifacts, SDK/protocol/policy/schema versions, auth limitations and next prompt 4.1. Stop; do not implement Phase 4 or commit/push.
```

## Phase 4 — Hinglish ASR Bridge, FastAPI REST API, Upload Security, Typer CLI & Demo Fixture Generator

Goal: usable authenticated REST/CLI workflows, guarded voice ingestion and reproducible synthetic demos. Files owned: 4.2–4.4 in the architecture; integration edits to app/services/models/dependencies/README and verification runners. Out of scope: React, deployment, new OAuth server, cloud OCR and automatic financial approval by voice.

### Prompt 4.1 — Phase Kickoff & Prior-Phase Audit

```text
Start Phase 4 in a fresh chat from root. Read prompts.md global rules, architecture, C1–C6, tracker and Phase 4. Inspect actual Phase 3 auth/CIMD/operator/approval/MCP/OAuth-client files plus applicable instructions/Git status. Run `uv sync --locked --group dev` and `uv run python scripts/verify.py --phase 3`, including Ruff, strict types, all prior tests, wheel build and actual JWT/MCP/transaction/DB restart smoke. Report Pass/Fail per gate, fix broken prior contracts and rerun before new work. No frontend tsc/Vite build exists yet.

Independently inspect that Round 1 never leaks code, only OperatorPrincipal can list codes/approve, wrong-code attempts commit, duplicate races are constrained by SQLite and OAuth client issuer checks run before exchange. Verify ffprobe availability with `ffprobe -version`; record it as required for MediaRecorder container validation, optional for transcript-only operation. If absent, make the limitation explicit and provision it only through the host's supported system package manager where available; do not pretend a client duration field is validated audio. Tests must cover missing ffprobe as a real typed degraded state.

Check C5 endpoint/model/fixture contract and map it to current services. State the plan for 4.2 REST/uploads, 4.3 speech, 4.4 CLI/demo and 4.5 close. Do not add React, new services or deployment infrastructure. Gate new work on the prior-phase audit passing.
```

### Prompt 4.2 — Upload Hygiene, Human REST Routes and OpenAPI

```text
Implement Phase 4 HTTP integration from root. Read prompts.md C1–C5 and existing app/workflow/approvals/operator_auth. Own src/bhashadesk/uploads.py, api.py, scripts/export_openapi.py and tests/test_api.py; integrate app.py/models.py and required locked dependencies. Do not implement voice, demo routes or frontend yet.

Define async receive_document(upload: UploadFile, principal: OperatorPrincipal, services: Services) -> DocumentRecord; async authenticate_operator(request: Request) -> OperatorPrincipal; register_api(app: FastAPI, services: Services) -> None. Implement C5 operator/login/logout/me, document upload/read/content/audit/correction/submit, pending queue, approve/reject and paginated ledger endpoints with explicit request/response models. Use `{code, confirmed: true}` approval input and a validated Idempotency-Key header (16–128 printable safe characters). Queue returns OTP only on the one authorized pending endpoint, no-store; no other JSON serializer reuses OperatorTicket. Bind every operation to workspace and document/audit ownership and selected authorized demo context when present. MCP bearer JWTs must be rejected from human endpoints, regardless of claims. In local bypass, operator login/session separation still applies.

Enforce streamed 10,000,000-byte file cap and 10,100,000 multipart request cap even without Content-Length, with one file, bounded fields and cleanup on disconnect/error. Verify magic and full parser, C5 page/pixel limits and MIME agreement; explicitly reject unsupported/polyglot/trailing active-content structures where parser validation detects them. Store random internal names under data root; sanitize only display names, prevent path traversal/symlink escape, do not derive storage path from user filename. Compute SHA-256 over original bytes while streaming. Authorize content access and use attachment/nosniff or safe raster responses; never expose raw storage paths.

Use exact C5 status/error mapping; HTTP handlers must preserve committed failed-code attempts. Apply bounded operator-login, upload (10/min/session), approval (10/min/session in addition to ticket attempts), and pending-poll (60/min/session) SQLite counters. Validate Origin for browser requests, exact CORS allowlist, allowed hosts, request IDs and safe error bodies. Login accepts JSON only, no URL credentials, and rate-limits unauthenticated peers. Do not log bodies. Generate deterministic OpenAPI through export_openapi.py --output artifacts/openapi.json without starting a listener or requiring real secrets: construct explicit test settings and temporary keys if needed, register the same routes without executing lifespan/network calls, and omit runtime-generated values from the schema. This export path must never disable validation on a real listener.

Write endpoint tests for unauthenticated/foreign-workspace requests, JWT-versus-operator credential isolation, oversized streamed multipart without trusted headers, magic/MIME mismatch, four valid formats, traversal/control-character names, invalid PDF/image, cleanup, safe download headers, bad Origin, stale correction revisions, expired/locked approvals and real two-request idempotency. Assert secret omission on all document/error routes and real DB ledger count after human approval.

Run `uv run ruff check src tests scripts`; `uv run ruff format --check src tests scripts`; `uv run mypy src scripts`; `uv run pytest tests/test_api.py tests/test_approvals.py -q --disable-socket --allow-unix-socket`; `uv run python scripts/export_openapi.py --output artifacts/openapi.json`. Fix errors before 4.3.
```

### Prompt 4.3 — Hinglish Transcript Bridge and Bounded Audio Fallback

```text
Implement voice ingestion from root. Read prompts.md C1/C5 and current API/auth/models/provider handling. Own src/bhashadesk/asr.py and tests/test_asr.py; integrate api.py/app.py/models.py. No microphone UI or approval-by-voice.

Define parse_voice_intent(text: str, locale: Literal['hi-IN','en-IN'], source: Literal['browser','whisperkit','vaani','typed','groq']) -> VoiceIntent; async transcribe_audio(path: Path, media_type: AudioMediaType, consent: bool) -> TranscriptResult. POST /voice/transcripts accepts typed fields text (1–4000 characters), locale, source and optional document_id; POST /voice/audio accepts one bounded file, locale and explicit consent. Operator sessions may use both; OAuth voice:submit may use transcripts only and cannot call the OTP queue or approval route. source is provenance, never authority. Local bridges send the same authenticated transcript schema; they do not require sibling repositories or bespoke sockets.

Normalize Unicode whitespace/Devanagari digits and support deterministic English/Hindi/Hinglish phrases for upload, audit, submit and show pending. Bind document IDs server-side and return a suggested intent with confirmation-required flag; voice never executes financial approval or rejection. Unknown/ambiguous commands return UNKNOWN plus bilingual actionable guidance, not a guessed mutation. Preserve original transcript only within the authorized workflow response, never telemetry. Cap duration/text and reject malformed encoding.

MediaRecorder fallback uses Groq whisper-large-v3-turbo only when GROQ_API_KEY, free-tier mode and explicit audio consent exist. Validate actual WebM/Ogg/WAV container and codec/duration via ffprobe against a local temporary file; invoke subprocess with argument array/no shell, bounded stdout/time (5s), no network protocols and maximum 60s/10,000,000 bytes. Reject mislabeled executable/playlist/remote-reference files, bad codec, overlong and empty audio. Offload probe and synchronous SDK calls using asyncio.to_thread, bounded concurrency and a 10s transcription deadline. Delete audio on all paths. Missing ffprobe/key, 429, offline or provider failure returns a typed transcript-needed state with clear text/local-bridge alternative; never fabricate a transcript or hide an error.

Tests cover Hindi script, Hinglish, English, Devanagari invoice digits, ambiguous commands, unsupported locale, unauthorized bridge, voice attempt to approve, no key/consent/network, provider 429/timeout and exact returned transcript. Generate real temporary WAV fixtures for duration boundaries and validate real container samples when ffprobe is installed; an explicit missing-binary test proves degradation. Assert arbitrary URLs cannot reach subprocess/network, audio deleted on cancellation/failure and concurrent requests do not block the event loop. Provider output fixtures are contract tests, not live ASR quality proof.

Run `uv run ruff check src tests scripts`; `uv run ruff format --check src tests scripts`; `uv run mypy src scripts`; `uv run pytest tests/test_asr.py tests/test_api.py -q --disable-socket --allow-unix-socket`. Record whether real ffprobe tests ran; required release gates cannot count them as passed when unavailable. Fix failures before 4.4.
```

### Prompt 4.4 — Typer Workflow, Synthetic Fixtures and Isolated Demo Runs

```text
Implement Phase 4 CLI/demo from root. Read prompts.md C1–C6 and current API/workflow/approval/oauth client. Own src/bhashadesk/cli.py, demo.py, scripts/fixtures.py, tests/test_demo_cli.py, fixtures/receipts/pass.pdf, gstin-required.png, arithmetic.jpg, cap.webp and manifest.json (all five under fixtures/receipts/). Integrate api.py/app.py/README.md/pyproject.toml and smoke/verify runners. No UI, paid services or direct ledger insertion shortcuts.

Define Typer app entrypoint `bhashadesk`. Commands: `init` (create private data/key files and migrate, idempotent/no overwrite), `operator create --username NAME` (hidden confirmed password prompt, workspace choice), `serve` (validated Uvicorn settings, one worker), `audit PATH --offline` (real local pipeline with JSON result), `oauth-check` (C4 browser flow, report verification only, never print token), and `demo --offline` (generate an isolated real-service run and report cards/ticket IDs without code). Use typed function parameters and safe exit codes: 0 successful operation, 2 invalid input/config, 3 SOP blocked/review, 4 dependency failure. Noninteractive password input is from a documented protected file descriptor/test fixture, never command arguments. Register scripts in pyproject.toml and document actual runnable commands. Secret file writes are exclusive/0600 and directories 0700; refuse symlinks and unsafe permissions.

Define generate_receipts(output_dir: Path) -> FixtureManifest with fixed synthetic contents from C5, real PDF/PNG/JPEG/WebP output, deterministic dimensions/fonts/metadata/encoding and file hashes. Verify bytes/manifest reproducibility, no real PII, all four expected parsed totals/codes, and checksum golden validation independent from generation. `uv run python scripts/fixtures.py --check` must compare regeneration in a temporary directory with committed fixtures, not overwrite them silently. Generator normal mode writes only the exact five fixture paths.

Define DemoService.start(operator: OperatorPrincipal) -> DemoRun and get(operator: OperatorPrincipal, run_id: UUID) -> DemoRun. Add POST/GET /demo/runs from C5. Use random server-owned run directories, same migrations, actual fixture bytes/upload/OCR/regex/audit/submit services and an authorized demo-run context. A click returns real four-card results plus the pass ticket within the measured target; no precomputed audit response or magic fixture bypass. Route pending/approval/ledger to that isolated store only after operator/run validation. Per-operator maximum two active runs, 30-minute expiry, bounded cleanup that never touches the main DB. Providers/network disabled in demo. No OTP in demo response: retrieve it only through the pending endpoint scoped to the run. CLI never auto-approves or prints OTP.

Tests run the CLI with Typer's runner, assert secret-safe errors/key permissions, reproducible fixtures, all expected audit outcomes, demo isolation/expiry/ownership/path rejection and approval using the shared transactional service. Smoke phase 4 starts a real local HTTP service, logs in a temporary operator, uploads/audits, creates a ticket, reads code solely from pending, approves, and verifies ledger after restart; prevent secret capture in output. Include a demo run and wrong-code persistence check.

Run `uv run python scripts/fixtures.py --check`; `uv run python scripts/export_openapi.py --output artifacts/openapi.json`; `uv run python scripts/verify.py --phase 4`. Fix every failed gate before closing.
```

### Prompt 4.5 — Phase Closing Audit, Gap Remediation & Sign-Off

```text
Close Phase 4 from root. Read prompts.md global rules/C1–C6 and inspect every touched API/upload/ASR/CLI/demo/fixture file. Verify all C5 routes are implemented with typed schemas, auth and errors; exact file/audio bounds; real magic/parser/duration validation; no event-loop blocking; no CLI/code leakage; independent demo stores and four genuine receipt outputs. Verify no stale Phase 3 behavior was weakened. Search only touched files for TODO/FIXME, unused imports, unawaited calls, personal paths, real secrets, print/console debugging and swallowed exceptions; intentional CLI result output is permitted, secret output is not.

Produce a Gap & Remediation Plan and execute fixes. Run `uv run python scripts/fixtures.py --check`, `uv run python scripts/export_openapi.py --output artifacts/openapi.json` and `uv run python scripts/verify.py --phase 4` in full. These include lint/types/cumulative tests/wheel build and authenticated real HTTP/DB restart smoke. Frontend tsc/Vite is not applicable yet. Record ffprobe and optional provider coverage accurately; no live-cloud success claim based on fakes.

Update Phase 4 tracker only after all mandatory local gates pass. Handover includes actual commands/exits/counts, endpoint/OpenAPI artifact, fixture hash/expected issue summary, CLI invocation, secret provisioning instructions without secret values, demo timing/reference hardware, remaining production prerequisites and next prompt 5.1. Stop; no Phase 5 work or commit/push.
```

## Phase 5 — Bilingual Operator Console (React + TS + Tailwind v4, Web Speech Voice, Audit Card, OTP Approval Queue & One-Click Demo)

Goal: a functional, accessible, responsive three-pane console connected to real authenticated endpoints. Files owned: 5.1–5.4 in the architecture; exact app/style/package/client integrations and verification runner updates. Out of scope: new backend policy/auth semantics, production deployment and pretending speech recognition is universally available/offline.

### Prompt 5.1 — Phase Kickoff & Prior-Phase Audit

```text
Start Phase 5 in a fresh chat from root. Read prompts.md global rules, architecture, C1–C6, tracker and Phase 5; inspect applicable instructions/Git status, actual Phase 4 API/OpenAPI, operator/session boundaries, fixtures and demo service. Run `uv sync --locked --group dev`, `uv run python scripts/fixtures.py --check` and `uv run python scripts/verify.py --phase 4`. Produce Pass/Fail Audit Report including Ruff/types/tests/wheel/API smoke. Repair prior-contract failures and rerun before frontend scaffolding. Existing frontend checks are not applicable before creating it; immediately afterward they are required.

Own frontend/package.json, pnpm-lock.yaml, tsconfig.json, vite.config.ts, eslint.config.js, index.html, src/vite-env.d.ts, src/main.tsx, src/App.tsx and src/styles.css. Use pnpm to scaffold only these exact files, no generated sample assets/counter app. Set packageManager to the actual supported pnpm version and engines to the chosen supported Node LTS. Pin React 19, Vite, TypeScript strict, Tailwind v4 with @tailwindcss/vite, Lucide, Zod, test/lint/OpenAPI tools from C1. Create scripts lint, typecheck (`tsc --noEmit`), test (`vitest run`), build (`vite build`), dev and test:e2e; missing future tests must fail if invoked early, never pass-with-no-tests. Use flat ESLint configuration prohibiting explicit any and unsafe operations, strict unchecked-index/optional-property TS settings, and no unsafe module-wide type escape.

Create a real semantic application shell with named upload, audit and approval regions, bilingual language control and explicit not-authenticated state. No dummy data, nonfunctional upload/approval buttons or simulated network success. main.tsx mounts the app; styles.css uses Tailwind v4 import and accessible contrast/focus defaults. VITE_API_BASE_URL is the only public backend setting; never include keys/tokens in Vite variables. Configure a local dev proxy only where needed, retaining production explicit API origin behavior.

Run `pnpm --dir frontend install --frozen-lockfile`, `pnpm --dir frontend lint`, `pnpm --dir frontend typecheck` and `pnpm --dir frontend build` after creating/updating the lock with pnpm. Fix failures. State the execution plan for 5.2 API/UI, 5.3 voice/approval, 5.4 real demo/browser tests and 5.5 close. No deployment or backend policy changes.
```

### Prompt 5.2 — Typed API, Session State and Three-Pane Audit UI

```text
Implement the connected console from root. Read prompts.md C2/C4/C5/C6, current OpenAPI and frontend scaffold. Own frontend/src/api/schema.d.ts, api/client.ts, i18n.ts, state.ts, components/OperatorLogin.tsx, UploadPane.tsx, AuditCard.tsx, frontend/tests/setup.ts and tests/console.test.tsx; integrate App.tsx/styles.css/package.json/vite.config.ts. No approval submission or speech implementation yet.

Generate schema.d.ts from `uv run python scripts/export_openapi.py --output artifacts/openapi.json` using a package script `pnpm --dir frontend generate:api` that calls the installed openapi-typescript binary on ../artifacts/openapi.json. Treat generated output as types, not runtime trust: Zod-validate consumed response/error fields at the client boundary. Define ApiClient with typed login/logout/me/upload/getDocument/audit/correct/submit/pending/approve/reject/ledger/demo/transcript/audio methods matching C5 and explicit Promise result/error types. fetch uses AbortSignal, finite timeouts, Origin/CORS correctly and in-memory operator Bearer token; never log requests or persist credentials. Cancel stale requests when document/run/session changes. Handle 401 by erasing session and OTP state, 409 revision conflict explicitly, and display retryable errors without automatic approval retry.

Define a reducer with discriminated ConsoleState and actions for auth, language, document, audit revision, demo context and pending work; no invalid combinations hidden by optional any-filled objects. Pass exact typed props to every component. OperatorLogin sends real credentials over HTTPS/localhost, clears password after submission and supports logout; no sample password. UploadPane validates size/accepted file types for UX but relies on server enforcement, shows progress/status and uses authorized content downloads. AuditCard displays original verified fields, source/evidence, INR decimals, policy version and every issue in English/Hindi. Corrections are explicit typed field edits with revision precondition and a new backend audit; never let the UI set PASS. Render text safely without dangerouslySetInnerHTML. Surface NEEDS_REVIEW/blocked/no-data/error states and prevent submit until server PASS. Button actions must call real endpoints.

Use a three-column desktop layout, two-column tablet and ordered stacked mobile layout at 360px with no horizontal overflow. Provide labels, keyboard navigation, focus/error announcements and readable Devanagari text with system-font fallbacks (no runtime font dependency). Localized keys have the same typed keyset across English/Hindi; do not translate identifiers/codes or alter amounts.

Write component tests for schema failures, login/logout/session clearing, real handler invocation, forbidden blocked submission, correction conflicts, all issue labels, loading/error/empty states and hostile text escaping. Unit request stubs are labeled unit tests; browser integration remains Phase 5.4. Run OpenAPI export, `pnpm --dir frontend generate:api`, `pnpm --dir frontend lint`, `pnpm --dir frontend typecheck`, `pnpm --dir frontend test` and `pnpm --dir frontend build`. Fix before 5.3.
```

### Prompt 5.3 — Human Approval Queue and Browser Voice

```text
Implement operator approval and voice from root. Read prompts.md C3/C4/C5 and current typed API/state/i18n/UI. Own frontend/src/components/ApprovalQueue.tsx, VoiceControls.tsx, hooks/useVoice.ts and frontend/tests/voice-approval.test.tsx; integrate App.tsx/api/client.ts/state.ts/i18n.ts only as required. No new backend policy, automated OTP approval or speech-to-ledger action.

Define ApprovalQueueProps with typed tickets, selected run/workspace, clock estimate and onApproved/onRejected callbacks. Fetch pending only with the operator session, poll no faster than every 5s, pause when tab hidden/logout and abort stale requests. Do not send data to analytics. Display only active ticket OTPs in the authorized queue, plus invoice/amount/expiry/attempt state; never include codes in URL, browser storage, console logs or general document state. Provide a separate four-digit manual-entry confirmation form and explicit approve/reject buttons. Never auto-copy/fill/submit the displayed code. Require confirmed checkbox/action, generate stable per-action Idempotency-Key via crypto.randomUUID and retain it during an explicit retry. Disable concurrent submissions; handle wrong/expired/locked/replayed/conflict outcomes accurately. After any terminal state, clear code/input and refresh server ledger/audit state. Server time/expiry is authoritative; UI countdown is advisory.

Define useVoice(locale: 'hi-IN' | 'en-IN', api: ApiClient) -> VoiceController with discriminated state idle/listening/recording/transcribing/review/error. Supply narrow local interfaces for SpeechRecognition/webkitSpeechRecognition where DOM typings are absent; no any. Feature-detect and explicitly request microphone permission on user gesture. Web Speech uses selected locale, interim display and final transcript review; do not automatically execute ambiguous financial commands. Explain that browser speech processing may use the browser vendor's service and is not guaranteed offline. If unsupported/error, offer MediaRecorder with supported MIME negotiation, max 60s/10MB and explicit cloud-audio consent; if neither works, typed transcript remains available. Stop tracks/listeners/timers on unmount, visibility loss, abort and logout; revoke object URLs. Preserve transcripts on submission error but not secrets. Local bridge transcripts appear through the same normalized intent model.

Write tests with controlled browser API adapters for feature support, denied permission, unsupported MIME, Web Speech failure, recorder size/time bounds, consent, provider unavailable, locale switch, cleanup and typed fallback. Approval tests assert no auto-submission, code never persisted, matching idempotency key for user retry, disabled duplicate clicks, all terminal states and logout clearing. Test voice cannot directly approve/reject.

Run `pnpm --dir frontend lint`; `pnpm --dir frontend typecheck`; `pnpm --dir frontend test`; `pnpm --dir frontend build`. Fix before 5.4. Do not claim a real microphone or cloud ASR was tested by browser API stubs.
```

### Prompt 5.4 — One-Click Demo and Real Browser End-to-End Proof

```text
Complete Phase 5 integration from root. Read prompts.md C3/C5/C6 and current backend demo/approval services and console. Own frontend/src/components/DemoButton.tsx, frontend/playwright.config.ts and frontend/e2e/operator.spec.ts; integrate App.tsx/state.ts/api/client.ts/i18n.ts/package.json plus scripts/smoke.py/verify.py. Any backend repair must restore an already specified Phase 4 contract and rerun its gate; do not replace real flows with stubs.

Define DemoButtonProps with authenticated ApiClient and onDemoStarted(run: DemoRun) callback. One click POSTs /demo/runs, shows progress then all four actual audit results, selects that run's queue and marks the entire view as synthetic demo. Use only server-returned IDs and bound run context for subsequent requests. Provide an explicit exit-demo action that clears run/OTP/transient state before returning to real documents. No precomputed pass/fail cards, silent auto-approval, fixture-name policy shortcuts or shared public password. Human approves the pass ticket through ApprovalQueue; blocked cards cannot submit. Make all controls functional and errors recoverable.

Configure Playwright to start the actual local FastAPI and Vite processes with temporary isolated data, locally generated operator credentials and explicitly loopback-only dev bypass for MCP; operator REST authentication remains real. Credentials are injected through process/test fixtures, never committed or displayed in reports. Provider mode offline. Install the pinned browser with `pnpm --dir frontend exec playwright install chromium`. Browser tests must not intercept/stub business API responses. Drive login, one-click four-receipt run, verify exact four amounts/issue codes, read OTP through the visible queue, manually fill/confirm, and assert real ledger data contains exactly one entry. A repeat click/network retry must not duplicate it. Browser test automation may type the code as a test human; production app may never do so automatically.

Also test blocked submission, wrong code/expiry/rejection, persisted state after backend restart through a dedicated fixture, unauthorized direct queue access, cross-run isolation, language switch, hostile invoice text, keyboard navigation and mobile/tablet/desktop overflow. For no-microphone/offline provider, prove typed-command fallback; explicitly label browser API simulated tests. Use semantic roles/test IDs and observable state, no fixed sleeps or hashed CSS selectors. Record four-card completion timing <=15s on the documented warm reference machine and actual click-to-ledger timing; distinguish cold startup and human time. Keep artifacts scrubbed of OTP/password/token screenshots or redact before retaining them.

Run `uv run python scripts/verify.py --phase 5`. This must include cumulative backend checks, strict frontend lint/tsc/tests/Vite build and actual Playwright HTTP/DB workflow. Export/generate OpenAPI types and fail on schema drift. Fix all failures before close; do not lower timing/security assertions to make green output.
```

### Prompt 5.5 — Phase Closing Audit, Gap Remediation & Sign-Off

```text
Close Phase 5 from root. Read prompts.md global rules/C1–C6 and inspect every frontend file and touched backend integration. Audit three-pane responsiveness, both language keysets, exact currency/issue rendering, strict props/state/API types, runtime response validation, auth/OTP in-memory lifecycle, manual approval, speech cleanup/consent/fallback and one-click demo isolation. Confirm every visible enabled action reaches an implemented endpoint, with no fake buttons or mock-only success path. Check exact touched files for TODO/FIXME, any/unsafe casts, unused imports, console logging, personal paths, hardcoded credentials, swallowed errors and unawaited calls.

Output a Gap & Remediation Plan, execute all fixes and run `uv run python scripts/verify.py --phase 5` in full: Ruff, mypy, cumulative backend tests/build/smoke, frontend lint, tsc, Vitest, Vite build and Playwright real backend. Inspect browser screenshots/layout and DB assertions; retain only scrubbed evidence. Record supported browser behavior and actual speed measurements without claiming unavailable speech engines were verified. If required browser binaries or native OCR assets are absent, provision them or leave the phase blocked, never skip the gate.

Update Phase 5 tracker only on success. Print a handover with command exits/counts/artifacts, schema generation status, browser/viewports tested, measured demo timings, security/error-path evidence, remaining external deployment prerequisites and next prompt 6.1. Stop; do not deploy, commit/push or start Phase 6.
```

## Phase 6 — Security/Eval Test Suite, GitHub Actions CI, Zero-Cost Deployment (Cloudflare Pages + Persistent Backend) & Production Hardening

Goal: independently verified security/evaluation gates, repeatable CI, recoverable durable storage and an honest $0 service-cost deployment runbook. Files owned: 6.2–6.4 in the architecture; scoped fixes to prior owners and verifier/package/docs integration. Out of scope: changing SOP formulas, adding paid services, provisioning accounts, publishing deployments or substituting remote database semantics without a separate implementation.

### Prompt 6.1 — Phase Kickoff & Prior-Phase Audit

```text
Start Phase 6 in a fresh chat from root. Read prompts.md global rules, architecture, C1–C6, tracker, security coverage matrix, source notes and Phase 6. Inspect instructions/Git status and actual prior implementation, especially deployment-relevant settings, auth, transactions, native OCR assets, upload bounds, demo isolation and frontend generated API types. Run `uv sync --locked --group dev`, `pnpm --dir frontend install --frozen-lockfile` and `uv run python scripts/verify.py --phase 5`. This includes Ruff/mypy/tests/Python build/DB/API smoke and frontend lint/tsc/Vitest/Vite/real browser gates. Produce a Pass/Fail Audit Report with exact output; repair prior artifacts and rerun before expanding coverage.

Check `docker version` (client and daemon), ffprobe, local browser binaries and packaged OCR assets. Missing Docker daemon is a release validation blocker, not a reason to report a container build passed. Recheck official Cloudflare Pages limits, chosen backend persistence/terms, OAuth issuer compatibility and Google/Groq model/free-tier availability. Read-only research is authorized; signup, spending and deployment are not. Record source URL/date and quota/eligibility/card/domain/disk requirements. Do not infer continued free pricing from this plan.

Production baseline is an already-owned persistent host/local disk with one service instance; $0 refers to added hosted-service subscriptions, not free hardware/electricity/domain. Public HTTPS endpoint and a trusted compatible issuer are explicit prerequisites. If the user has no eligible persistent host/issuer, finish all local artifacts and identify public production deployment as blocked; never substitute an ephemeral SQLite host and call it production. State the plan for 6.2 security/evals, 6.3 CI/recovery, 6.4 deployment/hardening and 6.5 close.
```

### Prompt 6.2 — Adversarial Security Suite and Deterministic Evaluations

```text
Implement Phase 6 security/evals from root. Read prompts.md C1–C6 and coverage matrix, then inspect existing targeted tests. Own tests/test_security.py, tests/test_evals.py, fixtures/evals/cases.jsonl, docs/security.md and docs/evaluation.md. Reuse valid prior test evidence, extend missing attacks rather than duplicate implementation-shaped assertions. Any code fix must name its earlier owner and preserve public contracts.

Create a versioned JSONL EvalCase dataset with fields id, locale, input_kind, input, expected_fields, expected_issues, expected_intent and provenance. Include at least 36 independent cases: labeled English/Hindi/Hinglish transcripts, Devanagari amounts, threshold equalities, wrong checksum, OCR ambiguity, duplicate normalization, provider injection/unsupported fields and review-required data. No real PII. Separate text-extraction accuracy, actual image OCR accuracy, voice-intent accuracy and deterministic policy correctness. Define exact metrics: field exact-match with normalized gold values; intent exact-match; issue-set exact equality; harmful false-PASS count. Require 100% golden policy/issue sets, zero false-PASS on blocked/review/adversarial cases, and 100% known synthetic fixture issue sets; report extraction/intent rates and explicit failed cases without changing formulas or suppressing hard examples. No learned judge decides financial correctness.

Extend adversarial tests for leaked OTP/secrets in recursive JSON/logs/build artifacts; operator/MCP token confusion; cross-workspace/run IDOR; wrong JWT/issuer/audience/algorithm; RFC9207 error-response mix-up; CIMD mixed addresses/rebinding/encoding/size/deadline; origin/host spoofing; oversize multipart/body deception; malformed native parser inputs; correction invalidating approval; ticket replacement brute force; time-of-lock expiry; race/double-commit; crash rollback; malicious invoice text; and voice approval attempts. Add many-connection contention tests with bounded deadlines, real SQLite files and exact ledger counts. Assert no provider or request can override C2 rules.

Docs must map threats -> boundary -> code -> named assertion -> residual limit, including no proof of taxpayer registration, browser speech availability, 4-digit OTP protected by operator auth/three tries, external issuer requirement, native OCR cannot be force-killed by cancelling a thread, and absence of paid-service/SLA guarantees. Explain how to reproduce every release gate. Add an offline eval command through the existing verifier or `uv run pytest tests/test_evals.py -q --disable-socket --allow-unix-socket`; it emits scrubbed machine-readable metrics under artifacts/evals/ using actual expected/actual fields.

Run `uv run ruff check src tests scripts`; `uv run ruff format --check src tests scripts`; `uv run mypy src scripts`; `uv run pytest tests/test_security.py tests/test_evals.py -q --disable-socket --allow-unix-socket`; rerun any affected prior gate. Preserve failures for the remediation report. Do not substitute mocked concurrency or real-provider claims.
```

### Prompt 6.3 — CI Parity, SQLite Backup/Restore and Operational Bounds

```text
Implement Phase 6 CI/recovery from root. Read prompts.md C1/C3/C6 and existing verifier/settings/store. Own .github/workflows/ci.yml, scripts/backup.py, scripts/restore.py, tests/test_operations.py and docs/operations.md. Integrate scripts/verify.py/settings/store/README only for required operational contracts. No deployment action or external database replacement.

Define backup_database(source: Path, destination: Path) -> BackupManifest using sqlite3.Connection.backup, not a raw copy of a live WAL main file. Run integrity_check/foreign_key_check, include schema/policy version and SHA-256, write to a private temp file then atomic rename. CLI: `uv run python scripts/backup.py --source PATH --destination PATH`. Restore CLI requires service stopped, validates manifest/hash/schema/integrity, refuses overwrite unless an explicit --replace is supplied and a safety backup exists, and uses same-filesystem atomic promotion. Never copy/delete active WAL files independently. Separate encrypted secret-key backup instructions from DB backup; do not expose keys in manifests. Restored pending tickets are invalidated to prevent resurrection of used OTPs, restored operator sessions are revoked and credentials/OTP keys rotated before serving. Preserve ledger/audit history. Document restore-point loss/reconciliation before accepting new invoices; a stale backup alone cannot prove global exactly-once behavior.

Operations include one-process persistent local SQLite, startup health/readiness, disk-low behavior, bounded SQLite contention, log rotation/scrubbing, shutdown awaiting bounded worker completion, graceful timeout with supervisor termination, periodic expired-code/session cleanup, document/audio retention policy, demo cleanup, backup schedule and recovery drills. Default document files retained 30 days; ledger/audit evidence retention requires operator policy, never silent financial-history deletion. Audio is transient; pending encrypted code expires in 5min. Configure DB/data/keys outside source and web root with owner-only permissions. Expose no public metrics containing documents, identities or credentials.

CI on pull_request/push uses read-only contents permission, concurrency cancellation and pinned action commit SHAs verified from official action repositories. Set up Python 3.12/uv and the selected Node/pnpm version; install locked dependencies, packaged OCR assets, ffprobe and pinned Playwright Chromium. Cache by OS/runtime/lock hash, never secrets or production data. Run verify.py --phase 6 once after all phase files exist; offline tests block outbound sockets, installation and dependency auditing are separate online steps. Online `uv run pip-audit` and `pnpm --dir frontend audit --prod` must report actual vulnerabilities/failures; no blanket ignore list. Fork PR jobs need no secrets and run no live APIs/deploys. Artifact uploads exclude OTPs/tokens/passwords/raw documents and use bounded retention. No release-on-push automation.

Tests prove backup during concurrent write is consistent, corrupt/mismatched/newer-schema restore rejected, destination refusal/symlink safety, restore invalidates tickets/sessions, old ledger survives restore and DB/disk-unavailable readiness fails safely. Run `uv run ruff check src tests scripts`; `uv run ruff format --check src tests scripts`; `uv run mypy src scripts`; `uv run pytest tests/test_operations.py -q --disable-socket --allow-unix-socket`. Validate workflow syntax/commands and perform a local backup-restore drill; record exact results. Do not claim hosted CI ran before a real run exists.
```

### Prompt 6.4 — Cloudflare Pages, Persistent Backend and Production Release Gates

```text
Implement deployment artifacts from root. Read prompts.md C1–C6/source notes, existing app/CLI/CI and verified platform terms. Own Dockerfile, .dockerignore, deploy/bhashadesk.service, frontend/public/_headers, frontend/public/_redirects, docs/deployment.md and tests/test_deployment.py; finalize README.md/scripts/verify.py/scripts/smoke.py and Vite settings if required. Do not provision, deploy, buy a domain, push an image or create accounts.

Container: supported Python 3.12 slim base pinned to a verified digest, uv locked install, non-root numeric user, required OCR native runtime libraries and ffprobe, packaged model assets tested offline, no compiler/dev credentials in final image, exec-form start, one Uvicorn worker, /data persistent mount, explicit healthcheck without secrets. Respect configured production bind/port and do not hardcode personal usernames. No .env/var/artifacts/frontend build caches/test secrets in build context. Systemd alternative starts the same verified package/CLI on an existing host with WorkingDirectory/EnvironmentFile set by the installer, a dedicated service account, restrictive filesystem permissions, Restart=on-failure, graceful stop and documented writable data location. Provide exact deployment-variable substitution commands in docs; do not ship nonfunctional placeholder URLs in the actual app.

Cloudflare Pages static build settings: root frontend, build command `pnpm build`, output dist, pinned Node/pnpm and VITE_API_BASE_URL pointing to the validated HTTPS backend. Document locked install/build, static SPA fallback, free pages.dev HTTPS and actual current build/asset limits. _headers supplies CSP restricted to self plus the validated API origin, nosniff, Referrer-Policy, frame-ancestors and microphone permission for self; no unsafe-eval or wildcard connect-src. Deployment-time header generation may safely insert the configured HTTPS origin but must reject quotes/newlines/invalid URLs. Explain route fallback behavior, CORS exact production/preview-origin allowlist, no provider keys in frontend bundle and no API hosted in static Pages. Global static CDN has no backend cold-start promise.

Persistent backend baseline: existing owned Linux/macOS host with local disk, /data or BH_DATA_DIR across restarts, one instance, HTTPS ingress already owned/available and trusted OAuth issuer. Provide runnable Docker volume and systemd instructions using generated private keys/operator account; strict OAuth refuses incomplete config. For public ingress document a stable named Cloudflare Tunnel only when an existing domain/account/eligibility is verified; a domain purchase is not $0 and a temporary Quick Tunnel is demo-only. Do not recommend free Render ephemeral filesystems or assume Hugging Face attached object buckets provide SQLite WAL filesystem semantics. No durable ledger on an ephemeral demo host. Report hosting card, region, sleep, disk, quota, domain and auth dependencies explicitly. Optional Turso/libSQL notes explain that remote transactions/dedup require a separately implemented/tested Store adapter; no connection-string swap or promised support. Paid persistent disks may be described only as outside the $0 baseline, never enabled automatically.

Document exact user-supplied production issuer requirements, protected-resource metadata/client registration setup, CLI PKCE/RFC9207 compatibility probe and operator-account setup. No paid auth SaaS or newly built auth server is required by the application; absent compatible existing issuer remains a public-release blocker. Verify current free-tier model eligibility without enabling billing; default offline remains fully usable. Document PyMuPDF/model/dependency licenses and unresolved distribution obligations factually; do not silently license the user's project or claim legal clearance.

Tests check production config fail-closed, no dev bypass/public demo-to-main-db paths, headers/CSP/API origin validation, no secrets in built static output, health readiness and packaged migrations/assets. Container smoke builds and runs the real image with temporary private files/keys and persistent volume, performs strict JWT rejection/acceptance plus real receipt approval, restarts container and proves the same ledger entry remains; no internet during inference. Use an internal test-only issuer/JWKS fixture, clearly not production proof. A missing daemon/assets is a blocker, never a skipped success. Verify.py --phase 6 runs the container smoke and full backend/frontend suite; online dependency scans run separately and record status.

Run `uv run python scripts/verify.py --phase 6`; `uv run pip-audit`; `pnpm --dir frontend audit --prod`. Remediate in-scope issues and rerun affected checks. Write a release prerequisites report separating passed local gates, actual deployment evidence (if none, say not deployed), and missing external host/HTTPS/issuer eligibility. Keep $0 service-cost claim conditional on those concrete prerequisites.
```

### Prompt 6.5 — Phase Closing Audit, Gap Remediation & Sign-Off

```text
Close the entire six-phase build from root. Read prompts.md global rules/C1–C6, architecture, coverage matrix and every phase's recorded evidence. Inspect all Phase 6 files plus files changed by remediation. Verify every architecture path exists and has a real implementation/consumer; every security invariant maps to a passing automated assertion; every enabled console action works against real API/storage; no source TODO/FIXME, unused import, unsafe any, personal path, hardcoded secret, swallowed exception, blocking async path or fake deployment claim remains. Scope searches to listed/touched files and report secret findings without printing values.

Produce a concise Gap & Remediation Plan, execute all authorized local repairs and rerun `uv run python scripts/verify.py --phase 6` plus `uv run pip-audit` and `pnpm --dir frontend audit --prod`. Inspect actual cumulative lint/type/test/build/browser/eval/container/backup evidence. Require real Docker restart persistence, real offline OCR and actual ledger assertions; mocked providers do not demonstrate live provider access. Verify CI commands match local commands; if hosted GitHub Actions was not run, say so. Do not alter formulas or weaken security/timing assertions to eliminate failures.

Update Phase 6 tracker only when required local gates pass. Unavailable Docker/required native assets/failed scans leave it unchecked; missing external production host/issuer/HTTPS is separately labeled RELEASE BLOCKED even if local engineering gates pass. Never mark an untested deployment as complete. Ensure README/deployment/operations/eval/security docs describe the actual final behavior and supported limits, not abandoned plans.

Print a final compact Phase Handover Summary: paths, commands/exits/test counts, model/SDK/protocol/schema/policy versions, evaluation gold/actual metrics, actual browser/demo timing, restore/container proof, zero-cost prerequisite checklist with verified source dates, operational risks and deploy-ready versus blocked verdict. State exactly which external prerequisites remain and what command verifies each; no unsolicited account creation or paid fallback. Stop. Do not deploy, commit/push or create a seventh phase.
```

## Security Invariant → Implementation → Automated Assertion

This matrix is an acceptance map, not proof that tests have already run. The implementing agent uses these exact descriptive test names (or parameterized cases under them) so closing audits can locate each claim.

| Invariant | Implementation prompt(s) | Required test file and assertion |
| --- | --- | --- |
| Standalone without sibling traceguard; scrub before any sink | 1.2 | `tests/test_foundation.py::test_traceguard_absent_is_supported`; `test_all_sinks_receive_only_scrubbed_events` |
| Strict defaults; no production/remote/spoofed localhost bypass | 1.2, 3.2, 6.4 | `tests/test_auth.py::test_dev_bypass_requires_actual_loopback`; `tests/test_deployment.py::test_production_refuses_unsafe_auth_config` |
| Exact money and schema validation | 1.2, 2.3 | `tests/test_foundation.py::test_money_roundtrip_is_exact`; `tests/test_policy.py::test_nonfinite_negative_overprecision_money_rejected` |
| SQLite WAL/foreign keys/rollback/durable restart | 1.3 | `tests/test_store.py::test_wal_constraints_and_restart`; `test_transaction_rollback` |
| Fully offline OCR; blocking work offloaded and bounded | 2.2 | `tests/test_ocr.py::test_real_ocr_with_network_disabled`; `test_event_loop_responsive`; `test_timeout_keeps_worker_slot_until_completion` |
| GSTIN regex plus Mod-36, not regex alone | 2.3 | `tests/test_policy.py::test_gstin_golden_and_wrong_checksum`; `test_gstin_format_matrix` |
| ₹2,500 inclusive threshold, ₹15,000 exclusive cap, ₹1 tolerance | 2.3 | `tests/test_policy.py::test_golden_policy_boundaries` with all C2 boundary values |
| Hash and normalized vendor/invoice dedup, final DB enforcement | 1.3, 2.3, 3.3 | `tests/test_policy.py::test_duplicate_hash_and_vendor_invoice`; `tests/test_approvals.py::test_concurrent_duplicate_has_one_ledger_entry` |
| No LLM policy authority; failover Gemini → Groq → regex | 2.4 | `tests/test_extraction.py::test_failover_order_and_offline_zero_calls`; `test_unverified_or_injected_fields_never_pass` |
| JWT RS256/ES256; exact iss/aud and required claims/key/scope | 3.2 | `tests/test_auth.py::test_valid_rs256_and_es256`; `test_jwt_negative_matrix`; `test_unknown_or_expired_jwks_fails_closed` |
| RFC 9207 issuer/state validation before success/error processing | 3.5 | `tests/test_oauth_client.py::test_issuer_state_before_exchange_or_error`; `test_duplicate_or_missing_response_parameter_rejected` |
| RFC 9728 metadata and 401 challenge | 3.2, 3.4 | `tests/test_mcp.py::test_resource_metadata_and_challenge` |
| CIMD HTTPS/global DNS/no rebinding/redirect/proxy | 3.2 | `tests/test_cimd.py::test_private_mixed_and_mapped_addresses_blocked`; `test_connection_uses_vetted_dns_addresses`; `test_redirects_and_proxies_disabled` |
| CIMD 16KB/3s/cache/exact client_id; metadata cannot authenticate | 3.2 | `tests/test_cimd.py::test_stream_limit_deadline_cache_and_exact_id`; `tests/test_auth.py::test_cimd_cannot_grant_identity_or_scope` |
| Four-digit cryptographic OTP, 5min, three attempts; no MCP code | 3.3, 3.4 | `tests/test_approvals.py::test_otp_generation_ttl_and_attempt_limits`; `tests/test_mcp.py::test_no_otp_or_debug_preview_in_any_wire_response` |
| Only human pending endpoint exposes code; separate credentials | 3.3, 4.2 | `tests/test_api.py::test_only_operator_pending_exposes_code`; `test_mcp_token_cannot_read_or_approve_operator_tickets` |
| Validation/time/attempt/status/ledger inside BEGIN IMMEDIATE | 3.3 | `tests/test_approvals.py::test_atomic_commit_and_injected_rollback`; `test_wrong_attempts_persist_after_error`; `test_expiry_checked_after_lock` |
| Exactly-once concurrent approval and bound idempotency/replay | 3.3, 3.4 | `tests/test_approvals.py::test_two_connections_approve_once`; `test_changed_idempotency_payload_rejected`; `tests/test_mcp.py::test_bound_state_replay_and_forged_completion` |
| Genuine MRTR input_required/complete shapes and durable retry | 3.4 | `tests/test_mcp.py::test_sdk_roundtrip_across_app_instances`; `test_unsupported_protocol_creates_no_ticket` |
| 10MB counted uploads, magic/parser validation, safe filenames | 4.2 | `tests/test_api.py::test_streamed_limit_without_content_length`; `test_magic_parser_and_filename_matrix`; `test_upload_cleanup_on_failure` |
| PDF/image resource caps; no active or remote content execution | 2.2, 4.2 | `tests/test_ocr.py::test_parser_resource_limits`; `tests/test_security.py::test_untrusted_document_cannot_fetch_or_execute` |
| Per-workspace identity/Origin/CORS/Host and rate limits | 3.2, 3.3, 4.2 | `tests/test_api.py::test_origin_host_and_workspace_isolation`; `tests/test_security.py::test_rate_limits_survive_restart_and_ticket_replacement` |
| ASR consent/bounds/cleanup; voice cannot approve | 4.3, 5.3 | `tests/test_asr.py::test_audio_consent_duration_and_cleanup`; `test_voice_cannot_approve`; `frontend/tests/voice-approval.test.tsx` manual-only approval cases |
| Demo uses real pipeline/isolated store and three blocking categories | 4.4, 5.4 | `tests/test_demo_cli.py::test_four_real_receipts_and_isolated_demo_store`; `frontend/e2e/operator.spec.ts` actual four-card/one-ledger workflow |
| OTP/session absent from browser storage/logs; no auto-approve | 5.2, 5.3 | `frontend/tests/voice-approval.test.tsx` storage/logout/manual-submit assertions; `tests/test_security.py::test_secret_leakage_scan` |
| Bilingual/typed fallback/UI actions actually work | 5.2–5.4 | `frontend/e2e/operator.spec.ts` locales, no-mic typed flow, mobile widths, blocked actions and <=15s warm result timing |
| Golden deterministic evaluation; zero harmful false-PASS | 6.2 | `tests/test_evals.py::test_golden_policy_issue_sets`; `test_no_harmful_false_pass`; metrics artifact contains expected/actual |
| Consistent backup/recovery and no resurrected approval/session | 6.3 | `tests/test_operations.py::test_online_backup_restore_integrity`; `test_restore_revokes_pending_and_sessions` |
| Production persistent volume/strict auth/no secret static assets | 6.4 | `tests/test_deployment.py::test_production_config_and_static_headers`; phase-6 container smoke authenticates, approves, restarts and re-reads ledger |

## Verified Design References and Deployment Limits

References were inspected on 2026-12-11 for this plan. Implementation kickoffs must check the actually installed SDK and live provider/hosting terms again; a link is not runtime proof.

- [Official MCP Python SDK multi-round-trip guide](https://py.sdk.modelcontextprotocol.io/handlers/multi-round-trip/) identifies `InputRequiredResult` and the protocol version that supports it. [Versioned MCP multi-round-trip specification](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/specification/2026-07-28/basic/patterns/mrtr.mdx) is the wire-contract reference. Pin an installed implementation supporting that contract; do not rename a custom response and call it MCP compatibility.
- [RFC 9207](https://www.rfc-editor.org/rfc/rfc9207.html) specifies authorization-response issuer identification. [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728.html) specifies protected-resource metadata. They address different checks; JWT signature/issuer/audience validation is an additional resource-server obligation. [MCP authorization guidance](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/docs/2026-07-28/tutorials/security/authorization.mdx) explains PKCE and issuer discovery. This plan adds stricter product-specific admission/bounds for CIMD.
- [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing) lists model-tier pricing and data-use terms. [Groq model catalog](https://console.groq.com/docs/models) and [Groq rate limits](https://console.groq.com/docs/rate-limits) must be checked against the actual account. Requested identifiers remain configurable defaults; availability/free quota may differ or disappear. No quotas are hardcoded as guaranteed. Offline mode remains the reproducible baseline.
- [Cloudflare Pages limits](https://developers.cloudflare.com/pages/platform/limits/) documents static hosting limits; it does not provide a persistent Python process/database. [Named Tunnel prerequisites](https://developers.cloudflare.com/tunnel/get-started/) include a host and domain, while [Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/) are for development. The plan does not count buying a domain as $0.
- [Render free-service documentation](https://render.com/docs/free) describes limitations unsuitable for this durable ledger baseline. [Hugging Face Spaces storage](https://huggingface.co/docs/hub/spaces-storage) describes storage options; an attached object-backed mount is not evidence of SQLite WAL locking/fsync compatibility or a guaranteed free persistent service. Neither is silently selected as a production backend.
- [GSTIN Mod-36 implementation reference](https://docs.rs/indycheck/latest/indycheck/luhn36/index.html) provides an independent algorithm description for checksum cross-checking. The ₹2,500/₹15,000/₹1 thresholds are this product's stated SOP, not a legal interpretation or registration-status lookup.

## Plan-Only Consistency Review

Before considering this document complete, verify these properties without creating application code:

1. Six phase sections, sequential prompt numbering, kickoff first and closing last, with two to four atomic implementation prompts between them.
2. Every exact architecture file is owned by a named prompt; each owner explicitly lists that path or an unambiguous same-directory grouped filename. This document is owned by this planning task and phase closings. Generated runtime paths are not missing source deliverables.
3. C1–C6 define shared schemas, auth identities, monetary boundaries, ticket state, HTTP shapes, provider limits, demo isolation and gate semantics once. Prompt-specific details must agree with those contracts.
4. Every hard invariant has an implementation owner and an automated assertion in the matrix. Test names are obligations for future implementation, not a claim of existing passing tests.
5. Every implementation prompt gives owned paths, typed callable/component/endpoint contracts, error/edge cases, tests in the same step and exact verification commands. Kickoff/closing prompts provide prior-phase audit, remediation, evidence and stop boundaries.
6. Tracker commands point to the verifier created in 1.1 and completed incrementally; each phase gate requires all files/tests owned through that phase and only applicable frontend/container gates. No phase relies on a future-phase fixture, endpoint, command or UI for its mandatory gate.
7. $0 service cost, persistence, HTTPS, compatible issuer, native tooling, real human approval and unavailable speech/provider behavior are explicit constraints. Engineering completion and an actually verified public deployment are separate verdicts.

Planning status: the application has not been built, tested or deployed. Execute Prompt 1.1 in a new chat to begin.
