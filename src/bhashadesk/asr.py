"""Suggestion-only voice intents and consented, bounded local audio validation."""

from __future__ import annotations

import asyncio
import math
import os
import re
import selectors
import stat
import subprocess
import tempfile
import threading
import unicodedata
from collections.abc import AsyncGenerator
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException
from starlette.requests import Request

from bhashadesk.errors import DomainError
from bhashadesk.models import DomainModel, VoiceIntent
from bhashadesk.providers import _protect_sdk_logs
from bhashadesk.settings import ProviderMode, Settings, load_settings
from bhashadesk.uploads import ReceiptParser

Locale = Literal["hi-IN", "en-IN"]
VoiceSource = Literal["browser", "whisperkit", "vaani", "typed", "groq"]
AudioMediaType = Literal["audio/webm", "audio/ogg", "audio/wav"]
Reason = Literal[
    "consent_required",
    "offline",
    "missing_key",
    "missing_ffprobe",
    "rate_limited",
    "timeout",
    "provider_unavailable",
    "busy",
    "invalid_provider_output",
]
GUIDANCE = (
    "Type a command or use an authenticated local transcript bridge. "
    "कमांड टाइप करें या स्थानीय ट्रांसक्रिप्ट ब्रिज का उपयोग करें।"
)


def validate_text(value: str) -> str:
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError:
        raise ValueError("Transcript must be valid Unicode") from None
    if (
        not 1 <= len(value) <= 4000
        or not value.strip()
        or any(unicodedata.category(char) in {"Cc", "Cs"} and not char.isspace() for char in value)
    ):
        raise ValueError("Transcript is empty, too long or malformed")
    return value


class TranscriptInput(DomainModel):
    text: Annotated[str, Field(min_length=1, max_length=4000)]
    locale: Locale
    source: VoiceSource
    document_id: UUID | None = None

    _text = field_validator("text")(validate_text)


class AudioFields(DomainModel):
    media_type: AudioMediaType
    locale: Locale


class VoiceSuggestion(TranscriptInput):
    intent: VoiceIntent
    confirmation_required: Literal[True] = True
    guidance: str


class Transcribed(DomainModel):
    status: Literal["transcribed"] = "transcribed"
    suggestion: VoiceSuggestion | None = None
    text: Annotated[str, Field(min_length=1, max_length=4000)]
    _text = field_validator("text")(validate_text)


class TranscriptNeeded(DomainModel):
    status: Literal["transcript_needed"] = "transcript_needed"
    reason: Reason
    guidance: str = GUIDANCE


TranscriptResult = Annotated[Transcribed | TranscriptNeeded, Field(discriminator="status")]


def parse_voice_intent(text: str, locale: Locale, source: VoiceSource) -> VoiceIntent:
    TranscriptInput(text=text, locale=locale, source=source)
    normalized = " ".join(
        unicodedata.normalize("NFKC", text)
        .translate(str.maketrans("०१२३४५६७८९", "0123456789"))
        .casefold()
        .split()
    ).strip(" .!?।")
    # Digits identify spoken invoice numbers, never server document identities.
    normalized = re.sub(r"\b\d+\b", "<number>", normalized)
    if re.search(r"approve|reject|otp|ओटीपी|अप्रूव|मंजूर|अस्वीकार|स्वीकृत", normalized):
        return VoiceIntent.UNKNOWN
    patterns = {
        VoiceIntent.UPLOAD: (
            r"(?:please )?(?:upload(?: (?:a |the )?(?:receipt|invoice|file))?|"
            r"(?:receipt|invoice|file) upload(?: karo| करें)?|(?:रसीद|बिल|"
            r"फाइल) अपलोड(?: करो| करें)?|अपलोड(?: करें| करो)?)"
        ),
        VoiceIntent.AUDIT: (
            r"(?:please )?(?:audit(?: (?:the )?(?:invoice|receipt)(?: <number>)?)?|"
            r"(?:invoice|receipt|bill)(?: <number>)? (?:audit|check)(?: karo)?|(?:बिल|"
            r"रसीद)(?: <number>)? (?:जांच|जाँच|ऑडिट)(?: करो| करें)?|(?:audit|"
            r"check) karo)"
        ),
        VoiceIntent.SUBMIT: (
            r"(?:please )?(?:submit(?: (?:the )?(?:invoice|receipt)(?: <number>)?)?|"
            r"(?:invoice|receipt|bill)(?: <number>)? submit(?: karo)?|(?:बिल|"
            r"रसीद)(?: <number>)? जमा(?: करो| करें)?|submit karo)"
        ),
        VoiceIntent.SHOW_PENDING: (
            r"(?:show pending(?: approvals| tickets)?|pending(?: approvals|"
            r" tickets)? (?:dikhao|दिखाओ)|लंबित(?: अनुरोध| टिकट)? (?:दिखाओ|दिखाएं|"
            r"दिखाएँ))"
        ),
    }
    matches = [intent for intent, pattern in patterns.items() if re.fullmatch(pattern, normalized)]
    return matches[0] if len(matches) == 1 else VoiceIntent.UNKNOWN


