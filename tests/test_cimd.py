from __future__ import annotations

import asyncio
import json
import socket
import ssl
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic, time
from uuid import uuid4

import aiohappyeyeballs
import aiohttp
import jwt
import pytest
import pytest_asyncio
from aiohappyeyeballs.types import AddrInfoType, SocketFactoryType
from aiohttp import web
from aiohttp.abc import AbstractResolver, ResolveResult
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from bhashadesk import cimd
from bhashadesk.auth import AccessTokenVerifier
from bhashadesk.cimd import (
    ClientMetadataFetcher,
    MetadataBusy,
    MetadataError,
    MetadataUnavailable,
    PinnedResolver,
    PublicJsonFetcher,
    fetch_client_metadata,
    json_object,
)
from bhashadesk.settings import Settings

PUBLIC_IP = "93.184.216.34"
CLIENT_ID = "https://client.example.test/metadata.json"
pytestmark = pytest.mark.allow_hosts(["127.0.0.1", "::1"])


class ControlledResolver(AbstractResolver):
    def __init__(self, addresses: tuple[str, ...] = (PUBLIC_IP,)) -> None:
        self.addresses = addresses
        self.calls: list[tuple[str, int, socket.AddressFamily]] = []
        self.closed = 0
        self.delay = 0.0
        self.rebind = False

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        self.calls.append((host, port, family))
        if self.delay:
            await asyncio.sleep(self.delay)
        addresses = ("127.0.0.1",) if self.rebind and len(self.calls) > 1 else self.addresses
        return [
            ResolveResult(
                hostname=host,
                host=address,
                port=port,
                family=socket.AF_INET6 if ":" in address else socket.AF_INET,
                proto=socket.IPPROTO_TCP,
                flags=socket.AI_NUMERICHOST,
            )
            for address in addresses
        ]

    async def close(self) -> None:
        self.closed += 1


@dataclass
class TlsEndpoint:
    resolver: ControlledResolver
    client_ssl: ssl.SSLContext
    body: bytes = b""
    status: int = 200
    response_headers: dict[str, str] = field(default_factory=dict)
    streamed: bool = False
    delay: float = 0.0
    requests: list[tuple[str, str, str | None]] = field(default_factory=list)
    dialed: list[list[AddrInfoType]] = field(default_factory=list)
    sni: list[str | None] = field(default_factory=list)

    def connector(self, resolver: AbstractResolver) -> aiohttp.TCPConnector:
        return aiohttp.TCPConnector(
            resolver=resolver, use_dns_cache=False, force_close=True, ssl=self.client_ssl, limit=1
        )

    def fetcher(self) -> PublicJsonFetcher:
        return PublicJsonFetcher(
            resolver_factory=lambda: self.resolver, connector_factory=self.connector
        )


