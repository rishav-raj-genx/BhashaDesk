from __future__ import annotations

import asyncio
import json
import subprocess
import threading
import wave
from pathlib import Path
from time import time
from typing import Literal

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr, ValidationError
from test_api import ApiRig, api, receipt
from test_auth import IssuerTransport

from bhashadesk import asr
from bhashadesk.asr import (
    AsrService,
    Transcribed,
    TranscriptNeeded,
    parse_voice_intent,
)
from bhashadesk.auth import AccessTokenVerifier
from bhashadesk.cimd import json_object
from bhashadesk.errors import DomainError
from bhashadesk.models import VoiceIntent
from bhashadesk.settings import ProviderMode, Settings

__all__ = ["api"]


def wav(path: Path, seconds: float = 0.1) -> Path:
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b"\0\0" * int(seconds * 16000))
    return path


def online() -> Settings:
    return Settings(
        provider_mode=ProviderMode.FREE_TIER,
        cloud_text_consent=True,
        groq_api_key=SecretStr("synthetic-asr-key"),
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("upload receipt", VoiceIntent.UPLOAD),
        ("रसीद अपलोड करो", VoiceIntent.UPLOAD),
        ("invoice upload karo", VoiceIntent.UPLOAD),
        ("बिल १२३ जांच करें", VoiceIntent.AUDIT),
        ("invoice १२३ check karo", VoiceIntent.AUDIT),
        ("submit invoice १२३", VoiceIntent.SUBMIT),
        ("बिल जमा करें", VoiceIntent.SUBMIT),
        ("pending dikhao", VoiceIntent.SHOW_PENDING),
        ("show pending", VoiceIntent.SHOW_PENDING),
        ("show pending approvals", VoiceIntent.SHOW_PENDING),
        ("लंबित अनुरोध दिखाओ", VoiceIntent.SHOW_PENDING),
        ("  audit\u2003invoice  ", VoiceIntent.AUDIT),
        ("approve invoice", VoiceIntent.UNKNOWN),
        ("reject bill", VoiceIntent.UNKNOWN),
        ("बिल मंजूर करो", VoiceIntent.UNKNOWN),
        ("upload and submit", VoiceIntent.UNKNOWN),
        ("do it", VoiceIntent.UNKNOWN),
        ("do not submit invoice", VoiceIntent.UNKNOWN),
    ],
)
def test_voice_intents(text: str, expected: VoiceIntent) -> None:
    assert parse_voice_intent(text, "hi-IN", "typed") == expected


@pytest.mark.parametrize("text", ["", " ", "x" * 4001, "\ud800", "audit\x00invoice"])
def test_invalid_transcripts(text: str) -> None:
    with pytest.raises((ValidationError, ValueError)):
        parse_voice_intent(text, "en-IN", "typed")


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["offline", "missing_key", "consent_required"])
async def test_audio_gates_no_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    settings = Settings() if reason == "offline" else online()
    if reason == "missing_key":
        settings = settings.model_copy(update={"groq_api_key": None})

    def forbidden(*args: object) -> None:
        pytest.fail("No probe/provider call is permitted")

    monkeypatch.setattr(asr, "probe_audio", forbidden)
    monkeypatch.setattr(asr, "_groq", forbidden)
    path = wav(tmp_path / "input.wav")
    result = await AsrService(settings).transcribe_audio(
        path, "audio/wav", reason != "consent_required"
    )
    assert isinstance(result, TranscriptNeeded) and result.reason == reason
    assert not path.exists()


@pytest.mark.asyncio
async def test_missing_ffprobe_is_typed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError()

    monkeypatch.setattr(asr.subprocess, "Popen", missing)
    path = wav(tmp_path / "missing.wav")
    result = await AsrService(online()).transcribe_audio(path, "audio/wav", True)
    assert isinstance(result, TranscriptNeeded) and result.reason == "missing_ffprobe"
    assert "Type" in result.guidance and "टाइप" in result.guidance
    assert not path.exists()


