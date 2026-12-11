from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from time import time
from typing import Literal, Self
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import FastAPI, HTTPException
from jwt.utils import base64url_decode, base64url_encode
from starlette.requests import Request

from bhashadesk import auth
from bhashadesk.auth import AccessTokenVerifier, AuthenticationError, require_mcp_principal
from bhashadesk.cimd import MetadataUnavailable, PublicJsonFetcher, json_object
from bhashadesk.errors import AuthorizationError, ConfigurationError
from bhashadesk.metadata import bearer_challenge, protected_resource_metadata
from bhashadesk.models import Principal
from bhashadesk.settings import Settings, validate_server_settings

READ = frozenset({"mcp:read"})
WRITE = frozenset({"mcp:read", "mcp:write"})
PrivateKey = rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey


class IssuerTransport(PublicJsonFetcher):
    def __init__(self, jwks: bytes) -> None:
        super().__init__()
        self.jwks = jwks
        self.calls: list[str] = []
        self.unavailable = False
        self.client_id_override: str | None = None

    async def fetch(self, url: str) -> bytes:
        self.calls.append(url)
        if self.unavailable:
            raise MetadataUnavailable()
        if url.endswith("/jwks"):
            return self.jwks
        return json.dumps(
            {
                "client_id": self.client_id_override or url,
                "redirect_uris": ["http://127.0.0.1:54321/callback"],
                "scope": "mcp:write operator",
                "issuer": "https://attacker.example.test",
            }
        ).encode()


@dataclass
class Issuer:
    settings: Settings
    rsa: rsa.RSAPrivateKey
    ec: ec.EllipticCurvePrivateKey
    transport: IssuerTransport
    verifier: AccessTokenVerifier
    clock: list[float]

    def token(
        self,
        *,
        algorithm: Literal["RS256", "ES256"] = "RS256",
        changes: dict[str, object] | None = None,
        missing: tuple[str, ...] = (),
        headers: dict[str, object] | None = None,
        key: PrivateKey | None = None,
    ) -> str:
        now = int(time())
        claims: dict[str, object] = {
            "iss": self.settings.oauth_issuer,
            "aud": self.settings.oauth_audience,
            "sub": "synthetic-subject",
            "iat": now - 1,
            "exp": now + 300,
            "client_id": "desktop",
            "workspace_id": str(self.settings.oauth_workspace_ids[0]),
            "scope": "mcp:read mcp:write",
        }
        claims.update(changes or {})
        for name in missing:
            claims.pop(name)
        return jwt.encode(
            claims,
            key or (self.rsa if algorithm == "RS256" else self.ec),
            algorithm=algorithm,
            headers={"typ": "at+jwt", "kid": "rsa" if algorithm == "RS256" else "ec"}
            | (headers or {}),
        )


@pytest.fixture(scope="module")
def signing_keys() -> tuple[rsa.RSAPrivateKey, ec.EllipticCurvePrivateKey]:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048), ec.generate_private_key(
        ec.SECP256R1()
    )


@pytest.fixture
def issuer(
    server_settings: Settings,
    signing_keys: tuple[rsa.RSAPrivateKey, ec.EllipticCurvePrivateKey],
) -> Issuer:
    rsa_key, ec_key = signing_keys
    rsa_jwk: object = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(rsa_key.public_key()))
    ec_jwk: object = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(ec_key.public_key()))
    assert isinstance(rsa_jwk, dict) and isinstance(ec_jwk, dict)
    rsa_jwk.update({"kid": "rsa", "alg": "RS256", "use": "sig", "key_ops": ["verify"]})
    ec_jwk.update({"kid": "ec", "alg": "ES256", "use": "sig", "key_ops": ["verify"]})
    settings = server_settings.model_copy(update={"registered_client_ids": ("desktop",)})
    transport = IssuerTransport(json.dumps({"keys": [rsa_jwk, ec_jwk]}).encode())
    clock = [100.0]
    verifier = AccessTokenVerifier(settings, fetcher=transport, clock=lambda: clock[0])
    return Issuer(settings, rsa_key, ec_key, transport, verifier, clock)