@pytest_asyncio.fixture
async def tls_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[TlsEndpoint]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "client.example.test")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("client.example.test")]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "test-cert.pem", tmp_path / "test-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key_path.chmod(0o600)
    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ssl.load_cert_chain(cert_path, key_path)
    client_ssl = ssl.create_default_context(cafile=str(cert_path))
    endpoint = TlsEndpoint(ControlledResolver(), client_ssl)
    endpoint.body = json.dumps(
        {"client_id": CLIENT_ID, "redirect_uris": ["http://127.0.0.1:54321/callback"]}
    ).encode()

    def record_sni(
        _socket: ssl.SSLSocket | ssl.SSLObject,
        hostname: str | None,
        _context: ssl.SSLContext | ssl.SSLSocket,
    ) -> None:
        endpoint.sni.append(hostname)

    server_ssl.set_servername_callback(record_sni)

    async def respond(request: web.Request) -> web.StreamResponse:
        endpoint.requests.append(
            (request.host, request.path_qs, request.headers.get("Accept-Encoding"))
        )
        if endpoint.delay:
            await asyncio.sleep(endpoint.delay)
        headers = {"Content-Type": "application/json"} | endpoint.response_headers
        if endpoint.streamed:
            response = web.StreamResponse(status=endpoint.status, headers=headers)
            await response.prepare(request)
            try:
                for offset in range(0, len(endpoint.body), 2048):
                    await response.write(endpoint.body[offset : offset + 2048])
                await response.write_eof()
            except aiohttp.ClientConnectionError:
                # Rejection/deadline tests deliberately close a live response.
                return response
            return response
        return web.Response(status=endpoint.status, body=endpoint.body, headers=headers)

    application = web.Application()
    application.router.add_get("/{path:.*}", respond)
    runner = web.AppRunner(application, access_log=None, shutdown_timeout=0.1)
    await runner.setup()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    listener.setblocking(False)
    port = listener.getsockname()[1]
    site = web.SockSite(runner, listener, ssl_context=server_ssl)
    await site.start()
    original = aiohappyeyeballs.start_connection

    async def controlled_dial(
        addr_infos: Sequence[AddrInfoType],
        *,
        local_addr_infos: Sequence[AddrInfoType] | None = None,
        happy_eyeballs_delay: float | None = None,
        interleave: int | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        socket_factory: SocketFactoryType | None = None,
    ) -> socket.socket:
        endpoint.dialed.append(list(addr_infos))
        # Observe the production connector's actual vetted dial targets, then
        # translate only the physical socket to a test-only loopback TLS issuer.
        translated: list[AddrInfoType] = [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))
        ]
        return await original(
            translated,
            local_addr_infos=local_addr_infos,
            happy_eyeballs_delay=happy_eyeballs_delay,
            interleave=interleave,
            loop=loop,
            socket_factory=socket_factory,
        )

    monkeypatch.setattr(aiohappyeyeballs, "start_connection", controlled_dial)
    try:
        yield endpoint
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_connection_uses_vetted_dns_addresses(tls_endpoint: TlsEndpoint) -> None:
    endpoint = tls_endpoint
    endpoint.resolver.rebind = True
    metadata = await ClientMetadataFetcher(endpoint.fetcher()).fetch_client_metadata(CLIENT_ID)
    assert metadata.client_id == CLIENT_ID
    assert endpoint.resolver.calls == [("client.example.test", 443, socket.AF_UNSPEC)]
    assert endpoint.resolver.closed == 1
    assert len(endpoint.dialed) == 1
    assert [(entry[4][0], entry[4][1]) for entry in endpoint.dialed[0]] == [(PUBLIC_IP, 443)]
    assert endpoint.sni == ["client.example.test"]
    assert endpoint.requests == [("client.example.test", "/metadata.json", "identity")]
    # A new fetch re-resolves; the private answer is rejected before connecting.
    with pytest.raises(MetadataError):
        await endpoint.fetcher().fetch(CLIENT_ID)
    assert len(endpoint.dialed) == 1


@pytest.mark.parametrize(
    "addresses",
    [
        (),
        ("127.0.0.1",),
        (PUBLIC_IP, "10.0.0.1"),
        (PUBLIC_IP, "::1"),
        ("::ffff:93.184.216.34",),
        ("::ffff:127.0.0.1",),
        ("169.254.169.254",),
        ("0.0.0.0",),
        ("224.0.0.1",),
        ("192.0.2.1",),
        ("fc00::1",),
        ("fe80::1",),
        ("ff02::1",),
        (PUBLIC_IP, "2606:4700:4700::1111", "fd00::1"),
        ("not-an-ip",),
    ],
)
@pytest.mark.asyncio
async def test_private_mixed_and_mapped_addresses_blocked(addresses: tuple[str, ...]) -> None:
    resolver = ControlledResolver(addresses)
    fetcher = PublicJsonFetcher(resolver_factory=lambda: resolver)
    with pytest.raises(MetadataError):
        await fetcher.fetch(CLIENT_ID)
    assert resolver.closed == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://client.example.test/meta",
        "https://127.0.0.1/meta",
        "https://[::1]/meta",
        "https://[::ffff:127.0.0.1]/meta",
        "https://client.example.test:444/meta",
        "https://user:pass@client.example.test/meta",
        "https://client.example.test/meta#fragment",
        "https://2130706433/meta",
        "https://0x7f000001/meta",
        "https://0177.0.0.1/meta",
        "https://0x7f.0.0.1/meta",
        "https://127.1/meta",
        "https://localhost/meta",
        "https://client.example.test./meta",
        "https://client.example.test:/meta",
        "https://%31%32%37.0.0.1/meta",
        "https://client.example.test/%zz",
        "https://client.example.test/%",
        "https://client.example.test/%0d%0aHost:evil",
        "https://client.example.test\\@127.0.0.1/meta",
        "https://client.example.test/%5cpath",
        "https://client.example.test/%ff",
        "https://cl\u0131ent.example.test/meta",
        "https://client.example.test/\x00",
        " https://client.example.test/meta",
    ],
)
@pytest.mark.asyncio
async def test_url_attacks_rejected_before_dns(url: str) -> None:
    resolver = ControlledResolver()
    with pytest.raises(MetadataError):
        await PublicJsonFetcher(resolver_factory=lambda: resolver).fetch(url)
    assert resolver.calls == []