@pytest.mark.parametrize("seconds", [0, 0.1, 60, 60.01])
def test_real_ffprobe_duration(tmp_path: Path, seconds: float) -> None:
    path = wav(tmp_path / "real.wav", seconds)
    if 0 < seconds <= 60:
        asr.probe_audio(path, "audio/wav")
    else:
        with pytest.raises(DomainError):
            asr.probe_audio(path, "audio/wav")


@pytest.mark.parametrize("kind", ["webm", "ogg"])
def test_real_opus_containers(tmp_path: Path, kind: Literal["webm", "ogg"]) -> None:
    path = tmp_path / ("sample." + kind)
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=16000:cl=mono",
            "-t",
            "0.1",
            "-c:a",
            "libopus",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=5,
    )
    asr.probe_audio(path, "audio/webm" if kind == "webm" else "audio/ogg")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["playlist", "executable", "mismatch", "url", "oversize"])
async def test_arbitrary_urls_and_invalid_audio_never_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    path = tmp_path / "bad.wav"
    if kind == "playlist":
        path.write_bytes(b"#EXTM3U\nhttps://example.test/audio")
    elif kind == "executable":
        path.write_bytes(b"MZ" + b"x" * 50)
    elif kind == "url":
        path = Path("https://example.test/recording.wav")
    elif kind == "oversize":
        path.write_bytes(b"x" * 10_000_001)
    else:
        path.write_bytes(b"OggS" + b"x" * 50)

    def forbidden(*args: object) -> None:
        pytest.fail("Invalid input reached subprocess")

    monkeypatch.setattr(asr, "probe_audio", forbidden)
    with pytest.raises(DomainError):
        await AsrService(online()).transcribe_audio(path, "audio/wav", True)
    assert not path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "rate", "timeout", "failure", "empty"])
async def test_provider_contract_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    class RateError(Exception):
        status_code = 429

    def provider(data: bytes, media: asr.AudioMediaType, settings: Settings) -> str:
        assert data.startswith(b"RIFF") and media == "audio/wav"
        if outcome == "rate":
            raise RateError()
        if outcome == "timeout":
            raise TimeoutError()
        if outcome == "failure":
            raise RuntimeError("never disclose provider internals")
        return "" if outcome == "empty" else "बिल १२३ जांच करें"

    monkeypatch.setattr(asr, "_groq", provider)
    path = wav(tmp_path / "recording.wav")
    result = await AsrService(online()).transcribe_audio(path, "audio/wav", True)
    if outcome == "success":
        assert isinstance(result, Transcribed) and result.text == "बिल १२३ जांच करें"
    else:
        assert isinstance(result, TranscriptNeeded)
        assert (
            result.reason
            == {
                "rate": "rate_limited",
                "timeout": "timeout",
                "failure": "provider_unavailable",
                "empty": "invalid_provider_output",
            }[outcome]
        )
        assert "internals" not in result.model_dump_json()
    assert not path.exists()


