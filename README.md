# BhashaDesk

BhashaDesk MCP implements offline invoice extraction and deterministic SOP auditing
with SQLite WAL storage. Phase 1 provides settings, domain contracts and standalone
telemetry; Phase 2 adds bounded local OCR, GSTIN checks, evidence-checked optional
text providers and immutable audit/correction workflows.
Phase 3 adds strict JWT authentication, DNS-pinned CIMD screening, separate operator
sessions, atomic human approval, stateless MCP and a reusable PKCE/RFC9207 OAuth
client. Frontend, document REST routes and full CLI packaging remain later work.
Production requires a compatible external issuer; fixture JWTs do not prove
production identity or deployment readiness.
See [the trust architecture](docs/architecture.md).
`prompts.md` is the implementation contract and records phase sign-off evidence.

## Local prerequisites

Validated on macOS ARM64 with uv 0.12.4, uv-managed CPython 3.12.13,
Node 24.19.0, pnpm 11.24.0 and Git 2.50.1. Python is restricted to
`>=3.12,<3.13`; `.python-version` records the tested interpreter.
If it is missing, run `uv python install 3.12.13`.

Node 24 is a [supported LTS line](https://nodejs.org/en/about/previous-releases).
The frontend selection is Vite 8.4.2, whose published Node engine is
`^20.19.0 || >=22.12.0`; installed Node 24.19.0 satisfies it. This was checked
with `pnpm view vite@8.4.2 engines --json`. No frontend is installed or tested;
Phase 5.1 must recheck versions/support and lock its packages using pnpm.
See the [Vite prerequisites](https://vite.dev/guide/).

Internet is needed to install dependencies and the build backend initially.
The foundation checks require no API keys or sibling repository.
`ffprobe` is an optional later prerequisite for consented audio uploads;
typed transcripts will not require it.

## Setup and scaffold checks

Run from the repository root:

```sh
uv sync --locked --group dev
uv run python -c "import bhashadesk; print(bhashadesk.__version__)"
uv run ruff check src scripts
uv run mypy src scripts
uv build --out-dir artifacts/build
```

The package exports only `__version__ = "0.1.0"`; imports perform no setup or
provider activity. Hatchling builds an installable src-layout wheel. Migration
SQL is included in the wheel and checked against the source migration by the gate.

`.env.example` lists C1 configuration names and documents the required URLs
and secret files. `load_settings()` explicitly reads private `.env`; importing
the package or configuration modules does not. Defaults are `strict_oauth`,
offline providers, no cloud text consent and demo disabled. Listener startup
will require real OAuth configuration and three distinct owner-only key files
containing exactly 32 raw random bytes each, in a directory with mode 0700
and files with mode 0600;
an example configuration is not a working authorization setup. Keep databases,
uploads, backups, audio and keys under ignored `var/`; generated evidence and
build output go under ignored `artifacts/`.

## Dependency compatibility

`uv.lock` records exact resolutions; `uv sync --locked --group dev` installed
all C1 runtime/development dependencies on CPython 3.12.13/macOS ARM64.
Notable installed versions: FastAPI 0.167.0, Pydantic 2.14.4,
pydantic-settings 2.16.4, PyMuPDF 1.28.2, rapidocr-onnxruntime 1.4.4,
onnxruntime 1.32.0, Pillow 13.0.0, aiohttp 3.14.5, httpx 0.29.0,
PyJWT 2.15.1, cryptography 51.0.1, google-genai 2.34.0, Groq 1.7.0,
Typer 0.29.3 and Uvicorn 0.56.0. Ruff is 0.17.7, mypy 1.20.2,
pytest 9.2.0, pytest-asyncio 1.5.0, pytest-cov 7.1.0,
pytest-socket 0.8.1, Hypothesis 6.173.0 and pip-audit 2.10.1.
Installation does not establish OCR runtime or provider availability;
providers were neither imported nor called during setup.

The official MCP SDK is pinned to **2.3.0**, with **mcp-types 2.3.0** locked.
Installed type inspection confirms `mcp.types.LATEST_PROTOCOL_VERSION` is
`2026-07-28` and `InputRequiredResult` exposes wire fields `resultType`,
`inputRequests`, `requestState` with `resultType="input_required"`.
This matches the [official multi-round-trip guide](https://py.sdk.modelcontextprotocol.io/handlers/multi-round-trip/).
The probe below checks type/wire shape. Phase 3 also tests actual SDK/ASGI
transport round trips, durable out-of-band approval and database reopen.
Reproduce without starting a server or importing providers:

```sh
uv run python - <<'PY'
from importlib.metadata import version
from mcp.types import InputRequiredResult, LATEST_PROTOCOL_VERSION

assert version("mcp") == version("mcp-types") == "2.3.0"
assert LATEST_PROTOCOL_VERSION == "2026-07-28"
wire = {
    "resultType": "input_required",
    "inputRequests": {},
    "requestState": "compatibility-probe",
}
assert InputRequiredResult.model_validate(wire).model_dump(
    by_alias=True, exclude_none=True
) == wire
print("MCP 2.3.0 / mcp-types 2.3.0: protocol and wire shape verified")
PY
```

## Phase 1 verification and boundaries

```sh
uv run python scripts/verify.py --phase 1
```

This runs the complete Phase 1 foundation gate. Missing files, failed commands
and skipped required tests fail the gate.
The typed manifest requires each owned file and both explicit test files.
The runner executes lint, format, strict types, offline
foundation/store tests, wheel build, migration-resource inspection and real
SQLite subprocess restart smoke, stopping on failure. Command/exit/timing metadata,
parsed test counts and the observed schema version are
saved to `artifacts/phase-1/verification.json`. Child output is suppressed to
prevent raw exceptions or document/secret contents entering evidence; rerun a
failed command directly for local diagnostics. Phases 1–3 are registered;
later phases must extend the cumulative manifest and gates in their own steps.

Schema version 1 includes the nine C3 tables. Audit revisions and ledger entries
are immutable; ledger uniqueness applies per workspace, with GSTIN-pair dedup
only when GSTIN is present. Startup rejects unknown versions, migration checksum
changes and missing or altered schema guards without replacing existing data.
Use local disk, one backend instance and Store-managed connections for writes;
these register the SQL normalization and hash functions. Each synchronous Store
operation owns its connections; future async callers must offload whole operations.

Telemetry has no mandatory traceguard dependency. An installed `traceguard`
distribution can opt in through a `bhashadesk.telemetry` entry point named `sink`
exporting a synchronous `emit(event)` object. Missing adapters are normal;
incompatible adapters produce one scrubbed warning and preserve local logging.
Adapter tests use controlled compatibility doubles, not a real integration proof.

The Phase 1 gate validates foundation/storage contracts. SQL fixtures exercise
storage constraints rather than a human approval service.

## Phase 2 verification and limits

```sh
uv sync --locked --group dev
uv run python scripts/verify.py --phase 2
```

This cumulative gate runs real offline OCR tests, golden policy boundaries,
provider SDK tests with injected HTTP transports, correction races/rollback,
wheel/resource inspection and a real OCR-to-SQLite subprocess restart smoke.
Evidence is saved under `artifacts/phase-2/`. No real API keys are required.
Offline mode never contacts text providers; consented `free_tier` routing uses
Gemini, then Groq, then local regex. Live model availability and quota are not
verified by transport tests. Providers cannot approve invoices or write ledger rows.

OCR uses installed, hash-checked RapidOCR ONNX assets without runtime downloads.
Limits: two admitted jobs, a 30-second async response deadline, 10,000,000 bytes,
20 PDF pages, 20 megapixels per page and 100 megapixels per document. Timed-out
native jobs retain their slot until completion. PyMuPDF document work is serialized.
The bundled recognizer has no Devanagari dictionary; scanned pages carry an
explicit script-support review reason. Full human field confirmation is needed
to resolve that reason. OCR model attribution is Apache-2.0 at the RapidOCR/PaddleOCR
package level; individual weight license metadata is absent. PyMuPDF is
AGPL/commercial licensed.

Money uses Decimal/integer paise. `sop-v1` requires GSTIN at INR 2500.00 inclusive,
blocks totals above INR 15000.00 and arithmetic differences above INR 1.00.
Mod-36 checks format/checksum only, not live registration. Dedup reads committed
ledger entries within a trusted workspace; absent GSTIN permits file-hash dedup
only. Corrections check revisions and atomically invalidate old pending tickets.
Operator-session enforcement belongs to the future API boundary.

No OTP issuance, approval execution, OAuth listener, frontend or deployment is
implemented. After Phase 2 sign-off, the next kickoff is **3.1 in a fresh chat**.

## Phase 3 verification

Run `uv run python scripts/verify.py --phase 3` for cumulative Python checks,
wheel/resource inspection and offline signed-JWT/MCP/operator/SQLite restart smoke.
The smoke uses temporary test-only keys, disables public networking and verifies
exactly one ledger row after approval and replay. Frontend checks do not apply yet.