@pytest.mark.parametrize("algorithm", ["RS256", "ES256"])
@pytest.mark.asyncio
async def test_valid_rs256_and_es256(issuer: Issuer, algorithm: Literal["RS256", "ES256"]) -> None:
    principal = await issuer.verifier.verify_access_token(issuer.token(algorithm=algorithm), WRITE)
    assert principal == Principal(
        subject="synthetic-subject",
        workspace_id=issuer.settings.oauth_workspace_ids[0],
        client_id="desktop",
        scopes=WRITE,
    )
    assert issuer.transport.calls == [issuer.settings.oauth_jwks_url]


@pytest.mark.parametrize(
    "claim", ["iss", "aud", "exp", "iat", "sub", "client_id", "workspace_id", "scope"]
)
@pytest.mark.asyncio
async def test_required_claims(issuer: Issuer, claim: str) -> None:
    with pytest.raises(AuthenticationError):
        await issuer.verifier.verify_access_token(issuer.token(missing=(claim,)), READ)


@pytest.mark.parametrize(
    "changes",
    [
        {"iss": "https://issuer.example.test/"},
        {"aud": "other-resource"},
        {"aud": ["bhashadesk-resource"]},
        {"exp": int(time()) - 31},
        {"iat": int(time()) + 60},
        {"nbf": int(time()) + 60},
        {"exp": "9999999999"},
        {"exp": True},
        {"exp": None},
        {"exp": float("inf")},
        {"exp": 1.5},
        {"nbf": []},
        {"iat": None},
        {"sub": ""},
        {"sub": " "},
        {"sub": 123},
        {"client_id": ""},
        {"client_id": " desktop"},
        {"client_id": "unregistered"},
        {"workspace_id": str(uuid4())},
        {"workspace_id": "not-a-workspace"},
        {"workspace_id": None},
        {"scope": ["mcp:read"]},
        {"scope": "mcp:read\tmcp:write"},
        {"scope": "mcp:read  mcp:write"},
        {"scope": "mcp:read\noperator"},
    ],
)
@pytest.mark.asyncio
async def test_jwt_negative_matrix(issuer: Issuer, changes: dict[str, object]) -> None:
    with pytest.raises(AuthenticationError):
        await issuer.verifier.verify_access_token(issuer.token(changes=changes), READ)
    assert set(issuer.transport.calls).issubset({issuer.settings.oauth_jwks_url})


@pytest.mark.parametrize(
    "headers",
    [
        {"typ": "JWT"},
        {"typ": "id+jwt"},
        {"kid": ""},
        {"kid": "unknown"},
        {"jku": "https://attacker.example.test/jwks"},
        {"jwk": {"kty": "oct", "k": "abc"}},
        {"x5u": "https://attacker.example.test/cert"},
        {"crit": ["unknown"]},
    ],
)
@pytest.mark.asyncio
async def test_header_purpose_and_key_urls_rejected(
    issuer: Issuer, headers: dict[str, object]
) -> None:
    with pytest.raises(AuthenticationError):
        await issuer.verifier.verify_access_token(issuer.token(headers=headers), READ)
    assert set(issuer.transport.calls).issubset({issuer.settings.oauth_jwks_url})


