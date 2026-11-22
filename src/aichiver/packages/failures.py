"""Classify exceptions into the stored URL error kinds."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
import re

from site_package_sdk import FetchError

from aichiver.db.enums import GetUrlErrorKind
from aichiver.packages.contracts import (
    HostProcessingError, PackageCallCancelled, PackageCallFailed, PackageCallTimedOut,
    PackageCellCrashed, PackageSettlementFailed, ValidationError,
)

_FRAME = re.compile(r'  File "(?P<path>[^"]+)", line \d+')
_TRACEBACK_CHARACTERS = 4000

_KINDS_BY_CLASS = {
    **dict.fromkeys(
        ("CloseError", "ConnectError", "ConnectionError", "NetworkError", "ProxyError", "ReadError",
         "RemoteProtocolError", "WriteError"),
        GetUrlErrorKind.NETWORK_ERROR,
    ),
    **dict.fromkeys(
        ("ConnectTimeout", "PoolTimeout", "ReadTimeout", "TimeoutError", "TimeoutException", "WriteTimeout"),
        GetUrlErrorKind.TIMEOUT,
    ),
    **dict.fromkeys(("FileNotFoundError", "LookupError"), GetUrlErrorKind.NOT_FOUND),
    **dict.fromkeys(("KeyError", "ValueError"), GetUrlErrorKind.VALIDATION_ERROR),
    "PermissionError": GetUrlErrorKind.PERMISSION_DENIED,
    "ContentDecodingError": GetUrlErrorKind.CONTENT_DECODING_ERROR,
}


def bounded_call_error(failure: BaseException) -> str:
    return f"{type(failure).__name__}: {failure}"[:500]


def exception_type_name(exc: BaseException) -> str:
    # A package failure carries the class name of the exception its code raised.
    return exc.error_kind if isinstance(exc, (PackageCallFailed, FetchError)) else type(exc).__name__


def exception_error_kind(exc: BaseException) -> GetUrlErrorKind:
    if isinstance(exc, PackageCallTimedOut):
        return GetUrlErrorKind.TIMEOUT
    return _KINDS_BY_CLASS.get(exception_type_name(exc), GetUrlErrorKind.RUNTIME_ERROR)


class RuntimeFailureCategory(StrEnum):
    CANCELLED = "cancelled"
    CRASH = "process_crash"
    HOST = "host_error"
    NETWORK = "network_error"
    TIMEOUT = "timeout"
    CONTENT_DECODING = "content_decoding"
    UNKNOWN = "unknown"


def classify_runtime_failure(exc: BaseException) -> RuntimeFailureCategory:
    """Identify known source/transport failures without hiding program errors."""
    if isinstance(exc, PackageCallCancelled):
        return RuntimeFailureCategory.CANCELLED
    if isinstance(exc, PackageCallTimedOut):
        return RuntimeFailureCategory.TIMEOUT
    if isinstance(exc, (HostProcessingError, PackageSettlementFailed)):
        return RuntimeFailureCategory.HOST
    if isinstance(exc, PackageCellCrashed):
        return RuntimeFailureCategory.CRASH
    name = exception_type_name(exc)
    if name == "ContentDecodingError":
        return RuntimeFailureCategory.CONTENT_DECODING
    kind = exception_error_kind(exc)
    if kind is GetUrlErrorKind.NETWORK_ERROR:
        return RuntimeFailureCategory.NETWORK
    if kind is GetUrlErrorKind.TIMEOUT:
        return RuntimeFailureCategory.TIMEOUT
    return RuntimeFailureCategory.UNKNOWN


def validation_error(error: Exception, source: Path | None = None) -> ValidationError:
    """Use the same bounded error and package frames for local and submitted checks."""
    trace = getattr(error, "remote_traceback", "")
    trace = package_frames(trace, source) if source is not None and trace else ""
    message = error.remote_message if isinstance(error, PackageCallFailed) else str(error)
    return ValidationError(_bounded(exception_type_name(error), 64, 256), _bounded(message, 600, 2400), trace)


def package_frames(traceback: str, source: Path) -> str:
    """Keep relative package frames and exception lines from the remote traceback."""
    prefix = f"{source}/"
    lines, keep = [], True
    for line in traceback.splitlines():
        frame = _FRAME.match(line)
        if frame is not None:
            keep = frame["path"].startswith(prefix)
        elif not line.startswith("    "):
            keep = True
        if keep:
            lines.append("".join(character for character in line.replace(prefix, "") if character.isprintable()))
    return "\n".join(lines)[-_TRACEBACK_CHARACTERS:]


def _bounded(value: str, characters: int, utf8_bytes: int) -> str:
    text = "".join(character for character in " ".join(value.split()) if character.isprintable())
    return text[:characters].encode("utf-8")[:utf8_bytes].decode("utf-8", errors="ignore")


__all__ = [
    "RuntimeFailureCategory", "bounded_call_error", "classify_runtime_failure", "exception_error_kind",
    "exception_type_name",
    "validation_error", "package_frames",
]