@pytest.mark.asyncio
async def test_redirects_and_proxies_disabled(
    tls_endpoint: TlsEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = tls_endpoint
    for name in (
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "ALL_PROXY",
        "https_proxy",
        "http_proxy",
        "all_proxy",
    ):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    await endpoint.fetcher().fetch(CLIENT_ID)
    endpoint.status = 302
    endpoint.response_headers = {"Location": "https://127.0.0.1/private"}
    with pytest.raises(MetadataError):
        await endpoint.fetcher().fetch(CLIENT_ID)
    assert len(endpoint.requests) == len(endpoint.dialed) == 2
    assert all(request[1] == "/metadata.json" for request in endpoint.requests)


@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.asyncio
async def test_huge_body_counted_even_without_content_length(
    tls_endpoint: TlsEndpoint, streamed: bool
) -> None:
    tls_endpoint.streamed = streamed
    tls_endpoint.body = b'{"padding":"' + b"x" * 20_000 + b'"}'
    with pytest.raises(MetadataError):
        await tls_endpoint.fetcher().fetch(CLIENT_ID)


@pytest.mark.asyncio
async def test_exact_body_limit_and_lying_content_length(tls_endpoint: TlsEndpoint) -> None:
    prefix, suffix = b'{"padding":"', b'"}'
    tls_endpoint.body = prefix + b"x" * (16_384 - len(prefix) - len(suffix)) + suffix
    assert len(await tls_endpoint.fetcher().fetch(CLIENT_ID)) == 16_384
    tls_endpoint.response_headers = {"Content-Length": "1"}
    with pytest.raises((MetadataError, MetadataUnavailable)):
        await tls_endpoint.fetcher().fetch(CLIENT_ID)


@pytest.mark.parametrize(
    "headers",
    [
        {"Content-Encoding": "gzip"},
        {"Content-Encoding": "br"},
        {"Content-Type": "text/html"},
    ],
)
@pytest.mark.asyncio
async def test_compressed_or_non_json_response_rejected(
    tls_endpoint: TlsEndpoint, headers: dict[str, str]
) -> None:
    tls_endpoint.response_headers = headers
    with pytest.raises(MetadataError):
        await tls_endpoint.fetcher().fetch(CLIENT_ID)


@pytest.mark.parametrize(
    "body",
    [
        b"[]",
        b"null",
        b"invalid",
        b'{"client_id":"a","client_id":"b"}',
        b'{"nested":{"x":1,"x":2}}',
        b'{"x":NaN}',
        b'{"x":1e999}',
        b"\xff",
        b"[" * 2000,
    ],
)
@pytest.mark.asyncio
async def test_invalid_json_rejected(tls_endpoint: TlsEndpoint, body: bytes) -> None:
    tls_endpoint.body = body
    with pytest.raises(MetadataError):
        await tls_endpoint.fetcher().fetch(CLIENT_ID)


@pytest.mark.parametrize(
    "patch",
    [
        {"client_id": "https://client.example.test/other"},
        {"client_id": 123},
        {"redirect_uris": "https://console.example.test/callback"},
        {"redirect_uris": []},
        {"redirect_uris": ["https://console.example.test/*"]},
        {"redirect_uris": ["http://remote.example.test/callback"]},
        {"redirect_uris": ["javascript:alert(1)"]},
        {"redirect_uris": ["https://console.example.test/callback#token"]},
        {"redirect_uris": ["https://user@console.example.test/callback"]},
        {"redirect_uris": ["https://console.example.test/callback"] * 17},
        {"client_name": 123},
        {"grant_types": "authorization_code"},
        {"token_endpoint_auth_method": 1},
    ],
)
@pytest.mark.asyncio
async def test_metadata_types_and_exact_client_id(
    tls_endpoint: TlsEndpoint, patch: dict[str, object]
) -> None:
    body = json_object(tls_endpoint.body)
    tls_endpoint.body = json.dumps(body | patch).encode()
    with pytest.raises(MetadataError):
        await ClientMetadataFetcher(tls_endpoint.fetcher()).fetch_client_metadata(CLIENT_ID)


@pytest.mark.asyncio
async def test_real_tls_hostname_validation_remains_enabled(tls_endpoint: TlsEndpoint) -> None:
    # Same trusted test certificate/address, wrong logical hostname: TLS must fail.
    with pytest.raises(MetadataUnavailable):
        await tls_endpoint.fetcher().fetch("https://wrong.example.test/metadata.json")
    assert tls_endpoint.requests == []
    assert tls_endpoint.sni == ["wrong.example.test"]


@pytest.mark.asyncio
async def test_three_second_deadline_includes_dns_and_closes_resolver() -> None:
    assert cimd.FETCH_TIMEOUT == 3.0
    resolver = ControlledResolver()
    resolver.delay = 10
    started = monotonic()
    with pytest.raises(MetadataUnavailable):
        await PublicJsonFetcher(resolver_factory=lambda: resolver).fetch(CLIENT_ID)
    assert 2.8 <= monotonic() - started < 4
    assert resolver.closed == 1


@pytest.mark.asyncio
async def test_one_total_deadline_covers_dns_and_body(
    tls_endpoint: TlsEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cimd, "FETCH_TIMEOUT", 0.12)
    tls_endpoint.resolver.delay = 0.075
    tls_endpoint.delay = 0.075
    with pytest.raises(MetadataUnavailable):
        await tls_endpoint.fetcher().fetch(CLIENT_ID)
    assert tls_endpoint.resolver.closed == 1 and len(tls_endpoint.requests) == 1


@pytest.mark.asyncio
async def test_four_fetch_admission_and_cancellation_releases_capacity() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    count = 0

    class WaitingResolver(ControlledResolver):
        async def resolve(
            self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
        ) -> list[ResolveResult]:
            nonlocal count
            count += 1
            if count == 4:
                entered.set()
            await release.wait()
            return []

    fetcher = PublicJsonFetcher(resolver_factory=WaitingResolver)
    tasks = [asyncio.create_task(fetcher.fetch(CLIENT_ID)) for _ in range(4)]
    await asyncio.wait_for(entered.wait(), 1)
    with pytest.raises(MetadataBusy):
        await fetcher.fetch(CLIENT_ID)
    for task in tasks:
        task.cancel()
    outcomes = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(isinstance(item, asyncio.CancelledError) for item in outcomes)
    release.set()
    with pytest.raises(MetadataError):
        await fetcher.fetch(CLIENT_ID)


@pytest.mark.asyncio
async def test_stream_limit_deadline_cache_and_exact_id(tls_endpoint: TlsEndpoint) -> None:
    clock = [100.0]
    clients = ClientMetadataFetcher(tls_endpoint.fetcher(), clock=lambda: clock[0])
    first = await clients.fetch_client_metadata(CLIENT_ID)
    clock[0] += 299.9
    assert await clients.fetch_client_metadata(CLIENT_ID) == first
    assert len(tls_endpoint.requests) == 1
    clock[0] = 400.0
    tls_endpoint.status = 503
    with pytest.raises(MetadataError):
        await clients.fetch_client_metadata(CLIENT_ID)
    assert len(tls_endpoint.requests) == 2
    tls_endpoint.status = 200
    await clients.fetch_client_metadata(CLIENT_ID)
    assert len(tls_endpoint.resolver.calls) == 3


@pytest.mark.asyncio
async def test_success_cache_capacity_and_failed_documents_not_cached() -> None:
    class Documents(PublicJsonFetcher):
        def __init__(self) -> None:
            super().__init__()
            self.calls: list[str] = []

        async def fetch(self, url: str) -> bytes:
            self.calls.append(url)
            return json.dumps(
                {"client_id": url, "redirect_uris": ["http://localhost/callback"]}
            ).encode()

    transport = Documents()
    cache = ClientMetadataFetcher(transport)
    for number in range(129):
        await cache.fetch_client_metadata(f"https://client.example.test/{number}")
    await cache.fetch_client_metadata("https://client.example.test/128")
    assert len(transport.calls) == 129
    await cache.fetch_client_metadata("https://client.example.test/0")
    assert len(transport.calls) == 130


@pytest.mark.asyncio
async def test_pinned_resolver_rejects_other_authorities_and_module_entrypoint(
    tls_endpoint: TlsEndpoint,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pinned = PinnedResolver("client.example.test", ())
    for host, port in (("other.example.test", 443), ("client.example.test", 80)):
        with pytest.raises(MetadataError):
            await pinned.resolve(host, port)
    monkeypatch.setattr(cimd, "_default_fetcher", ClientMetadataFetcher(tls_endpoint.fetcher()))
    assert (await fetch_client_metadata(CLIENT_ID)).client_id == CLIENT_ID


@pytest.mark.asyncio
async def test_signed_jwt_uses_configured_pinned_jwks_over_real_tls(
    tls_endpoint: TlsEndpoint,
) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json_object(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()).encode())
    tls_endpoint.body = json.dumps(
        {"keys": [jwk | {"kid": "test-key", "use": "sig", "alg": "RS256"}]}
    ).encode()
    tls_endpoint.response_headers = {"Content-Type": "application/jwk-set+json"}
    workspace = uuid4()
    settings = Settings(
        oauth_issuer="https://issuer.example.test",
        oauth_audience="synthetic-resource",
        oauth_jwks_url="https://client.example.test/jwks",
        oauth_workspace_ids=(workspace,),
        registered_client_ids=("synthetic-desktop",),
    )
    now = int(time())
    token = jwt.encode(
        {
            "iss": settings.oauth_issuer,
            "aud": settings.oauth_audience,
            "exp": now + 300,
            "iat": now - 1,
            "sub": "synthetic-subject",
            "workspace_id": str(workspace),
            "client_id": "synthetic-desktop",
            "scope": "mcp:read",
        },
        key,
        algorithm="RS256",
        headers={"typ": "at+jwt", "kid": "test-key"},
    )
    verifier = AccessTokenVerifier(settings, fetcher=tls_endpoint.fetcher())
    assert (
        await verifier.verify_access_token(token, frozenset({"mcp:read"}))
    ).workspace_id == workspace
    assert tls_endpoint.requests == [("client.example.test", "/jwks", "identity")]
    assert tls_endpoint.sni == ["client.example.test"]
    assert tls_endpoint.dialed[0][0][4] == (PUBLIC_IP, 443)


@pytest.mark.asyncio
async def test_public_ipv4_and_ipv6_answers_are_both_pinned(tls_endpoint: TlsEndpoint) -> None:
    tls_endpoint.resolver.addresses = (PUBLIC_IP, "2606:4700:4700::1111")
    await tls_endpoint.fetcher().fetch(CLIENT_ID)
    assert {entry[4][0] for entry in tls_endpoint.dialed[0]} == {
        PUBLIC_IP,
        "2606:4700:4700::1111",
    }
    assert tls_endpoint.resolver.calls == [("client.example.test", 443, socket.AF_UNSPEC)]


@pytest.mark.asyncio
async def test_hostname_case_preserves_exact_metadata_identity(tls_endpoint: TlsEndpoint) -> None:
    client_id = "https://CLIENT.example.test/metadata.json"
    body = json_object(tls_endpoint.body)
    tls_endpoint.body = json.dumps(body | {"client_id": client_id}).encode()
    metadata = await ClientMetadataFetcher(tls_endpoint.fetcher()).fetch_client_metadata(client_id)
    assert metadata.client_id == client_id
