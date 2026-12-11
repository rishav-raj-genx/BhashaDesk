"""Stdlib-only telemetry with bounded, allowlisted sink data.

Optional adapter contract (not an assumed traceguard API): an installed
``traceguard`` distribution may advertise exactly one entry point named ``sink``
in group ``bhashadesk.telemetry``. It exports an object with ``emit(event)``.
Without that opt-in contract, local logging continues with one compatibility
warning. Discovery and adapter failures are reported as fixed reason codes.
"""

from __future__ import annotations

import inspect
import json
import logging
import math
import re
import secrets
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import metadata
from itertools import islice
from time import monotonic
from types import MappingProxyType
from typing import Protocol, runtime_checkable

REDACTED = "[REDACTED]"
LOGGER = logging.getLogger("bhashadesk.telemetry")
_TRACE_HEADER = re.compile(r"([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})")
_SECRET_KEYS = frozenset(
    {
        "authorization",
        "cookie",
        "cookies",
        "setcookie",
        "apikey",
        "geminiapikey",
        "groqapikey",
        "otp",
        "code",
        "debugpreviewcode",
        "requeststate",
        "password",
        "token",
        "accesstoken",
        "refreshtoken",
        "secret",
        "pepper",
        "phone",
        "email",
        "pan",
        "gstin",
        "vendorgstin",
        "account",
        "accountnumber",
        "body",
        "document",
        "text",
        "ocr",
        "ocrtext",
        "transcript",
        "content",
        "message",
        "exception",
    }
)
_CONTAINERS = frozenset({"attributes", "nested", "items", "context", "details", "children"})
_NUMERIC = frozenset({"count", "duration_ms", "schema_version", "phase", "attempts"})
_STRINGS: Mapping[str, frozenset[str]] = {
    "status": frozenset({"started", "passed", "failed", "pending", "ok", "error", "blocked"}),
    "operation": frozenset(
        {
            "initialize",
            "persist_document",
            "persist_audit",
            "find_duplicates",
            "approve",
            "reject",
            "ocr",
            "extract",
            "audit",
            "upload",
            "login",
            "logout",
            "smoke",
            "verify",
        }
    ),
    "reason": frozenset({"missing_entry_point", "invalid_sink", "load_failed", "emit_failed"}),
    "error_code": frozenset(
        {
            "VALIDATION_FAILED",
            "CONFIGURATION_INVALID",
            "NOT_AUTHORIZED",
            "TICKET_EXPIRED",
            "TICKET_LOCKED",
            "CONFLICT",
            "STORAGE_BUSY",
            "DEPENDENCY_UNAVAILABLE",
            "STORAGE_UNHEALTHY",
        }
    ),
}
_EVENTS = frozenset(
    {
        "span.started",
        "span.finished",
        "span.failed",
        "telemetry.adapter_incompatible",
        "foundation.check",
        "store.initialize",
        "store.persist_document",
        "store.persist_audit",
        "store.find_duplicates",
        "approval.commit",
        "request.completed",
    }
)


@dataclass(frozen=True)
class TraceContext:
    trace_id: str
    span_id: str
    flags: int = 0
    parent_span_id: str | None = None

    def __post_init__(self) -> None:
        for value, width in ((self.trace_id, 32), (self.span_id, 16)):
            if not re.fullmatch(rf"[0-9a-f]{{{width}}}", value) or int(value, 16) == 0:
                raise ValueError("Invalid trace context identifier")
        if self.parent_span_id is not None and (
            not re.fullmatch(r"[0-9a-f]{16}", self.parent_span_id)
            or int(self.parent_span_id, 16) == 0
        ):
            raise ValueError("Invalid parent span identifier")
        if self.flags not in (0, 1):
            raise ValueError("Only the supported sampled flag may be propagated")

    @property
    def traceparent(self) -> str:
        return f"00-{self.trace_id}-{self.span_id}-{self.flags:02x}"


_context: ContextVar[TraceContext | None] = ContextVar("bhashadesk_trace", default=None)


def _identifier(width: int) -> str:
    return f"{secrets.randbelow((1 << (width * 4)) - 1) + 1:0{width}x}"


def parse_traceparent(value: str | None) -> TraceContext:
    """Restart invalid traces; accept bounded future-version prefixes per W3C.

    Unknown flag bits are ignored and never propagated. Version 00 is exactly
    55 characters; unknown versions may append fields after a dash.
    """
    if value is not None and 55 <= len(value) <= 512:
        match = _TRACE_HEADER.fullmatch(value[:55])
        if match is not None:
            version, trace_id, span_id, flags = match.groups()
            valid_tail = len(value) == 55 or (
                version != "00"
                and value[55] == "-"
                and value.isascii()
                and all(32 < ord(character) < 127 for character in value[56:])
            )
            if version != "ff" and valid_tail and int(trace_id, 16) and int(span_id, 16):
                return TraceContext(trace_id, span_id, int(flags, 16) & 1)
    return TraceContext(_identifier(32), _identifier(16))