@pytest.mark.asyncio
async def test_wrong_key_algorithm_confusion_and_unsigned(issuer: Issuer) -> None:
    wrong_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    tokens = [issuer.token(key=wrong_key), issuer.token(algorithm="ES256", headers={"kid": "rsa"})]
    public_der = issuer.rsa.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    valid_claims = json_object(base64url_decode(issuer.token().split(".")[1].encode("ascii")))
    signing_input = b".".join(
        base64url_encode(json.dumps(value).encode())
        for value in ({"alg": "HS256", "typ": "at+jwt", "kid": "rsa"}, valid_claims)
    )
    confused_token = (
        signing_input
        + b"."
        + base64url_encode(hmac.new(public_der, signing_input, hashlib.sha256).digest())
    )
    tokens += [
        confused_token.decode("ascii"),
        jwt.encode(valid_claims, "", algorithm="none", headers={"typ": "at+jwt", "kid": "rsa"}),
        "opaque-operator-session",
        "a.b.c",
        "x" * 16_385,
    ]
    for token in tokens:
        with pytest.raises(AuthenticationError):
            await issuer.verifier.verify_access_token(token, READ)


@pytest.mark.asyncio
async def test_unknown_or_expired_jwks_fails_closed(issuer: Issuer) -> None:
    token = issuer.token()
    await issuer.verifier.verify_access_token(token, READ)
    assert len(issuer.transport.calls) == 1
    unknown = issuer.token(headers={"kid": "unknown"})
    for _ in range(3):
        with pytest.raises(AuthenticationError):
            await issuer.verifier.verify_access_token(unknown, READ)
    assert len(issuer.transport.calls) == 2
    issuer.clock[0] += 300
    issuer.transport.unavailable = True
    with pytest.raises(MetadataUnavailable):
        await issuer.verifier.verify_access_token(token, READ)
    assert len(issuer.transport.calls) == 3
    issuer.transport.unavailable = False
    await issuer.verifier.verify_access_token(token, READ)
    assert len(issuer.transport.calls) == 4


@pytest.mark.parametrize(
    "mutation",
    ["duplicate", "encryption", "wrong_alg", "sign_only", "empty", "wrong_curve", "weak_rsa"],
)
@pytest.mark.asyncio
async def test_invalid_jwks_never_authenticates(issuer: Issuer, mutation: str) -> None:
    body: object = json.loads(issuer.transport.jwks)
    assert isinstance(body, dict) and isinstance(body["keys"], list)
    keys = body["keys"]
    if mutation == "duplicate":
        keys.append(keys[0])
    elif mutation == "encryption":
        keys[0]["use"] = "enc"
    elif mutation == "wrong_alg":
        keys[0]["alg"] = "HS256"
    elif mutation == "sign_only":
        keys[0]["key_ops"] = ["sign"]
    elif mutation == "empty":
        keys.clear()
    elif mutation == "wrong_curve":
        keys[1]["crv"] = "P-384"
    else:
        weak = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        value: object = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(weak.public_key()))
        assert isinstance(value, dict)
        keys[0] = value | {"kid": "rsa"}
    issuer.transport.jwks = json.dumps(body).encode()
    with pytest.raises(AuthenticationError):
        await issuer.verifier.verify_access_token(issuer.token(), READ)


@pytest.mark.asyncio
async def test_cimd_cannot_grant_identity_or_scope(issuer: Issuer) -> None:
    client_id = "https://client.example.test/metadata.json"
    invalid_signature = issuer.token(
        changes={"client_id": client_id},
        key=rsa.generate_private_key(public_exponent=65537, key_size=2048),
    )
    with pytest.raises(AuthenticationError):
        await issuer.verifier.verify_access_token(invalid_signature, READ)
    assert client_id not in issuer.transport.calls
    read_only = issuer.token(changes={"client_id": client_id, "scope": "mcp:read"})
    with pytest.raises(AuthorizationError):
        await issuer.verifier.verify_access_token(read_only, WRITE)
    assert client_id not in issuer.transport.calls
    principal = await issuer.verifier.verify_access_token(read_only, READ)
    assert (
        principal.scopes == READ
        and principal.workspace_id == issuer.settings.oauth_workspace_ids[0]
    )
    issuer.transport.client_id_override = "https://other.example.test/client"
    fresh = AccessTokenVerifier(issuer.settings, fetcher=issuer.transport)
    with pytest.raises(AuthenticationError):
        await fresh.verify_access_token(read_only, READ)