@pytest.mark.asyncio
async def test_deadline_slots_cancellation_and_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()

    def blocked(data: bytes, media: asr.AudioMediaType, settings: Settings) -> str:
        entered.set()
        release.wait(5)
        return "audit invoice"

    monkeypatch.setattr(asr, "_groq", blocked)
    service = AsrService(online())
    service.deadline = 0.1
    path = wav(tmp_path / "first.wav")
    first = asyncio.create_task(service.transcribe_audio(path, "audio/wav", True))
    assert await asyncio.to_thread(entered.wait, 3)
    result = await first
    assert isinstance(result, TranscriptNeeded) and result.reason == "timeout"
    second_path = wav(tmp_path / "second.wav")
    second = asyncio.create_task(service.transcribe_audio(second_path, "audio/wav", True))
    try:
        await asyncio.sleep(0)
        busy_path = wav(tmp_path / "busy.wav")
        busy = await service.transcribe_audio(busy_path, "audio/wav", True)
        assert isinstance(busy, TranscriptNeeded) and busy.reason == "busy"
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        assert not path.exists() and not second_path.exists() and not busy_path.exists()
    finally:
        release.set()
        await asyncio.gather(*service._tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_transcript_endpoint_suggestions_and_document_binding(
    api: ApiRig, caplog: pytest.LogCaptureFixture
) -> None:
    response = await api.http.post(
        "/api/v1/voice/transcripts",
        json={
            "text": "invoice १२३ check karo",
            "locale": "hi-IN",
            "source": "vaani",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["intent"] == "AUDIT" and response.json()["confirmation_required"] is True
    assert response.json()["text"] == "invoice १२३ check karo"
    assert "invoice १२३ check karo" not in caplog.text
    for bad in ({"locale": "fr-FR"}, {"source": "operator"}, {"text": "\ud800"}):
        result = await api.http.post(
            "/api/v1/voice/transcripts",
            content=json.dumps(
                {
                    "text": "audit",
                    "locale": "en-IN",
                    "source": "typed",
                    **bad,
                }
            ),
            headers={"Content-Type": "application/json"},
        )
        assert result.status_code == 422
    uploaded = (await api.upload(receipt())).json()
    result = await api.http.post(
        "/api/v1/voice/transcripts",
        json={
            "text": "approve invoice",
            "locale": "en-IN",
            "source": "groq",
            "document_id": uploaded["document_id"],
        },
    )
    assert result.status_code == 200 and result.json()["intent"] == "UNKNOWN"
    with api.services.store.connection() as connection:
        assert connection.execute("SELECT count(*) FROM approval_tickets").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM ledger_entries").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_audio_endpoint_operator_only_and_cleanup(api: ApiRig, tmp_path: Path) -> None:
    data = wav(tmp_path / "sample.wav").read_bytes()
    result = await api.http.post(
        "/api/v1/voice/audio",
        files={"file": ("sample.wav", data, "audio/wav")},
        data={"locale": "en-IN", "consent": "false"},
    )
    assert result.status_code == 200, result.text
    assert (
        result.json()["status"] == "transcript_needed"
        and result.json()["reason"] == "consent_required"
    )
    api.http.headers.pop("Authorization")
    result = await api.http.post(
        "/api/v1/voice/transcripts",
        json={"text": "audit", "locale": "en-IN", "source": "whisperkit"},
    )
    assert result.status_code == 401


@pytest.mark.asyncio
async def test_oauth_voice_scope_is_transcript_only(api: ApiRig) -> None:
    foreign_document = (await api.upload(receipt())).json()["document_id"]
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json_object(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()).encode())
    settings = api.services.settings.model_copy(update={"registered_client_ids": ("voice-bridge",)})
    api.services.auth = AccessTokenVerifier(
        settings,
        fetcher=IssuerTransport(
            json.dumps(
                {"keys": [public | {"kid": "voice-key", "alg": "RS256", "use": "sig"}]}
            ).encode()
        ),
    )
    token = jwt.encode(
        {
            "iss": settings.oauth_issuer,
            "aud": settings.oauth_audience,
            "sub": "bridge",
            "iat": int(time()) - 1,
            "exp": int(time()) + 300,
            "client_id": "voice-bridge",
            "workspace_id": str(settings.oauth_workspace_ids[0]),
            "scope": "voice:submit",
            "operator": True,
        },
        key,
        algorithm="RS256",
        headers={"typ": "at+jwt", "kid": "voice-key"},
    )
    api.http.headers["Authorization"] = "Bearer " + token
    result = await api.http.post(
        "/api/v1/voice/transcripts",
        json={"text": "show pending", "locale": "en-IN", "source": "whisperkit"},
    )
    assert result.status_code == 200, result.text
    denied = await api.http.post(
        "/api/v1/voice/transcripts",
        json={
            "text": "audit invoice",
            "locale": "en-IN",
            "source": "typed",
            "document_id": foreign_document,
        },
    )
    assert denied.status_code == 404
    assert (await api.http.get("/api/v1/elicitations/pending")).status_code == 401
    assert (
        await api.http.post(
            "/api/v1/voice/audio",
            files={"file": ("bad.wav", b"x", "audio/wav")},
            data={"locale": "en-IN", "consent": "true"},
        )
    ).status_code == 401


@pytest.mark.asyncio
async def test_actual_groq_sdk_request_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import groq
    import httpx

    original = groq.Groq
    requests: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read()
        requests.append(body)
        assert b"whisper-large-v3-turbo" in body
        assert b"RIFF" in body
        return httpx.Response(200, json={"text": "audit invoice"})

    def client(*, api_key: str, timeout: float, max_retries: int) -> groq.Groq:
        assert timeout <= 10 and max_retries == 0
        return original(
            api_key=api_key,
            timeout=timeout,
            max_retries=max_retries,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )

    monkeypatch.setattr(groq, "Groq", client)
    path = wav(tmp_path / "sdk.wav")
    result = await AsrService(online()).transcribe_audio(path, "audio/wav", True)
    assert isinstance(result, Transcribed) and result.text == "audit invoice"
    assert len(requests) == 1 and not path.exists()


@pytest.mark.parametrize("mode", ["oversize", "timeout"])
def test_probe_output_and_deadline_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    import sys

    original = subprocess.Popen

    def process(command: list[str], **kwargs: object) -> subprocess.Popen[bytes]:
        assert command[command.index("-protocol_whitelist") + 1] == "file"
        assert command[command.index("-i") + 1] == str(path.absolute())
        script = (
            "import sys; sys.stdout.write('x'*100000)"
            if mode == "oversize"
            else "import time; time.sleep(8)"
        )
        return original(
            [sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )

    path = wav(tmp_path / "bounded.wav")
    monkeypatch.setattr(asr.subprocess, "Popen", process)
    with pytest.raises(DomainError if mode == "oversize" else TimeoutError):
        asr.probe_audio(path, "audio/wav")


@pytest.mark.asyncio
async def test_wrong_codec_rejected_before_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "flac.ogg"
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=16000:cl=mono",
            "-t",
            "0.1",
            "-c:a",
            "flac",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=5,
    )

    def forbidden(*args: object) -> str:
        pytest.fail("Wrong codec reached provider")

    monkeypatch.setattr(asr, "_groq", forbidden)
    with pytest.raises(DomainError):
        await AsrService(online()).transcribe_audio(path, "audio/ogg", True)
    assert not path.exists()


@pytest.mark.asyncio
async def test_audio_multipart_bounds_and_extra_fields(api: ApiRig, tmp_path: Path) -> None:
    data = wav(tmp_path / "small.wav").read_bytes()
    for fields in (
        {"locale": "en-IN"},
        {"locale": "en-IN", "consent": "true", "duration": "1"},
        {"locale": "fr-FR", "consent": "true"},
    ):
        response = await api.http.post(
            "/api/v1/voice/audio", files={"file": ("sample.wav", data, "audio/wav")}, data=fields
        )
        assert response.status_code == 422
    from test_api import multipart, streamed

    response = await api.http.post(
        "/api/v1/voice/audio",
        content=streamed(multipart(b"x" * 10_000_001)),
        headers={"Content-Type": "multipart/form-data; boundary=boundary"},
    )
    assert response.status_code == 413


@pytest.mark.asyncio
async def test_audio_endpoint_returns_original_transcript_and_suggestion(
    api: ApiRig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api.services.asr = AsrService(online())

    def provider(data: bytes, media: asr.AudioMediaType, settings: Settings) -> str:
        return "बिल १२३ जांच करें"

    monkeypatch.setattr(asr, "_groq", provider)
    data = wav(tmp_path / "endpoint.wav").read_bytes()
    response = await api.http.post(
        "/api/v1/voice/audio",
        files={"file": ("recording.wav", data, "audio/wav")},
        data={"locale": "hi-IN", "consent": "true"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["text"] == "बिल १२३ जांच करें"
    assert body["suggestion"]["intent"] == "AUDIT"
    assert body["suggestion"]["source"] == "groq"
    assert body["suggestion"]["confirmation_required"] is True


@pytest.mark.asyncio
async def test_matroska_is_not_webm(tmp_path: Path) -> None:
    path = tmp_path / "mislabeled.webm"
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=16000:cl=mono",
            "-t",
            "0.1",
            "-c:a",
            "libopus",
            "-f",
            "matroska",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=5,
    )
    with pytest.raises(DomainError):
        await AsrService(online()).transcribe_audio(path, "audio/webm", True)
    assert not path.exists()
