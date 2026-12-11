"""Opaque operator credentials and durable limits; never OAuth token authentication."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import secrets
import sqlite3
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime
from time import time
from uuid import UUID, uuid4

from pydantic import SecretStr

from bhashadesk.errors import (
    AuthorizationError,
    ConfigurationError,
    DependencyError,
    DomainError,
    ValidationError,
)
from bhashadesk.models import OperatorPrincipal, OperatorSession
from bhashadesk.settings import Settings, _read_key
from bhashadesk.store import Store, _integer, _text

SCRYPT_N, SCRYPT_R, SCRYPT_P = 131072, 8, 1
LOGIN_WINDOW, LOGIN_LIMIT = 900, 5
GLOBAL_WORKSPACE = UUID(int=0)


def keyed_hash(key: bytes, purpose: str, value: str) -> str:
    return hmac.new(
        key, purpose.encode("ascii") + b"\0" + value.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def key_id(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:16]


def consume_rate(
    connection: sqlite3.Connection,
    workspace: UUID,
    actor: str,
    action: str,
    now: int,
    window: int,
    limit: int,
) -> bool:
    row = connection.execute(
        "SELECT coalesce(sum(count),0) AS used FROM rate_limits WHERE workspace_id=? AND "
        "actor=? AND action=? AND window_start>?",
        (str(workspace), actor, action, now - window),
    ).fetchone()
    if row is None or _integer(row, "used") >= limit:
        return False
    connection.execute(
        "INSERT INTO rate_limits(workspace_id,actor,action,window_start,window_seconds,count) "
        "VALUES (?,?,?,?,?,1) ON CONFLICT(workspace_id,actor,action,window_start) DO UPDATE "
        "SET count=count+1",
        (str(workspace), actor, action, now, window),
    )
    return True


def _rate_used(connection: sqlite3.Connection, actor: str, now: int) -> int:
    row = connection.execute(
        "SELECT coalesce(sum(count),0) AS used FROM rate_limits WHERE workspace_id=? AND "
        "actor=? AND action='operator_login' AND window_start>?",
        (str(GLOBAL_WORKSPACE), actor, now - LOGIN_WINDOW),
    ).fetchone()
    return _integer(row, "used") if row is not None else LOGIN_LIMIT


def _username(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value.strip()).casefold()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", normalized):
        raise ValidationError()
    return normalized


def _password_hash(password: SecretStr, salt: bytes, pepper: bytes) -> bytes:
    material = hmac.new(
        pepper, b"operator-password-v1\0" + password.get_secret_value().encode(), hashlib.sha256
    ).digest()
    try:
        return hashlib.scrypt(
            material,
            salt=salt,
            n=SCRYPT_N,
            r=SCRYPT_R,
            p=SCRYPT_P,
            dklen=32,
            maxmem=256 * 1024 * 1024,
        )
    except (ValueError, MemoryError):
        raise DependencyError() from None


def require_operator(
    connection: sqlite3.Connection,
    operator: OperatorPrincipal,
    now: int,
) -> None:
    if type(operator) is not OperatorPrincipal:
        raise AuthorizationError()
    row = connection.execute(
        "SELECT operators.username FROM operators JOIN operator_sessions AS sessions ON "
        "operators.operator_id=sessions.operator_id AND "
        "operators.workspace_id=sessions.workspace_id WHERE sessions.session_id=? AND "
        "sessions.operator_id=? AND sessions.workspace_id=? AND sessions.revoked_at IS NULL "
        "AND sessions.expires_at>? AND sessions.created_at<=? AND operators.disabled=0",
        (str(operator.session_id), str(operator.operator_id), str(operator.workspace_id), now, now),
    ).fetchone()
    if row is None or not hmac.compare_digest(
        _text(row, "username").encode(), operator.subject.encode()
    ):
        raise AuthorizationError()


class OperatorAuth:
    def __init__(
        self, store: Store, settings: Settings, *, clock: Callable[[], float] = time
    ) -> None:
        self.store, self.settings, self._clock = store, settings, clock

    def _pepper(self) -> bytes:
        if self.settings.operator_pepper_file is None:
            raise ConfigurationError("Configure the operator credential pepper file.")
        return _read_key(self.settings.operator_pepper_file)

    def create_operator(self, username: str, password: SecretStr, workspace_id: UUID) -> UUID:
        username = _username(username)
        if (
            workspace_id not in self.settings.oauth_workspace_ids
            or not 15 <= len(password.get_secret_value()) <= 1024
            or not password.get_secret_value().strip()
        ):
            raise ValidationError()
        pepper, salt = self._pepper(), secrets.token_bytes(16)
        hashed = _password_hash(password, salt, pepper)
        operator_id = uuid4()
        with self.store.transaction() as connection:
            if connection.execute(
                "SELECT 1 FROM operators WHERE username=?", (username,)
            ).fetchone():
                raise DomainError("OPERATOR_EXISTS", "This operator name is already provisioned.")
            connection.execute(
                "INSERT INTO operators(operator_id,workspace_id,username,password_hash,"
                "password_salt,password_kdf,kdf_n,kdf_r,kdf_p,pepper_key_id,created_at) VALUES "
                "(?,?,?,?,?,'scrypt',?,?,?,?,?)",
                (
                    str(operator_id),
                    str(workspace_id),
                    username,
                    hashed,
                    salt,
                    SCRYPT_N,
                    SCRYPT_R,
                    SCRYPT_P,
                    key_id(pepper),
                    int(self._clock()),
                ),
            )
        return operator_id

    def _login(self, username: str, password: SecretStr, peer: str) -> OperatorSession | None:
        pepper = self._pepper()
        try:
            if len(username) > 256:
                raise ValidationError()
            normalized = _username(username)
        except ValidationError:
            normalized = ""
        actors = (
            keyed_hash(pepper, "login-account", normalized),
            keyed_hash(pepper, "login-peer", peer[:256]),
        )
        with self.store.transaction() as connection:
            now = int(self._clock())
            if any(_rate_used(connection, actor, now) >= LOGIN_LIMIT for actor in actors):
                return None
            row = connection.execute(
                "SELECT * FROM operators WHERE username=?", (normalized,)
            ).fetchone()
            salt: object = (
                row["password_salt"]
                if row is not None
                else hmac.digest(pepper, b"dummy-salt", "sha256")[:16]
            )
            expected: object = row["password_hash"] if row is not None else b"\0" * 32
            bounded = password if len(password.get_secret_value()) <= 1024 else SecretStr("")
            candidate = _password_hash(
                bounded, salt if isinstance(salt, bytes) else b"\0" * 16, pepper
            )
            valid = isinstance(expected, bytes) and hmac.compare_digest(expected, candidate)
            if (
                row is None
                or not valid
                or _integer(row, "disabled")
                or _text(row, "pepper_key_id") != key_id(pepper)
                or (_integer(row, "kdf_n"), _integer(row, "kdf_r"), _integer(row, "kdf_p"))
                != (SCRYPT_N, SCRYPT_R, SCRYPT_P)
                or UUID(_text(row, "workspace_id")) not in self.settings.oauth_workspace_ids
                or not 15 <= len(password.get_secret_value()) <= 1024
            ):
                for actor in actors:
                    consume_rate(
                        connection,
                        GLOBAL_WORKSPACE,
                        actor,
                        "operator_login",
                        now,
                        LOGIN_WINDOW,
                        LOGIN_LIMIT,
                    )
                return None
            token, session_id = secrets.token_hex(32), uuid4()
            workspace = UUID(_text(row, "workspace_id"))
            operator_id = UUID(_text(row, "operator_id"))
            connection.execute(
                "INSERT INTO operator_sessions(session_id,workspace_id,operator_id,token_hash,"
                "created_at,expires_at) VALUES (?,?,?,?,?,?)",
                (
                    str(session_id),
                    str(workspace),
                    str(operator_id),
                    keyed_hash(pepper, "operator-session", token),
                    now,
                    now + 1800,
                ),
            )
            return OperatorSession(
                principal=OperatorPrincipal(
                    operator_id=operator_id,
                    workspace_id=workspace,
                    subject=normalized,
                    session_id=session_id,
                ),
                token=SecretStr(token),
                expires_at=datetime.fromtimestamp(now + 1800, UTC),
            )

    async def login(self, username: str, password: SecretStr, peer: str) -> OperatorSession:
        result = await asyncio.to_thread(self._login, username[:257], password, peer)
        if result is None:
            raise DomainError("OPERATOR_LOGIN_FAILED", "Operator login failed.")
        return result

    def _authenticate(self, token: str, revoke: bool = False) -> OperatorPrincipal:
        if not re.fullmatch(r"[0-9a-f]{64}", token):
            raise AuthorizationError()
        pepper = self._pepper()
        digest = keyed_hash(pepper, "operator-session", token)
        with self.store.transaction() as connection:
            now = int(self._clock())
            row = connection.execute(
                "SELECT sessions.*,operators.username FROM operator_sessions AS sessions JOIN "
                "operators ON sessions.operator_id=operators.operator_id AND "
                "sessions.workspace_id=operators.workspace_id WHERE sessions.token_hash=?",
                (digest,),
            ).fetchone()
            if row is None or not hmac.compare_digest(_text(row, "token_hash"), digest):
                raise AuthorizationError()
            principal = OperatorPrincipal(
                operator_id=UUID(_text(row, "operator_id")),
                workspace_id=UUID(_text(row, "workspace_id")),
                subject=_text(row, "username"),
                session_id=UUID(_text(row, "session_id")),
            )
            if principal.workspace_id not in self.settings.oauth_workspace_ids:
                raise AuthorizationError()
            require_operator(connection, principal, now)
            if revoke:
                connection.execute(
                    "UPDATE operator_sessions SET revoked_at=? WHERE session_id=?",
                    (now, str(principal.session_id)),
                )
            return principal

    async def authenticate(self, token: str) -> OperatorPrincipal:
        return await asyncio.to_thread(self._authenticate, token)

    async def logout(self, token: str) -> None:
        await asyncio.to_thread(self._authenticate, token, True)
