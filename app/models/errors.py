from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ErrorCode(StrEnum):
    MALFORMED_JSON = "MALFORMED_JSON"
    MISSING_FIELD = "MISSING_FIELD"
    INVALID_FIELD = "INVALID_FIELD"
    UNKNOWN_TYPE = "UNKNOWN_TYPE"
    UNKNOWN_SESSION = "UNKNOWN_SESSION"
    UNKNOWN_ACCOUNT = "UNKNOWN_ACCOUNT"
    PAYLOAD_MISMATCH = "PAYLOAD_MISMATCH"
    STALE_SEQ = "STALE_SEQ"
    COMPILATION_FAILED = "COMPILATION_FAILED"


@dataclass(frozen=True)
class ValidationIssue:
    code: ErrorCode
    message: str
