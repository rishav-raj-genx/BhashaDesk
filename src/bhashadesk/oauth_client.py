"""In-memory public-client PKCE flow with RFC 9207 and a bounded loopback callback."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import re
import secrets
import socket
import ssl
import threading
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from time import monotonic, time
from typing import Annotated
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from bhashadesk.cimd import json_object, public_hostname
from bhashadesk.errors import DomainError

CALLBACK_TIMEOUT = 120.0
NETWORK_TIMEOUT = 5.0
MAX_BODY = 16_384


class OAuthError(DomainError):
    def __init__(self) -> None:
        super().__init__("OAUTH_RESPONSE_REJECTED", "OAuth response failed security validation.")


class OAuthDenied(DomainError):
    def __init__(self) -> None:
        super().__init__("OAUTH_ACCESS_DENIED", "Authorization was denied.")


class OAuthUnavailable(DomainError):
    def __init__(self) -> None:
        super().__init__("OAUTH_UNAVAILABLE", "OAuth service or callback is unavailable.", True)


def _https(value: str) -> str:
    public_hostname(value)
    if urlsplit(value).query:
        raise ValueError("OAuth endpoint URLs must not include query parameters")
    return value


class AuthorizationServerMetadata(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True, hide_input_in_errors=True)
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    response_types_supported: tuple[str, ...]
    grant_types_supported: tuple[str, ...] = ("authorization_code",)
    response_modes_supported: tuple[str, ...] = ("query",)
    code_challenge_methods_supported: tuple[str, ...]
    token_endpoint_auth_methods_supported: tuple[str, ...]
    authorization_response_iss_parameter_supported: bool
    scopes_supported: tuple[str, ...] | None = None

    @field_validator("issuer", "authorization_endpoint", "token_endpoint")
    @classmethod
    def endpoint(cls, value: str) -> str:
        return _https(value)


class OAuthClientConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)
    issuer: Annotated[str, Field(min_length=1, max_length=2048)]
    client_id: Annotated[str, Field(min_length=1, max_length=2048)]
    resource: Annotated[str, Field(min_length=1, max_length=2048)]
    redirect_uri: Annotated[str, Field(min_length=1, max_length=2048)]
    scopes: frozenset[str] = frozenset({"mcp:read", "mcp:write"})
    allow_dynamic_loopback_port: bool = False
    metadata: AuthorizationServerMetadata | None = None

    @field_validator("issuer", "resource")
    @classmethod
    def public_url(cls, value: str) -> str:
        return _https(value)

    @model_validator(mode="after")
    def client_contract(self) -> OAuthClientConfig:
        parsed = urlsplit(self.redirect_uri)
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.port is None
            or parsed.netloc != f"127.0.0.1:{parsed.port}"
            or not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+", parsed.path)
            or (parsed.port == 0 and not self.allow_dynamic_loopback_port)
            or any(ord(char) <= 32 or ord(char) >= 127 for char in self.client_id)
            or not self.scopes
            or len(self.scopes) > 16
            or any(
                not re.fullmatch(r"[\x21\x23-\x5B\x5D-\x7E]{1,128}", scope) for scope in self.scopes
            )
        ):
            raise ValueError("Invalid native OAuth client configuration")
        return self


class AuthorizationCode(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    value: SecretStr = Field(repr=False, exclude=True)
    attempt_id: str


class AccessToken(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    value: SecretStr = Field(repr=False, exclude=True)
    token_type: str = "Bearer"
    scopes: frozenset[str]
    expires_at: float | None = None


@dataclass
class _Lifecycle:
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    callback_used: bool = False
    exchange_used: bool = False
    cancelled: bool = False
    code: AuthorizationCode | None = field(default=None, repr=False)


@dataclass(frozen=True)
class AuthorizationAttempt:
    config: OAuthClientConfig
    state: SecretStr = field(repr=False)
    code_verifier: SecretStr = field(repr=False)
    authorization_url: SecretStr = field(repr=False)
    attempt_id: str
    expires_at: float
    _lifecycle: _Lifecycle = field(default_factory=_Lifecycle, repr=False, compare=False)


def _metadata(config: OAuthClientConfig) -> AuthorizationServerMetadata:
    value = config.metadata
    if (
        value is None
        or value.issuer != config.issuer
        or not value.authorization_response_iss_parameter_supported
        or "S256" not in value.code_challenge_methods_supported
        or "code" not in value.response_types_supported
        or "authorization_code" not in value.grant_types_supported
        or "query" not in value.response_modes_supported
        or "none" not in value.token_endpoint_auth_methods_supported
        or (
            value.scopes_supported is not None
            and not config.scopes.issubset(value.scopes_supported)
        )
    ):
        raise OAuthError()
    return value


def start_authorization(config: OAuthClientConfig) -> AuthorizationAttempt:
    metadata = _metadata(config)
    if not urlsplit(config.redirect_uri).port:
        raise OAuthError()
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    parameters = {
        "response_type": "code",
        "client_id": config.client_id,
        "redirect_uri": config.redirect_uri,
        "resource": config.resource,
        "scope": " ".join(sorted(config.scopes)),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "response_mode": "query",
    }
    return AuthorizationAttempt(
        config,
        SecretStr(state),
        SecretStr(verifier),
        SecretStr(metadata.authorization_endpoint + "?" + urlencode(parameters)),
        secrets.token_hex(16),
        monotonic() + CALLBACK_TIMEOUT,
    )


def _one(query: Mapping[str, Sequence[str]], key: str) -> str:
    values = query.get(key)
    if isinstance(values, str | bytes) or values is None or len(values) != 1:
        raise OAuthError()
    value = values[0]
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise OAuthError()
    return value


def validate_authorization_response(
    query: Mapping[str, Sequence[str]], attempt: AuthorizationAttempt
) -> AuthorizationCode:
    issuer, state = _one(query, "iss"), _one(query, "state")
    if issuer != attempt.config.issuer or not hmac.compare_digest(
        state.encode(), attempt.state.get_secret_value().encode()
    ):
        raise OAuthError()
    lifecycle = attempt._lifecycle
    with lifecycle.lock:
        if lifecycle.callback_used or lifecycle.cancelled or monotonic() >= attempt.expires_at:
            raise OAuthError()
        allowed = {
            "iss",
            "state",
            "code",
            "error",
            "error_description",
            "error_uri",
            "resource",
            "redirect_uri",
        }
        if len(query) > len(allowed) or any(key not in allowed for key in query):
            raise OAuthError()
        for key in query:
            _one(query, key)
        for key, expected in (
            ("resource", attempt.config.resource),
            ("redirect_uri", attempt.config.redirect_uri),
        ):
            if key in query and _one(query, key) != expected:
                raise OAuthError()
        if "error" in query:
            if "code" in query:
                raise OAuthError()
            lifecycle.callback_used, lifecycle.cancelled = True, True
            raise OAuthDenied()
        if "error_description" in query or "error_uri" in query:
            raise OAuthError()
        value = _one(query, "code")
        if any(ord(char) <= 32 or ord(char) == 127 for char in value):
            raise OAuthError()
        code = AuthorizationCode(value=SecretStr(value), attempt_id=attempt.attempt_id)
        lifecycle.code, lifecycle.callback_used = code, True
        return code


class OAuthHttp:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def request(self, url: str, form: Mapping[str, str] | None = None) -> bytes:
        _https(url)
        try:
            async with asyncio.timeout(NETWORK_TIMEOUT):
                context = await asyncio.to_thread(ssl.create_default_context)
                async with (
                    httpx.AsyncClient(
                        verify=context,
                        transport=self._transport,
                        trust_env=False,
                        follow_redirects=False,
                        timeout=NETWORK_TIMEOUT,
                    ) as client,
                    client.stream(
                        "POST" if form is not None else "GET",
                        url,
                        data=dict(form) if form is not None else None,
                        headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                    ) as response,
                ):
                    if (
                        response.status_code != 200
                        or response.headers.get("Content-Encoding", "identity").lower()
                        != "identity"
                        or response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                        != "application/json"
                    ):
                        raise OAuthError()
                    data = bytearray()
                    async for part in response.aiter_raw(chunk_size=4096):
                        if len(data) + len(part) > MAX_BODY:
                            raise OAuthError()
                        data.extend(part)
                    result = bytes(data)
                    json_object(result)
                    return result
        except OAuthError:
            raise
        except (httpx.HTTPError, TimeoutError):
            raise OAuthUnavailable() from None
        except (ValueError, DomainError):
            raise OAuthError() from None


class _TokenResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, hide_input_in_errors=True)
    access_token: Annotated[str, Field(min_length=1, max_length=8192)]
    token_type: str
    expires_in: Annotated[int, Field(ge=1, le=2_147_483_647)] | None = None
    scope: str | None = None
    resource: str | None = None


_CLEAR_QUERY_SCRIPT = b'history.replaceState(null,"",location.pathname);'
_ACK = (
    b'<!doctype html><meta charset="utf-8"><script>'
    + _CLEAR_QUERY_SCRIPT
    + b"</script><p>Authorization response received. Return to the application.</p>"
)
_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_CLEAR_QUERY_SCRIPT).digest()).decode("ascii")


class _CallbackListener:
    def __init__(self, config: OAuthClientConfig) -> None:
        parsed = urlsplit(config.redirect_uri)
        self.path, self.deadline = parsed.path, monotonic() + CALLBACK_TIMEOUT
        self.attempt: AuthorizationAttempt | None = None
        self.done = threading.Event()
        self.result: AuthorizationCode | OAuthDenied | None = None
        self._socket_lock = threading.Lock()
        self._sockets: set[socket.socket] = set()
        self._closing = False
        listener = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 1.0

            def log_message(self, format: str, *args: object) -> None:
                return None

            def _reply(self, status: int) -> None:
                self.close_connection = True
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header(
                    "Content-Security-Policy",
                    f"default-src 'none'; script-src 'sha256-{_SCRIPT_HASH}'; "
                    "frame-ancestors 'none'",
                )
                self.send_header("Content-Length", str(len(_ACK)))
                self.end_headers()
                try:
                    self.wfile.write(_ACK)
                except OSError:
                    return None

            def send_error(
                self, code: int, message: str | None = None, explain: str | None = None
            ) -> None:
                self.path, self.requestline, self.raw_requestline = listener.path, "", b""
                self._reply(code)

            def do_GET(self) -> None:
                target = self.path
                self.path, self.requestline, self.raw_requestline = listener.path, "", b""
                try:
                    parts = urlsplit(target)
                    hosts = self.headers.get_all("Host", [])
                    if (
                        len(target) > 8192
                        or re.search(r"%(?![0-9A-Fa-f]{2})", target)
                        or parts.scheme
                        or parts.netloc
                        or parts.path != listener.path
                        or parts.fragment
                        or hosts != [listener.host]
                        or listener.attempt is None
                        or listener.done.is_set()
                        or monotonic() >= listener.deadline
                    ):
                        raise OAuthError()
                    query = parse_qs(
                        parts.query,
                        keep_blank_values=True,
                        strict_parsing=True,
                        encoding="utf-8",
                        errors="strict",
                        max_num_fields=8,
                    )
                    try:
                        response: AuthorizationCode | OAuthDenied = validate_authorization_response(
                            query, listener.attempt
                        )
                    except OAuthDenied as denial:
                        response = denial
                    finally:
                        query.clear()
                except (ValueError, DomainError):
                    self._reply(400)
                    return
                finally:
                    target = ""
                listener.result = response
                try:
                    self._reply(200)
                finally:
                    listener.done.set()

        class Server(HTTPServer):
            allow_reuse_address = False

            def get_request(self) -> tuple[socket.socket, tuple[str, int]]:
                peer, address = self.socket.accept()
                with listener._socket_lock:
                    if listener._closing:
                        peer.close()
                        raise OSError("Callback listener is closing")
                    listener._sockets.add(peer)
                return peer, address

            def shutdown_request(
                self, request: socket.socket | tuple[bytes, socket.socket]
            ) -> None:
                try:
                    super().shutdown_request(request)
                finally:
                    with listener._socket_lock:
                        if isinstance(request, socket.socket):
                            listener._sockets.discard(request)

        self.server = Server(("127.0.0.1", parsed.port or 0), Handler)
        self.host = f"127.0.0.1:{self.server.server_port}"
        self.redirect_uri = f"http://{self.host}{self.path}"
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )

    def start(self, attempt: AuthorizationAttempt) -> None:
        self.attempt = attempt
        self.thread.start()

    def wait(self) -> AuthorizationCode:
        remaining = max(0.0, self.deadline - monotonic())
        if not self.done.wait(remaining) or self.result is None:
            raise OAuthUnavailable()
        if isinstance(self.result, OAuthDenied):
            raise self.result
        return self.result

    def close(self) -> None:
        with self._socket_lock:
            self._closing = True
            for peer in self._sockets:
                # A handler can have closed the socket before removing it from the set.
                with suppress(OSError):
                    peer.shutdown(socket.SHUT_RDWR)
        if self.thread.is_alive():
            self.server.shutdown()
            self.thread.join(timeout=2)
        self.server.server_close()
        self.done.set()
        self.result = None


class OAuthClient:
    def __init__(
        self,
        http: OAuthHttp | None = None,
        *,
        open_browser: Callable[[str], bool] = webbrowser.open,
    ) -> None:
        self.http, self.open_browser = http or OAuthHttp(), open_browser

    async def discover(self, config: OAuthClientConfig) -> OAuthClientConfig:
        parsed = urlsplit(config.issuer)
        url = (
            f"{parsed.scheme}://{parsed.netloc}/.well-known/oauth-authorization-server{parsed.path}"
        )
        raw = await self.http.request(url)
        try:
            metadata = AuthorizationServerMetadata.model_validate_json(raw)
            verified = config.model_copy(update={"metadata": metadata})
            _metadata(verified)
            return verified
        except (ValueError, DomainError):
            raise OAuthError() from None

    async def exchange_code(
        self, code: AuthorizationCode, attempt: AuthorizationAttempt
    ) -> AccessToken:
        lifecycle = attempt._lifecycle
        with lifecycle.lock:
            if (
                not lifecycle.callback_used
                or lifecycle.exchange_used
                or lifecycle.cancelled
                or lifecycle.code is not code
                or code.attempt_id != attempt.attempt_id
                or monotonic() >= attempt.expires_at
            ):
                raise OAuthError()
            lifecycle.exchange_used = True
            lifecycle.code = None
        metadata = _metadata(attempt.config)
        form = {
            "grant_type": "authorization_code",
            "client_id": attempt.config.client_id,
            "code": code.value.get_secret_value(),
            "code_verifier": attempt.code_verifier.get_secret_value(),
            "redirect_uri": attempt.config.redirect_uri,
            "resource": attempt.config.resource,
        }
        try:
            raw = await self.http.request(metadata.token_endpoint, form)
            token = _TokenResponse.model_validate_json(raw)
            scopes = (
                frozenset(token.scope.split()) if token.scope is not None else attempt.config.scopes
            )
            if (
                token.token_type.lower() != "bearer"
                or scopes != attempt.config.scopes
                or (token.resource is not None and token.resource != attempt.config.resource)
                or any(ord(char) <= 32 or ord(char) == 127 for char in token.access_token)
            ):
                raise OAuthError()
            return AccessToken(
                value=SecretStr(token.access_token),
                scopes=scopes,
                expires_at=time() + token.expires_in if token.expires_in is not None else None,
            )
        except (ValueError, DomainError):
            raise OAuthError() from None
        finally:
            form.clear()

    async def authorize_in_browser(self, config: OAuthClientConfig) -> AccessToken:
        verified = await self.discover(config)
        listener: _CallbackListener | None = None
        attempt: AuthorizationAttempt | None = None
        try:
            binding = asyncio.create_task(asyncio.to_thread(_CallbackListener, verified))
            try:
                listener = await asyncio.shield(binding)
            except asyncio.CancelledError:
                listener = await binding
                raise
            bound = OAuthClientConfig.model_validate(
                verified.model_dump() | {"redirect_uri": listener.redirect_uri}
            )
            attempt = start_authorization(bound)
            startup = asyncio.create_task(asyncio.to_thread(listener.start, attempt))
            try:
                await asyncio.shield(startup)
            except asyncio.CancelledError:
                await startup
                raise
            async with asyncio.timeout(max(0.0, listener.deadline - monotonic())):
                if not await asyncio.to_thread(
                    self.open_browser, attempt.authorization_url.get_secret_value()
                ):
                    raise OAuthUnavailable()
                code = await asyncio.to_thread(listener.wait)
        except (OSError, TimeoutError):
            if attempt is not None:
                attempt._lifecycle.cancelled = True
            raise OAuthUnavailable() from None
        except BaseException:
            if attempt is not None:
                attempt._lifecycle.cancelled = True
            raise
        finally:
            if listener is not None:
                await asyncio.to_thread(listener.close)
        return await self.exchange_code(code, attempt)


_default_client = OAuthClient()


async def exchange_code(code: AuthorizationCode, attempt: AuthorizationAttempt) -> AccessToken:
    return await _default_client.exchange_code(code, attempt)


async def authorize_in_browser(config: OAuthClientConfig) -> AccessToken:
    return await _default_client.authorize_in_browser(config)