def request_for(
    verifier: AccessTokenVerifier,
    *,
    peer: str = "127.0.0.1",
    host: str = "backend.example.test",
    origin: str | None = "https://console.example.test",
    token: str | None = None,
    extra: tuple[tuple[bytes, bytes], ...] = (),
) -> Request:
    app = FastAPI()
    app.state.auth = verifier
    headers = [(b"host", host.encode())]
    if origin is not None:
        headers.append((b"origin", origin.encode()))
    if token is not None:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    return Request(
        {
            "type": "http",
            "app": app,
            "method": "POST",
            "scheme": "https",
            "path": "/mcp",
            "query_string": b"",
            "headers": headers + list(extra),
            "client": (peer, 1234),
            "server": (host, 443),
        }
    )


@pytest.mark.asyncio
async def test_resource_metadata_and_challenge_and_forbidden_scope(issuer: Issuer) -> None:
    metadata = protected_resource_metadata(issuer.settings)
    assert metadata.model_dump(mode="json") == {
        "resource": "https://backend.example.test/mcp",
        "authorization_servers": ["https://issuer.example.test"],
        "scopes_supported": ["mcp:read", "mcp:write"],
        "bearer_methods_supported": ["header"],
    }
    with pytest.raises(HTTPException) as caught:
        await require_mcp_principal(request_for(issuer.verifier), READ)
    assert caught.value.status_code == 401
    assert caught.value.headers == {
        "WWW-Authenticate": 'Bearer resource_metadata="https://backend.example.test/.well-known/oauth-protected-resource/mcp"'
    }
    token = issuer.token(changes={"scope": "mcp:read"})
    with pytest.raises(HTTPException) as caught:
        await require_mcp_principal(request_for(issuer.verifier, token=token), WRITE)
    assert caught.value.status_code == 403
    principal = await require_mcp_principal(
        request_for(issuer.verifier, origin=None, token=token), READ
    )
    assert principal.scopes == READ
    with pytest.raises(ConfigurationError):
        protected_resource_metadata(Settings())
    nested = issuer.settings.model_copy(
        update={"public_base_url": "https://backend.example.test/service"}
    )
    assert bearer_challenge(nested).endswith('/.well-known/oauth-protected-resource/service/mcp"')


@pytest.mark.parametrize(
    "extra",
    [
        ((b"authorization", b"Bearer second"),),
        ((b"host", b"backend.example.test"),),
        ((b"origin", b"https://console.example.test"),),
    ],
)
@pytest.mark.asyncio
async def test_ambiguous_request_headers_rejected(
    issuer: Issuer, extra: tuple[tuple[bytes, bytes], ...]
) -> None:
    with pytest.raises(HTTPException) as caught:
        await require_mcp_principal(
            request_for(issuer.verifier, token=issuer.token(), extra=extra), READ
        )
    assert caught.value.status_code in (401, 403)


def dev_verifier(issuer: Issuer) -> AccessTokenVerifier:
    settings = issuer.settings.model_copy(
        update={
            "auth_mode": "dev_bypass",
            "env": "development",
            "bind_host": "127.0.0.1",
            "public_base_url": "http://localhost:8000",
            "allowed_hosts": ("localhost",),
            "allowed_origins": ("http://localhost:5173",),
        }
    )
    return AccessTokenVerifier(settings, fetcher=issuer.transport)