def _scalar(key: str, value: object) -> object:
    if key in _STRINGS:
        return value if isinstance(value, str) and value in _STRINGS[key] else REDACTED
    if key == "retryable" and isinstance(value, bool):
        return value
    if (
        key in _NUMERIC
        and not isinstance(value, bool)
        and isinstance(value, (int, float))
        and 0 <= value <= 1_000_000_000
        and (not isinstance(value, float) or math.isfinite(value))
    ):
        return value
    return REDACTED


def _scrub(value: object, depth: int, budget: list[int]) -> object:
    if depth > 8 or budget[0] <= 0:
        return REDACTED
    budget[0] -= 1
    if isinstance(value, Mapping):
        result: dict[str, object] = {}
        for key, child in islice(value.items(), 64):
            normalized = (
                re.sub(r"[^a-z0-9]", "", key.lower())
                if isinstance(key, str) and len(key) <= 64
                else ""
            )
            if normalized in _SECRET_KEYS:
                result[normalized] = REDACTED
            elif isinstance(key, str) and key in _CONTAINERS:
                result[key] = _scrub(child, depth + 1, budget)
            elif isinstance(key, str) and key in (*_STRINGS, *_NUMERIC, "retryable"):
                result[key] = _scalar(key, child)
            else:
                # Unknown keys themselves may contain PII, so preserve no free text.
                result["redacted_field"] = _scrub(child, depth + 1, budget)
        return result
    if isinstance(value, (tuple, list)):
        return [_scrub(child, depth + 1, budget) for child in islice(value, 64)]
    if value is None:
        return None
    return REDACTED


def scrub(value: object) -> object:
    """Redact arbitrary free text/objects, retaining only approved operational fields.

    This deliberately removes full document bodies, PII, unknown keys and raw
    exception text rather than attempting to identify every secret with regex.
    Recursion and collection sizes are bounded, including cyclic input.
    """
    return _scrub(value, 0, [1024])


@runtime_checkable
class EventSink(Protocol):
    def emit(self, event: Mapping[str, object]) -> None: ...


_adapter_lock = threading.RLock()
_adapter_checked = False
_adapter: EventSink | None = None
_warned = False


def _event(name: str, attributes: Mapping[str, object]) -> dict[str, object]:
    context = _context.get()
    result: dict[str, object] = {
        "timestamp": datetime.now(UTC).isoformat(),
        "event": name if len(name) <= 64 and name in _EVENTS else "event",
        "attributes": scrub(attributes),
    }
    if context is not None:
        # Validated context is supplied separately from untrusted attributes.
        result.update(trace_id=context.trace_id, span_id=context.span_id)
        if context.parent_span_id is not None:
            result["parent_span_id"] = context.parent_span_id
    return result


def _warn(reason: str) -> None:
    global _warned
    with _adapter_lock:
        if _warned:
            return
        _warned = True
    LOGGER.warning(json.dumps(_event("telemetry.adapter_incompatible", {"reason": reason})))


def _discover_adapter() -> EventSink | None:
    try:
        distribution = metadata.distribution("traceguard")
    except metadata.PackageNotFoundError:
        return None
    except Exception:
        _warn("load_failed")
        return None
    try:
        entries = tuple(
            entry
            for entry in distribution.entry_points
            if entry.group == "bhashadesk.telemetry" and entry.name == "sink"
        )
        if len(entries) != 1:
            _warn("missing_entry_point")
            return None
        candidate: object = entries[0].load()
        if (
            not isinstance(candidate, EventSink)
            or not callable(candidate.emit)
            or inspect.iscoroutinefunction(candidate.emit)
        ):
            _warn("invalid_sink")
            return None
        try:
            inspect.signature(candidate.emit).bind({})
        except (TypeError, ValueError):
            _warn("invalid_sink")
            return None
        return candidate
    except Exception:
        _warn("load_failed")
        return None


def emit_event(name: str, attributes: Mapping[str, object]) -> None:
    global _adapter_checked, _adapter
    event = _event(name, attributes)
    LOGGER.info(json.dumps(event, allow_nan=False))
    with _adapter_lock:
        if not _adapter_checked:
            _adapter_checked = True
            _adapter = _discover_adapter()
        adapter = _adapter
    if adapter is not None:
        try:
            adapter.emit(MappingProxyType(event))
        except Exception:
            with _adapter_lock:
                _adapter = None
            _warn("emit_failed")


@contextmanager
def bind_trace(context: TraceContext) -> Iterator[TraceContext]:
    token = _context.set(context)
    try:
        yield context
    finally:
        _context.reset(token)


@contextmanager
def span(name: str, attributes: Mapping[str, object]) -> Iterator[TraceContext]:
    parent = _context.get()
    context = (
        TraceContext(parent.trace_id, _identifier(16), parent.flags, parent.span_id)
        if parent is not None
        else parse_traceparent(None)
    )
    started = monotonic()
    failed = False
    with bind_trace(context):
        emit_event("span.started", {**attributes, "operation": name, "status": "started"})
        try:
            yield context
        except BaseException:
            failed = True
            raise
        finally:
            emit_event(
                "span.failed" if failed else "span.finished",
                {
                    **attributes,
                    "operation": name,
                    "status": "failed" if failed else "passed",
                    "duration_ms": max(0, (monotonic() - started) * 1000),
                },
            )
