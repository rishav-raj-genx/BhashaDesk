"""Controlled test-only issuers and real loopback callbacks; no production identity proof."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import socket
import threading
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from bhashadesk import oauth_client as oauth
from bhashadesk.errors import DomainError
from bhashadesk.oauth_client import (
    AuthorizationCode,
    AuthorizationServerMetadata,
    OAuthClient,
    OAuthClientConfig,
    OAuthDenied,
    OAuthError,
    OAuthHttp,
    OAuthUnavailable,
    start_authorization,
    validate_authorization_response,
)

pytestmark = pytest.mark.allow_hosts(["127.0.0.1", "::1"])
ISSUER = "https://issuer.example.test"
RESOURCE = "https://backend.example.test/mcp"


class Body(httpx.AsyncByteStream):
    def __init__(self, data: bytes, delay: float = 0) -> None:
        self.data, self.delay, self.closed = data, delay, False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if self.delay:
            await asyncio.sleep(self.delay)
        for index in range(0, len(self.data), 1024):
            yield self.data[index : index + 1024]

    async def aclose(self) -> None:
        self.closed = True


@dataclass
class Issuer:
    metadata: dict[str, object] = field(
        default_factory=lambda: {
            "issuer": ISSUER,
            "authorization_endpoint": ISSUER + "/authorize",
            "token_endpoint": ISSUER + "/token",
            "response_types_supported": ["code"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "authorization_response_iss_parameter_supported": True,
        }
    )
    token: dict[str, object] = field(
        default_factory=lambda: {
            "access_token": "synthetic-access-token",
            "token_type": "Bearer",
            "expires_in": 300,
            "scope": "mcp:read mcp:write",
            "resource": RESOURCE,
        },
        repr=False,
    )
    requests: list[httpx.Request] = field(default_factory=list, repr=False)
    streams: list[Body] = field(default_factory=list, repr=False)
    raw: bytes | None = field(default=None, repr=False)
    headers: dict[str, str] = field(default_factory=dict)
    status: int = 200
    delay: float = 0

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        payload = self.metadata if request.method == "GET" else self.token
        stream = Body(
            self.raw if self.raw is not None else json.dumps(payload).encode(), self.delay
        )
        self.streams.append(stream)
        return httpx.Response(
            self.status, stream=stream, headers={"Content-Type": "application/json"} | self.headers
        )

    def http(self) -> OAuthHttp:
        return OAuthHttp(httpx.MockTransport(self.handle))

    def verified(self, **updates: object) -> OAuthClientConfig:
        metadata = AuthorizationServerMetadata.model_validate_json(json.dumps(self.metadata))
        return OAuthClientConfig.model_validate(
            {
                "issuer": ISSUER,
                "client_id": "desktop",
                "resource": RESOURCE,
                "redirect_uri": "http://127.0.0.1:8111/oauth/callback",
                "metadata": metadata,
            }
            | updates
        )


@pytest.fixture
def issuer() -> Issuer:
    return Issuer()


def response_for(attempt: oauth.AuthorizationAttempt, **updates: list[str]) -> dict[str, list[str]]:
    return {
        "iss": [ISSUER],
        "state": [attempt.state.get_secret_value()],
        "code": ["synthetic-authorization-code"],
    } | updates


def test_pkce_state_and_exact_resource_redirect(issuer: Issuer) -> None:
    first, second = start_authorization(issuer.verified()), start_authorization(issuer.verified())
    query = parse_qs(urlsplit(first.authorization_url.get_secret_value()).query)
    verifier = first.code_verifier.get_secret_value()
    assert len(verifier) >= 43 and verifier != second.code_verifier.get_secret_value()
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    assert query["code_challenge"] == [expected] and query["code_challenge_method"] == ["S256"]
    assert query["state"] == [first.state.get_secret_value()] and first.state != second.state
    assert query["redirect_uri"] == [first.config.redirect_uri] and query["resource"] == [RESOURCE]
    assert "code_verifier" not in query and oauth.CALLBACK_TIMEOUT == 120
    assert verifier not in repr(first) and first.authorization_url.get_secret_value() not in repr(
        first
    )


@pytest.mark.parametrize("kind", ["success", "denial"])
@pytest.mark.parametrize(
    "mutation",
    [
        "missing_iss",
        "duplicate_iss",
        "wrong_iss",
        "normalized_iss",
        "missing_state",
        "duplicate_state",
        "wrong_state",
    ],
)
@pytest.mark.asyncio
async def test_issuer_state_before_exchange_or_error(
    issuer: Issuer, kind: str, mutation: str
) -> None:
    attempt = start_authorization(issuer.verified())
    query = response_for(attempt)
    if kind == "denial":
        query.pop("code")
        query.update(
            error=["access_denied"], error_description=["<script>secret-adversarial-text</script>"]
        )
    if mutation.startswith("missing_"):
        query.pop(mutation.removeprefix("missing_"))
    elif mutation.startswith("duplicate_"):
        query[mutation.removeprefix("duplicate_")] *= 2
    elif mutation == "normalized_iss":
        query["iss"] = [ISSUER + "/"]
    else:
        query["iss" if mutation == "wrong_iss" else "state"] = ["untrusted"]
    with pytest.raises(OAuthError) as caught:
        validate_authorization_response(query, attempt)
    assert "secret-adversarial-text" not in str(caught.value)
    forged = AuthorizationCode(value=SecretStr("unvalidated"), attempt_id=attempt.attempt_id)
    with pytest.raises(OAuthError):
        await OAuthClient(issuer.http()).exchange_code(forged, attempt)
    assert issuer.requests == []


@pytest.mark.asyncio
async def test_valid_denial_is_fixed_and_cannot_exchange(issuer: Issuer) -> None:
    attempt = start_authorization(issuer.verified())
    query = response_for(attempt)
    query.pop("code")
    query.update(
        error=["access_denied"],
        error_description=["sensitive evil text"],
        error_uri=["https://evil.example.test/secret"],
    )
    with pytest.raises(OAuthDenied) as caught:
        validate_authorization_response(query, attempt)
    assert str(caught.value) == "Authorization was denied."
    with pytest.raises(OAuthError):
        await OAuthClient(issuer.http()).exchange_code(
            AuthorizationCode(value=SecretStr("fake"), attempt_id=attempt.attempt_id), attempt
        )
    assert issuer.requests == []


@pytest.mark.parametrize(
    "updates",
    [
        {"resource": ["https://other.example.test/mcp"]},
        {"redirect_uri": ["http://127.0.0.1:8112/oauth/callback"]},
        {"code": ["one", "two"]},
        {"code": [""]},
        {"code": ["bad code"]},
        {"error": ["access_denied"]},
        {"access_token": ["implicit-token"]},
        {"id_token": ["identity-token"]},
        {"error_description": ["unsolicited-error"]},
    ],
)
def test_callback_parameter_bindings_and_duplicates(
    issuer: Issuer, updates: dict[str, list[str]]
) -> None:
    attempt = start_authorization(issuer.verified())
    with pytest.raises(OAuthError):
        validate_authorization_response(response_for(attempt, **updates), attempt)


@pytest.mark.asyncio
async def test_successful_exchange_is_exact_and_single_use(
    issuer: Issuer, caplog: pytest.LogCaptureFixture
) -> None:
    attempt = start_authorization(issuer.verified())
    code = validate_authorization_response(response_for(attempt), attempt)
    client = OAuthClient(issuer.http())
    first, second = await asyncio.gather(
        client.exchange_code(code, attempt),
        client.exchange_code(code, attempt),
        return_exceptions=True,
    )
    assert isinstance(first, oauth.AccessToken) and isinstance(second, OAuthError)
    assert first.value.get_secret_value() == "synthetic-access-token"
    assert first.value.get_secret_value() not in first.model_dump_json()
    forms = [parse_qs(request.content.decode()) for request in issuer.requests]
    assert len(forms) == 1 and forms[0]["grant_type"] == ["authorization_code"]
    assert forms[0]["resource"] == [RESOURCE] and forms[0]["redirect_uri"] == [
        attempt.config.redirect_uri
    ]
    assert forms[0]["code_verifier"] == [attempt.code_verifier.get_secret_value()]
    assert code.value.get_secret_value() not in repr(code)
    assert (
        "synthetic-access-token" not in caplog.text
        and code.value.get_secret_value() not in caplog.text
    )
    with pytest.raises(OAuthError):
        validate_authorization_response(response_for(attempt), attempt)
    assert all(stream.closed for stream in issuer.streams)


@pytest.mark.parametrize(
    "mutation",
    [
        {"issuer": ISSUER + "/"},
        {"authorization_response_iss_parameter_supported": False},
        {"code_challenge_methods_supported": ["plain"]},
        {"token_endpoint_auth_methods_supported": ["client_secret_basic"]},
        {"response_types_supported": ["token"]},
        {"grant_types_supported": ["password"]},
        {"token_endpoint": "http://127.0.0.1/token"},
        {"scopes_supported": ["openid"]},
    ],
)
@pytest.mark.asyncio
async def test_discovery_requires_compatible_exact_issuer(
    issuer: Issuer, mutation: dict[str, object]
) -> None:
    issuer.metadata.update(mutation)
    config = OAuthClientConfig(
        issuer=ISSUER,
        client_id="desktop",
        resource=RESOURCE,
        redirect_uri="http://127.0.0.1:8111/oauth/callback",
    )
    with pytest.raises(OAuthError):
        await OAuthClient(issuer.http()).discover(config)
    assert len(issuer.requests) == 1 and issuer.requests[0].method == "GET"


@pytest.mark.parametrize(
    "patch",
    [
        {"redirect_uri": "http://localhost:8111/oauth/callback"},
        {"redirect_uri": "http://0.0.0.0:8111/oauth/callback"},
        {"redirect_uri": "https://127.0.0.1:8111/oauth/callback"},
        {"redirect_uri": "http://127.0.0.1:0/oauth/callback"},
        {"redirect_uri": "http://127.0.0.1:8111/oauth/callback?state=x"},
        {"redirect_uri": "http://127.0.0.1:8111/%2fcallback"},
        {"redirect_uri": "http://127.0.0.1:8111/oauth/callback#fragment"},
    ],
)
def test_callback_configuration_never_uses_remote_or_ambiguous_bindings(
    issuer: Issuer, patch: dict[str, object]
) -> None:
    with pytest.raises((ValidationError, DomainError)):
        issuer.verified(**patch)


@pytest.mark.asyncio
async def test_expired_attempt_and_modified_code_never_call_token_endpoint(issuer: Issuer) -> None:
    attempt = start_authorization(issuer.verified())
    expired = replace(attempt, expires_at=monotonic() - 1)
    with pytest.raises(OAuthError):
        validate_authorization_response(response_for(expired), expired)
    code = validate_authorization_response(response_for(attempt), attempt)
    with pytest.raises(OAuthError):
        await OAuthClient(issuer.http()).exchange_code(
            code.model_copy(update={"value": SecretStr("changed")}), attempt
        )
    assert issuer.requests == []


@pytest.mark.parametrize(
    "raw,headers,status",
    [
        (b"x" * 20_000, {}, 200),
        (b'{"x":1,"x":2}', {}, 200),
        (b"[]", {}, 200),
        (b"{}", {"Content-Encoding": "gzip"}, 200),
        (b"{}", {"Content-Type": "text/html"}, 200),
        (b"{}", {"Location": "https://evil.example.test/token"}, 302),
    ],
)
@pytest.mark.asyncio
async def test_network_body_encoding_and_redirect_bounds(
    issuer: Issuer, raw: bytes, headers: dict[str, str], status: int
) -> None:
    issuer.raw, issuer.headers, issuer.status = raw, headers, status
    with pytest.raises(OAuthError):
        await issuer.http().request(ISSUER + "/metadata")
    assert len(issuer.requests) == 1 and all(stream.closed for stream in issuer.streams)


@pytest.mark.asyncio
async def test_network_deadline_is_total_and_stream_is_closed(
    issuer: Issuer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth, "NETWORK_TIMEOUT", 0.1)
    issuer.delay = 1
    with pytest.raises(OAuthUnavailable):
        await issuer.http().request(ISSUER + "/metadata")
    assert all(stream.closed for stream in issuer.streams)


@pytest.mark.asyncio
async def test_browser_uses_real_loopback_listener_and_clears_query(issuer: Issuer) -> None:
    observed: list[dict[str, list[str]]] = []
    replies: list[httpx.Response] = []
    main_thread = threading.get_ident()

    def browser(url: str) -> bool:
        assert threading.get_ident() != main_thread
        query = parse_qs(urlsplit(url).query)
        observed.append(query)
        callback = query["redirect_uri"][0]
        with httpx.Client(trust_env=False) as local:
            replies.append(
                local.get(
                    callback
                    + "?"
                    + urlencode({"iss": ISSUER, "state": query["state"][0], "code": "browser-code"})
                )
            )
        return True

    config = issuer.verified(
        redirect_uri="http://127.0.0.1:0/oauth/callback", allow_dynamic_loopback_port=True
    )
    token = await OAuthClient(issuer.http(), open_browser=browser).authorize_in_browser(config)
    assert token.value.get_secret_value() == "synthetic-access-token"
    callback = observed[0]["redirect_uri"][0]
    assert urlsplit(callback).hostname == "127.0.0.1" and urlsplit(callback).port != 0
    form = parse_qs(issuer.requests[-1].content.decode())
    assert form["redirect_uri"] == [callback] and form["resource"] == [RESOURCE]
    assert replies[0].status_code == 200 and replies[0].headers["cache-control"] == "no-store"
    assert "history.replaceState" in replies[0].text and "browser-code" not in replies[0].text
    with httpx.Client(trust_env=False, timeout=0.2) as local, pytest.raises(httpx.ConnectError):
        await asyncio.to_thread(local.get, callback)


@pytest.mark.asyncio
async def test_callback_host_path_issuer_and_state_before_acceptance(issuer: Issuer) -> None:
    statuses: list[int] = []

    def browser(url: str) -> bool:
        query = parse_qs(urlsplit(url).query)
        target = query["redirect_uri"][0]
        values = {"iss": ISSUER, "state": query["state"][0], "code": "browser-code"}
        with httpx.Client(trust_env=False) as local:
            statuses.append(
                local.get(
                    target + "?" + urlencode(values), headers={"Host": "evil.example.test"}
                ).status_code
            )
            statuses.append(local.get(target + "/wrong?" + urlencode(values)).status_code)
            statuses.append(
                local.get(target + "?" + urlencode(values | {"iss": ISSUER + "/"})).status_code
            )
            statuses.append(
                local.get(target + "?" + urlencode(values | {"state": "unknown"})).status_code
            )
            statuses.append(local.get(target + "?" + urlencode(values)).status_code)
        return True

    await OAuthClient(issuer.http(), open_browser=browser).authorize_in_browser(
        issuer.verified(
            redirect_uri="http://127.0.0.1:0/oauth/callback", allow_dynamic_loopback_port=True
        )
    )
    assert statuses == [400, 400, 400, 400, 200]
    assert [request.method for request in issuer.requests] == ["GET", "POST"]


@pytest.mark.asyncio
async def test_callback_race_accepts_exactly_one_response(issuer: Issuer) -> None:
    statuses: list[int] = []

    def browser(url: str) -> bool:
        query = parse_qs(urlsplit(url).query)
        target = (
            query["redirect_uri"][0]
            + "?"
            + urlencode({"iss": ISSUER, "state": query["state"][0], "code": "race-code"})
        )

        def send() -> int:
            with httpx.Client(trust_env=False) as local:
                return local.get(target).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses.extend(pool.map(lambda number: send(), range(2)))
        return True

    await OAuthClient(issuer.http(), open_browser=browser).authorize_in_browser(
        issuer.verified(
            redirect_uri="http://127.0.0.1:0/oauth/callback", allow_dynamic_loopback_port=True
        )
    )
    assert sorted(statuses) == [200, 400]
    assert sum(request.method == "POST" for request in issuer.requests) == 1


@pytest.mark.asyncio
async def test_callback_deadline_and_cancellation_close_socket(
    issuer: Issuer, monkeypatch: pytest.MonkeyPatch
) -> None:
    listeners: list[oauth._CallbackListener] = []
    factory = oauth._CallbackListener

    def listener(config: OAuthClientConfig) -> oauth._CallbackListener:
        instance = factory(config)
        listeners.append(instance)
        return instance

    monkeypatch.setattr(oauth, "_CallbackListener", listener)
    monkeypatch.setattr(oauth, "CALLBACK_TIMEOUT", 0.15)
    config = issuer.verified(
        redirect_uri="http://127.0.0.1:0/oauth/callback", allow_dynamic_loopback_port=True
    )
    with pytest.raises(OAuthUnavailable):
        await OAuthClient(issuer.http(), open_browser=lambda url: True).authorize_in_browser(config)
    assert not listeners[0].thread.is_alive() and listeners[0].server.socket.fileno() == -1
    monkeypatch.setattr(oauth, "CALLBACK_TIMEOUT", 120.0)
    entered = threading.Event()

    def open_without_callback(url: str) -> bool:
        entered.set()
        return True

    task = asyncio.create_task(
        OAuthClient(issuer.http(), open_browser=open_without_callback).authorize_in_browser(config)
    )
    assert await asyncio.to_thread(entered.wait, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not listeners[1].thread.is_alive() and listeners[1].server.socket.fileno() == -1


@pytest.mark.parametrize(
    "mutation",
    [
        {"access_token": ""},
        {"access_token": "token\nvalue"},
        {"access_token": 123},
        {"token_type": "id_token"},
        {"resource": RESOURCE + "/wrong"},
        {"scope": "mcp:read mcp:write operator"},
        {"expires_in": True},
        {"expires_in": -1},
    ],
)
@pytest.mark.asyncio
async def test_invalid_tokens_fail_closed_and_cannot_reexchange(
    issuer: Issuer, mutation: dict[str, object]
) -> None:
    issuer.token.update(mutation)
    attempt = start_authorization(issuer.verified())
    code = validate_authorization_response(response_for(attempt), attempt)
    client = OAuthClient(issuer.http())
    with pytest.raises(OAuthError):
        await client.exchange_code(code, attempt)
    with pytest.raises(OAuthError):
        await client.exchange_code(code, attempt)
    assert len(issuer.requests) == 1


@pytest.mark.asyncio
async def test_browser_valid_denial_closes_listener_without_exchange(
    issuer: Issuer, caplog: pytest.LogCaptureFixture
) -> None:
    callbacks: list[str] = []

    def browser(url: str) -> bool:
        query = parse_qs(urlsplit(url).query)
        callback = query["redirect_uri"][0]
        callbacks.append(callback)
        with httpx.Client(trust_env=False) as local:
            reply = local.get(
                callback,
                params={
                    "iss": ISSUER,
                    "state": query["state"][0],
                    "error": "access_denied",
                    "error_description": "<script>adversarial-denial</script>",
                },
            )
            assert reply.status_code == 200 and "adversarial-denial" not in reply.text
        return True

    with pytest.raises(OAuthDenied) as denied:
        await OAuthClient(issuer.http(), open_browser=browser).authorize_in_browser(
            issuer.verified(
                redirect_uri="http://127.0.0.1:0/oauth/callback", allow_dynamic_loopback_port=True
            )
        )
    assert "adversarial-denial" not in str(denied.value) + caplog.text
    assert [request.method for request in issuer.requests] == ["GET"]
    with httpx.Client(trust_env=False, timeout=0.2) as local, pytest.raises(httpx.ConnectError):
        await asyncio.to_thread(local.get, callbacks[0])


@pytest.mark.asyncio
async def test_incompatible_issuer_never_opens_browser(issuer: Issuer) -> None:
    issuer.metadata["authorization_response_iss_parameter_supported"] = False
    calls: list[str] = []

    def browser(url: str) -> bool:
        calls.append(url)
        return True

    with pytest.raises(OAuthError):
        await OAuthClient(issuer.http(), open_browser=browser).authorize_in_browser(
            issuer.verified()
        )
    assert calls == [] and [request.method for request in issuer.requests] == ["GET"]


@pytest.mark.asyncio
async def test_cancellation_during_socket_binding_still_closes_socket(
    issuer: Issuer, monkeypatch: pytest.MonkeyPatch
) -> None:
    bound, release = threading.Event(), threading.Event()
    listeners: list[oauth._CallbackListener] = []
    factory = oauth._CallbackListener

    def bind(config: OAuthClientConfig) -> oauth._CallbackListener:
        instance = factory(config)
        listeners.append(instance)
        bound.set()
        assert release.wait(2)
        return instance

    monkeypatch.setattr(oauth, "_CallbackListener", bind)
    task = asyncio.create_task(
        OAuthClient(issuer.http(), open_browser=lambda url: True).authorize_in_browser(
            issuer.verified(
                redirect_uri="http://127.0.0.1:0/oauth/callback", allow_dynamic_loopback_port=True
            )
        )
    )
    try:
        assert await asyncio.to_thread(bound.wait, 2)
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert listeners[0].server.socket.fileno() == -1
    assert not listeners[0].thread.is_alive()
    assert [request.method for request in issuer.requests] == ["GET"]


@pytest.mark.asyncio
async def test_partial_callback_cannot_hold_listener_past_deadline(
    issuer: Issuer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth, "CALLBACK_TIMEOUT", 0.1)
    peers: list[socket.socket] = []

    def browser(url: str) -> bool:
        query = parse_qs(urlsplit(url).query)
        parsed = urlsplit(query["redirect_uri"][0])
        assert parsed.port is not None
        peer = socket.create_connection(("127.0.0.1", parsed.port), timeout=2)
        peers.append(peer)
        peer.sendall(b"GET /oauth/callback?state=partial HTTP/1.1\r\nHost:")
        return True

    task = asyncio.create_task(
        OAuthClient(issuer.http(), open_browser=browser).authorize_in_browser(
            issuer.verified(
                redirect_uri="http://127.0.0.1:0/oauth/callback", allow_dynamic_loopback_port=True
            )
        )
    )
    try:
        done, _pending = await asyncio.wait({task}, timeout=0.6)
        bounded = task in done
    finally:
        for peer in peers:
            peer.close()
        with pytest.raises(OAuthUnavailable):
            await task
    assert bounded
    assert [request.method for request in issuer.requests] == ["GET"]