def suggest(body: TranscriptInput) -> VoiceSuggestion:
    intent = parse_voice_intent(body.text, body.locale, body.source)
    guidance = (
        (
            GUIDANCE + " Specify one action: upload, audit, submit or show pending. "
            "एक क्रिया चुनें: अपलोड, जांच, जमा या लंबित अनुरोध दिखाएं।"
        )
        if intent == VoiceIntent.UNKNOWN
        else ("Review this suggestion and confirm manually. सुझाव जांचें और मैन्युअल पुष्टि करें।")
    )
    return VoiceSuggestion(**body.model_dump(), intent=intent, guidance=guidance)


class _Stream(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    codec_type: Literal["audio"]
    codec_name: str
    duration: str | None = None


class _Format(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    format_name: str
    duration: str


class _Probe(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    streams: Annotated[list[_Stream], Field(min_length=1, max_length=1)]
    format: _Format


class ProbeMissing(Exception):
    pass


def _invalid() -> DomainError:
    return DomainError(
        "INVALID_AUDIO", "Use a valid WebM/Opus, Ogg/Opus or WAV recording up to 60 seconds."
    )


def _ebml_vint(data: bytes, offset: int, *, identifier: bool = False) -> tuple[int, int]:
    if offset >= len(data) or data[offset] == 0:
        raise _invalid()
    first = data[offset]
    width = 9 - first.bit_length()
    end = offset + width
    if end > len(data) or width > (4 if identifier else 8):
        raise _invalid()
    value = int.from_bytes(data[offset:end], "big")
    return (value if identifier else value & ((1 << (7 * width)) - 1)), end


def _webm_header(data: bytes) -> bool:
    size, offset = _ebml_vint(data, 4)
    end = offset + size
    if end > min(len(data), 4096):
        return False
    while offset < end:
        identifier, offset = _ebml_vint(data, offset, identifier=True)
        length, offset = _ebml_vint(data, offset)
        if offset + length > end:
            return False
        if identifier == 0x4282:
            return data[offset : offset + length] == b"webm"
        offset += length
    return False


def _read_audio(path: Path, media_type: AudioMediaType) -> bytes:
    if ":" in str(path) or any(part.is_symlink() for part in (path, *path.parents)):
        raise _invalid()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise _invalid()
            data = stream.read(10_000_001)
    except OSError:
        raise _invalid() from None
    if len(data) > 10_000_000:
        raise DomainError("UPLOAD_TOO_LARGE", "Audio exceeds 10,000,000 bytes.")
    valid = {
        "audio/webm": data.startswith(b"\x1aE\xdf\xa3") and _webm_header(data),
        "audio/ogg": data.startswith(b"OggS"),
        "audio/wav": data.startswith(b"RIFF") and data[8:12] == b"WAVE",
    }
    if media_type not in valid or not valid[media_type] or len(data) < 16:
        raise _invalid()
    return data


def probe_audio(path: Path, media_type: AudioMediaType) -> None:
    formats = {"audio/webm": "matroska", "audio/ogg": "ogg", "audio/wav": "wav"}
    command = [
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-f",
        formats[media_type],
        "-show_entries",
        "stream=codec_type,codec_name,duration:format=format_name,duration",
        "-of",
        "json",
        "-i",
        str(path.absolute()),
    ]
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        raise ProbeMissing() from None
    output = bytearray()
    try:
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            deadline = monotonic() + 5
            while True:
                remaining = deadline - monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise TimeoutError()
                chunk = os.read(process.stdout.fileno(), 4096)
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > 65_536:
                    raise _invalid()
            if process.wait(timeout=max(0.001, deadline - monotonic())) != 0:
                raise _invalid()
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        if process.stdout is not None:
            process.stdout.close()
    try:
        result = _Probe.model_validate_json(output)
        expected = {"audio/webm": {"matroska,webm"}, "audio/ogg": {"ogg"}, "audio/wav": {"wav"}}
        allowed = {
            "audio/webm": {"opus"},
            "audio/ogg": {"opus"},
            "audio/wav": {"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_u8", "pcm_f32le"},
        }
        durations = [result.format.duration, *(s.duration for s in result.streams if s.duration)]
        if (
            result.format.format_name not in expected[media_type]
            or result.streams[0].codec_name not in allowed[media_type]
            or any(not math.isfinite(float(d)) or not 0 < float(d) <= 60 for d in durations)
        ):
            raise _invalid()
    except (ValueError, ValidationError):
        raise _invalid() from None


def _groq(data: bytes, media_type: AudioMediaType, settings: Settings) -> str:
    from groq import Groq

    _protect_sdk_logs()
    assert settings.groq_api_key is not None
    extension = {"audio/wav": "wav", "audio/ogg": "ogg", "audio/webm": "webm"}[media_type]
    with Groq(
        api_key=settings.groq_api_key.get_secret_value(), timeout=8.0, max_retries=0
    ) as client:
        result = client.audio.transcriptions.create(
            file=(f"recording.{extension}", data, media_type),
            model="whisper-large-v3-turbo",
            response_format="json",
        )
        return result.text


_SLOTS = threading.BoundedSemaphore(2)


class AsrService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._tasks: set[asyncio.Task[Transcribed | TranscriptNeeded]] = set()
        self.deadline = 10.0

    def _run(
        self, path: Path, media_type: AudioMediaType, consent: bool
    ) -> Transcribed | TranscriptNeeded:
        try:
            data = _read_audio(path, media_type)
            if consent is not True:
                return TranscriptNeeded(reason="consent_required")
            if self.settings.provider_mode != ProviderMode.FREE_TIER:
                return TranscriptNeeded(reason="offline")
            if self.settings.groq_api_key is None:
                return TranscriptNeeded(reason="missing_key")
            probe_audio(path, media_type)
            path.unlink(missing_ok=True)
            return Transcribed(text=_groq(data, media_type, self.settings))
        except ProbeMissing:
            return TranscriptNeeded(reason="missing_ffprobe")
        except (TimeoutError, subprocess.TimeoutExpired):
            return TranscriptNeeded(reason="timeout")
        except DomainError:
            raise
        except ValidationError:
            return TranscriptNeeded(reason="invalid_provider_output")
        except Exception as error:
            from groq import APITimeoutError

            reason: Reason = (
                "rate_limited"
                if getattr(error, "status_code", None) == 429
                else "timeout"
                if isinstance(error, APITimeoutError)
                else "provider_unavailable"
            )
            return TranscriptNeeded(reason=reason)
        finally:
            try:
                path.unlink(missing_ok=True)
            finally:
                _SLOTS.release()

    async def transcribe_audio(
        self, path: Path, media_type: AudioMediaType, consent: bool
    ) -> TranscriptResult:
        if not _SLOTS.acquire(blocking=False):
            await asyncio.to_thread(path.unlink, missing_ok=True)
            return TranscriptNeeded(reason="busy")
        task = asyncio.create_task(asyncio.to_thread(self._run, path, media_type, consent))
        self._tasks.add(task)

        def completed(done: asyncio.Task[Transcribed | TranscriptNeeded]) -> None:
            self._tasks.discard(done)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(completed)
        try:
            async with asyncio.timeout(self.deadline):
                return await asyncio.shield(task)
        except TimeoutError:
            await asyncio.to_thread(path.unlink, missing_ok=True)
            return TranscriptNeeded(reason="timeout")
        except asyncio.CancelledError:
            await asyncio.to_thread(path.unlink, missing_ok=True)
            raise


async def transcribe_audio(
    path: Path, media_type: AudioMediaType, consent: bool
) -> TranscriptResult:
    try:
        settings = await asyncio.to_thread(load_settings)
        return await AsrService(settings).transcribe_audio(path, media_type, consent)
    finally:
        await asyncio.to_thread(path.unlink, missing_ok=True)


async def receive_audio(request: Request) -> tuple[Path, AudioMediaType, Locale, bool]:
    async def chunks() -> AsyncGenerator[bytes, None]:
        async for chunk in request.stream():
            for offset in range(0, len(chunk), 65_536):
                yield chunk[offset : offset + 65_536]

    parser = ReceiptParser(request, chunks())
    parser.max_fields = 2
    parser.max_part_size = 128
    try:
        async with asyncio.timeout(30):
            form = await parser.parse()
        items = form.multi_items()
        if (
            not parser.ended
            or len(items) != 3
            or {name for name, _ in items} != {"file", "locale", "consent"}
        ):
            raise _invalid()
        file = form["file"]
        locale = form["locale"]
        consent = form["consent"]
        if (
            not isinstance(file, UploadFile)
            or locale not in ("hi-IN", "en-IN")
            or consent not in ("true", "false")
        ):
            raise _invalid()
        if file.content_type not in ("audio/wav", "audio/ogg", "audio/webm"):
            raise DomainError("UNSUPPORTED_MEDIA_TYPE", "Use WebM, Ogg or WAV audio.")
        fields = AudioFields.model_validate({"media_type": file.content_type, "locale": locale})

        def save() -> Path:
            file.file.seek(0)
            data = file.file.read(10_000_001)
            if not data or len(data) > 10_000_000:
                raise _invalid()
            with tempfile.NamedTemporaryFile(prefix="bhashadesk-audio-", delete=False) as temporary:
                path = Path(temporary.name).resolve()
                try:
                    temporary.write(data)
                except BaseException:
                    path.unlink(missing_ok=True)
                    raise
            return path

        task = asyncio.create_task(asyncio.to_thread(save))
        try:
            path = await asyncio.shield(task)
        except asyncio.CancelledError:
            path = await task
            await asyncio.to_thread(path.unlink, missing_ok=True)
            raise
        return path, fields.media_type, fields.locale, consent == "true"
    except (MultiPartException, ValueError):
        raise _invalid() from None
    finally:
        for spool in parser._files_to_close_on_error:
            await asyncio.to_thread(spool.close)
