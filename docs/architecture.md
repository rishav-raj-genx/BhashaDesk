# BhashaDesk trust and approval architecture

BhashaDesk is an OAuth resource server. It does not issue production OAuth credentials or implement an authorization server. Phase 3 provides backend services, stateless MCP transport and a reusable browser OAuth client; document REST routes, the console and the packaged CLI belong to later phases.

## Identity and transport

The lock pins `mcp==2.3.0` and `mcp-types==2.3.0`, using protocol `2026-07-28`. The official SDK's stateless HTTP server and client serialize `resultType`, `inputRequests`, `inputResponses` and `requestState`. `InputRequiredResult` and `ElicitRequest` are SDK types. There is no private approval RPC, process-local MCP session, legacy initialization dependency or sticky-routing requirement. The gateway uses a single local SQLite WAL database; this is not a design for replicas sharing a network filesystem.

| Credential | Accepted by | Authority |
| --- | --- | --- |
| External issuer access JWT | MCP gateway | Allowed signed workspace, subject, client and MCP scopes |
| Opaque operator session | Operator service | Provisioned operator and workspace; human action required |
| Opaque request state | Approval resume service after MCP authentication | Bound operation lookup only; never permission to approve |
| Four-digit code | Operator approval service with explicit confirmation | One pending operation, at most three attempts, five minutes |

The gateway accepts RS256 and ES256 access tokens with `typ=at+jwt`, a configured issuer and exact resource audience, bounded time claims, a trusted `kid`/algorithm/key binding, nonempty subject/client ID and signed workspace UUID in the configured allowlist. It rejects ID-token fallback, token-selected key URLs and unknown workspace defaults. Required scopes are `mcp:read` for audit/status and both `mcp:read` and `mcp:write` for submission. These scopes do not grant operator privileges. JWKS networking uses only the configured URL, bounded responses and a maximum 300-second cache lifetime; expired keys cannot authorize requests after refresh failure.

The two public RFC 9728 metadata paths advertise the configured canonical `/mcp` resource. Missing authentication produces a metadata bearer challenge. Gateway middleware bounds request size and checks Host and Origin. Development bypass requires the explicit development configuration, loopback bind and actual socket peer, Host and Origin together; forwarding headers cannot establish local identity. Strict startup validates credential files, issuer configuration and workspace bindings before readiness.

## OAuth client and production issuer contract

`oauth_client.py` is a reusable native-client service, not a full CLI or token store. Discovery must advertise the exact configured issuer, authorization-code flow, query responses, public-client token authentication (`none`), PKCE `S256` and `authorization_response_iss_parameter_supported=true`. HTTPS discovery and token requests disable redirects and environment proxies, enforce a five-second total deadline and reject compressed, malformed or oversized bodies (16,384 bytes). Configured endpoint identities remain external to the resource server.

The native client creates fresh 256-bit state and a strong PKCE verifier/challenge. It binds only `127.0.0.1`, requires a fixed registered callback path and exact Host, and closes the listener after one accepted callback or a maximum 120 seconds. Runtime allocation of a port requires explicit `allow_dynamic_loopback_port` configuration, representing an issuer registration that supports RFC 8252 loopback-port variation. It is not inferred from arbitrary metadata. Fixed-port registrations retain their exact configured redirect. Browser opening, listener operations and blocking certificate setup run outside the event loop.

For successful and error callbacks, exactly one `state` and exactly one `iss` must match the attempt before any code exchange or denial display. Issuer equality is textual: trailing slashes and other normalized variants fail. The resource and exact bound redirect are preserved in authorization and exchange; contradictory callback echoes fail. Callback races and code replays cannot cause a second exchange. Provider error descriptions are never displayed; denial uses a fixed message. Request handlers suppress request-line logging, clear query references and return a static no-store page whose script removes the query from the browser address. Access tokens remain in memory, excluded from model representations and serialization; no token or refresh-token persistence is implemented.

A production issuer must issue the gateway's precise JWT access-token contract, advertise and implement RFC 9207, register the native public client and redirect policy, and support PKCE S256 and resource indicators for the canonical resource. An issuer without RFC 9207 support is incompatible. Gateway JWT issuer/audience checks do not replace the OAuth client's authorization-response issuer checks. These checks address different boundaries. Production compatibility requires an actual issuer configuration and credential-backed probe; temporary signed fixture JWTs do not establish it.