@pytest.mark.asyncio
async def test_dev_bypass_requires_actual_loopback(issuer: Issuer) -> None:
    verifier = dev_verifier(issuer)
    good = request_for(verifier, host="localhost:8000", origin="http://localhost:5173")
    assert (await require_mcp_principal(good, WRITE)).subject == "local-development"
    bad_requests = [
        request_for(
            verifier,
            peer="198.51.100.1",
            host="localhost:8000",
            origin="http://localhost:5173",
            extra=((b"x-forwarded-for", b"127.0.0.1"),),
        ),
        request_for(
            verifier,
            host="tunnel.example.test",
            origin="http://localhost:5173",
            extra=((b"x-forwarded-host", b"localhost:8000"),),
        ),
        request_for(verifier, host="localhost:8000", origin="https://evil.example.test"),
        request_for(verifier, host="localhost:8000", origin=None),
        request_for(
            verifier,
            host="localhost:8000",
            origin="http://localhost:5173",
            extra=((b"forwarded", b"for=127.0.0.1"),),
        ),
        request_for(
            verifier,
            host="localhost:8000",
            origin="http://localhost:5173",
            extra=((b"x-real-ip", b"127.0.0.1"),),
        ),
    ]
    for request in bad_requests:
        with pytest.raises(HTTPException) as caught:
            await require_mcp_principal(request, READ)
        assert caught.value.status_code == 403
    assert issuer.transport.calls == []


@pytest.mark.parametrize(
    "changes",
    [
        {"env": "production"},
        {"bind_host": "0.0.0.0"},
        {"oauth_workspace_ids": (uuid4(), uuid4())},
    ],
)
@pytest.mark.asyncio
async def test_runtime_bypass_rechecks_settings(issuer: Issuer, changes: dict[str, object]) -> None:
    verifier = dev_verifier(issuer)
    invalid = AccessTokenVerifier(verifier.settings.model_copy(update=changes))
    with pytest.raises(HTTPException) as caught:
        await require_mcp_principal(
            request_for(invalid, host="localhost:8000", origin="http://localhost:5173"), READ
        )
    assert caught.value.status_code == 403


def test_failed_strict_startup_and_no_permissive_default(issuer: Issuer) -> None:
    for field in ("oauth_issuer", "oauth_audience", "oauth_jwks_url", "otp_key_file"):
        with pytest.raises(ConfigurationError):
            validate_server_settings(issuer.settings.model_copy(update={field: None}))
    validate_server_settings(issuer.settings)


