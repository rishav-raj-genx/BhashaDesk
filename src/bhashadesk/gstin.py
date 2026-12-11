"""Regular domestic GSTIN format and Mod-36 checks, never registration lookup."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_PREFIX = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z")
_GSTIN = re.compile(_PREFIX.pattern + r"[0-9A-Z]")


class GstinReason(StrEnum):
    VALID = "VALID"
    EMPTY = "EMPTY"
    FORMAT = "FORMAT"
    CHECKSUM = "CHECKSUM"


@dataclass(frozen=True, slots=True)
class GstinValidation:
    normalized: str = field(repr=False)
    reason: GstinReason

    @property
    def valid(self) -> bool:
        return self.reason == GstinReason.VALID


def gstin_check_digit(prefix: str) -> str:
    """Require the canonical 14-character regular-GSTIN prefix before computing."""
    if _PREFIX.fullmatch(prefix) is None:
        raise ValueError("A canonical regular-GSTIN prefix is required")
    checksum = 0
    for index, character in enumerate(prefix):
        quotient, remainder = divmod(ALPHABET.index(character) * (1 + index % 2), 36)
        checksum += quotient + remainder
    return ALPHABET[(36 - checksum % 36) % 36]


def validate_gstin(value: str) -> GstinValidation:
    normalized = value.strip().upper()
    if not normalized:
        reason = GstinReason.EMPTY
    elif _GSTIN.fullmatch(normalized) is None:
        reason = GstinReason.FORMAT
    elif gstin_check_digit(normalized[:14]) != normalized[14]:
        reason = GstinReason.CHECKSUM
    else:
        reason = GstinReason.VALID
    return GstinValidation(normalized, reason)