Standards: [RFC 9207](https://www.rfc-editor.org/rfc/rfc9207), [PKCE](https://www.rfc-editor.org/rfc/rfc7636), [native loopback redirects](https://www.rfc-editor.org/rfc/rfc8252#section-7.3), [authorization-server metadata](https://www.rfc-editor.org/rfc/rfc8414), [resource indicators](https://www.rfc-editor.org/rfc/rfc8707), [protected-resource metadata](https://www.rfc-editor.org/rfc/rfc9728).

## CIMD boundary

Authentication completes before any client-ID-triggered fetch. An opaque signed client ID must be explicitly registered. A URL-valued signed client ID triggers resource-server CIMD screening; the external authorization server still owns client registration and its own metadata validation. Metadata cannot choose issuer, keys, workspace or privileges.

The CIMD/JWKS fetcher rejects malformed URLs, disguised IP hosts, userinfo, alternate ports, non-global addresses, IPv4-mapped IPv6, empty DNS sets and mixed public/private answers. It validates every result and pins those exact addresses using aiohttp's public resolver/connector API while preserving the hostname for TLS certificate validation and SNI. There is no second system DNS lookup on connect. Redirects, environment proxies and decompression are disabled. A three-second total deadline includes DNS, connect, TLS and body; streaming stops at 16,384 bytes. Client metadata must be a correctly typed JSON object with the exact requested `client_id`. Successful documents alone enter a 128-entry cache for at most 300 seconds; refresh never serves stale data after error. Four-fetch admission bounds concurrent work.

## Durable approval state machine

Round 1 authenticates the MCP submitter, checks immutable deterministic audit evidence and creates or reuses a pending ticket for the same operation. A ticket binds workspace, subject, client, document/hash, audit/revision, policy version, operation digest, idempotency key and expiry. The server generates a separate 256-bit opaque random request-state token and stores its hash. Expiry and operation authority live in SQLite, not client-editable state.

```mermaid
stateDiagram-v2
    [*] --> PENDING: valid bound submission
    PENDING --> APPROVED: human confirms correct code and atomic insert
    PENDING --> LOCKED: third wrong code
    PENDING --> EXPIRED: fresh time reaches five-minute deadline
    PENDING --> REJECTED: human rejects or bound submitter declines
    PENDING --> INVALIDATED: changed audit or duplicate conflict
    APPROVED --> APPROVED: authorized replay returns same ledger ID
```

The code is exactly `str(secrets.randbelow(9000) + 1000)`. Its verification value is HMAC protected; authenticated encryption permits display only through the authenticated operator queue. The future human pending endpoint is the sole planned HTTP code-exposure boundary; Phase 3 exposes no operator HTTP route. MCP responses, errors and schemas contain neither the code nor a preview field. Elicitation directs the human to the configured console and requests completion only. A client claiming completion cannot approve or insert anything. Pending retries remain actual SDK input-required responses; terminal states produce safe explicit outcomes. The durable operator approval must precede successful round 2.

Approval executes in one worker-thread `BEGIN IMMEDIATE` transaction: acquire lock, read fresh time, validate bindings and immutable audit, account for attempts, verify code, recheck uniqueness, insert ledger and transition ticket. A correct third attempt succeeds; a third wrong attempt commits lockout. Typed negative outcomes commit failed-attempt accounting before public error mapping. An insertion/status failure rolls back the whole write. Terminal transitions clear encrypted display codes. Uniqueness guards document hashes, vendor/invoice pairs where applicable, ticket and workspace/idempotency key. Changed-payload idempotency reuse fails; authorized replay returns the original ledger ID. Issuance is limited to five tickets per document per hour, including replacement tickets.

Operator accounts use scrypt with random salt and a separate server pepper, a 15-character minimum password, generic login failures and persistent per-account/per-peer limits of five failures per 15 minutes. Sessions are separate random opaque credentials, hashed in SQLite, expire after 30 minutes and never accept MCP JWT-shaped strings. Workspace privilege is enforced again inside the approval transaction. Secrets are not telemetry fields.

## Evidence and deployment limits

`uv run python scripts/verify.py --phase 3` runs cumulative lint, formatting, strict typing, socket-restricted tests, wheel/resource inspection and offline smoke. Smoke includes native scanned OCR, deterministic policy, real signed JWT verification, an actual SDK/ASGI round 1, rejection of unauthenticated and forged-completion requests, operator-service approval, round 2 and replay, followed by a fresh interpreter reopening the database with exactly one ledger row and no terminal encrypted code. All key material and invoices are temporary, synthetic and test-only; only the configured JWKS network response is supplied by a fixture. Public sockets and providers are disabled in smoke. OAuth callback tests separately use actual loopback sockets and controlled test-only issuers.

Cloud extraction outputs are untrusted candidates, never policy authority. Deterministic local audit evidence governs ticket eligibility, and only the atomic approval service writes the ledger. No production identity, live provider, hosted console or deployment has been verified by these checks. Phase 3 closing evidence is recorded in `artifacts/phase-3/closing-audit.md`; no later-phase interface is implied by this service implementation. Callback shutdown interrupts accepted partial HTTP requests so a peer cannot hold the listener past its deadline.