@pytest.mark.asyncio
async def test_module_entrypoint_uses_configured_verifier(
    issuer: Issuer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(auth, "load_settings", lambda: issuer.settings)
    monkeypatch.setattr(auth, "_configured_verifier", lambda settings: issuer.verifier)
    assert (await auth.verify_access_token(issuer.token(), READ)).client_id == "desktop"


@pytest.mark.asyncio
async def test_auth_errors_never_log_tokens(
    issuer: Issuer, caplog: pytest.LogCaptureFixture
) -> None:
    token = issuer.token(
        changes={"sub": "sensitive-subject", "client_id": "https://client.example.test/private"},
        headers={"typ": "JWT"},
    )
    with pytest.raises(AuthenticationError) as caught:
        await issuer.verifier.verify_access_token(token, READ)
    assert token not in caplog.text and "sensitive-subject" not in str(caught.value)
    assert issuer.transport.calls == []


@pytest.mark.asyncio
async def test_signing_key_rotation_refreshes_once(issuer: Issuer) -> None:
    await issuer.verifier.verify_access_token(issuer.token(), READ)
    body = json_object(issuer.transport.jwks)
    keys: object = body["keys"]
    assert isinstance(keys, list) and isinstance(keys[0], dict)
    keys[0]["kid"] = "rotated"
    issuer.transport.jwks = json.dumps(body).encode()
    token = issuer.token(headers={"kid": "rotated"})
    await issuer.verifier.verify_access_token(token, READ)
    await issuer.verifier.verify_access_token(token, READ)
    assert len(issuer.transport.calls) == 2


@pytest.mark.parametrize(
    ("changes", "allowed"),
    [
        ({"exp": 1_800_000_000 - 29, "iat": 1_800_000_000 - 300}, True),
        ({"exp": 1_800_000_000 - 31, "iat": 1_800_000_000 - 300}, False),
        ({"iat": 1_800_000_000 + 29, "exp": 1_800_000_000 + 300}, True),
        ({"iat": 1_800_000_000 + 31, "exp": 1_800_000_000 + 300}, False),
        ({"iat": 1_800_000_000 - 1, "nbf": 1_800_000_000 + 29, "exp": 1_800_000_000 + 300}, True),
        ({"iat": 1_800_000_000 - 1, "nbf": 1_800_000_000 + 31, "exp": 1_800_000_000 + 300}, False),
    ],
)
@pytest.mark.asyncio
async def test_clock_skew_is_bounded_to_thirty_seconds(
    issuer: Issuer,
    changes: dict[str, object],
    allowed: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return cls.fromtimestamp(1_800_000_000, tz or UTC)

    monkeypatch.setattr(jwt.api_jwt, "datetime", FrozenClock)
    if allowed:
        await issuer.verifier.verify_access_token(issuer.token(changes=changes), READ)
    else:
        with pytest.raises(AuthenticationError):
            await issuer.verifier.verify_access_token(issuer.token(changes=changes), READ)


@pytest.mark.asyncio
async def test_opaque_uri_id_is_registered_and_jwt_operator_claim_grants_no_operator_class(
    issuer: Issuer,
) -> None:
    settings = issuer.settings.model_copy(
        update={"registered_client_ids": ("urn:synthetic:desktop",)}
    )
    verifier = AccessTokenVerifier(settings, fetcher=issuer.transport)
    principal = await verifier.verify_access_token(
        issuer.token(
            changes={
                "client_id": "urn:synthetic:desktop",
                "operator": True,
            }
        ),
        READ,
    )
    assert type(principal) is Principal
    assert issuer.transport.calls == [issuer.settings.oauth_jwks_url]


@pytest.mark.asyncio
async def test_unsigned_workspace_header_cannot_override_token(issuer: Issuer) -> None:
    invalid = issuer.token(changes={"workspace_id": str(uuid4())})
    request = request_for(
        issuer.verifier,
        token=invalid,
        extra=((b"x-workspace-id", str(issuer.settings.oauth_workspace_ids[0]).encode()),),
    )
    with pytest.raises(HTTPException) as caught:
        await require_mcp_principal(request, READ)
    assert caught.value.status_code == 401


@pytest.mark.parametrize(
    "client_id", ["https://[", "HTTPS://client.example.test/meta", "http://127.0.0.1/meta"]
)
@pytest.mark.asyncio
async def test_malformed_signed_url_client_ids_fail_safely(issuer: Issuer, client_id: str) -> None:
    # Exercise the real screening layer before the injected HTTP transport.
    verifier = AccessTokenVerifier(issuer.settings, fetcher=issuer.transport)
    with pytest.raises(AuthenticationError):
        await verifier.verify_access_token(issuer.token(changes={"client_id": client_id}), READ)
    assert issuer.transport.calls == [issuer.settings.oauth_jwks_url]


@pytest.mark.asyncio
async def test_duplicate_signed_claims_and_headers_rejected(issuer: Issuer) -> None:
    for header, payload in (
        (b'{"alg":"RS256","typ":"at+jwt","kid":"rsa","kid":"ec"}', b'{"sub":"synthetic"}'),
        (b'{"alg":"RS256","typ":"at+jwt","kid":"rsa"}', b'{"iss":"a","iss":"b"}'),
    ):
        signing_input = base64url_encode(header) + b"." + base64url_encode(payload)
        algorithm = jwt.algorithms.RSAAlgorithm(jwt.algorithms.RSAAlgorithm.SHA256)
        signature = algorithm.sign(signing_input, issuer.rsa)
        token = (signing_input + b"." + base64url_encode(signature)).decode()
        with pytest.raises(AuthenticationError):
            await issuer.verifier.verify_access_token(token, READ)
    assert issuer.transport.calls == []
