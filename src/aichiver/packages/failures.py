"""Classify exceptions into the stored URL error kinds."""

from __future__ import annotations

from enum import StrEnum

from site_package_sdk import FetchError

from aichiver.db.enums import GetUrlErrorKind
from aichiver.packages.contracts import PackageCallFailed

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


def exception_type_name(exc: BaseException) -> str:
    # A package failure carries the class name of the exception its code raised.
    return exc.error_kind if isinstance(exc, (PackageCallFailed, FetchError)) else type(exc).__name__


def exception_error_kind(exc: BaseException) -> GetUrlErrorKind:
    return _KINDS_BY_CLASS.get(exception_type_name(exc), GetUrlErrorKind.RUNTIME_ERROR)


class RuntimeFailureCategory(StrEnum):
    NETWORK = "network_error"
    TIMEOUT = "timeout"
    CONTENT_DECODING = "content_decoding"
    UNKNOWN = "unknown"


def classify_runtime_failure(exc: BaseException) -> RuntimeFailureCategory:
    """Identify known source/transport failures without hiding program errors."""
    name = exception_type_name(exc)
    if name == "ContentDecodingError":
        return RuntimeFailureCategory.CONTENT_DECODING
    kind = exception_error_kind(exc)
    if kind is GetUrlErrorKind.NETWORK_ERROR:
        return RuntimeFailureCategory.NETWORK
    if kind is GetUrlErrorKind.TIMEOUT:
        return RuntimeFailureCategory.TIMEOUT
    return RuntimeFailureCategory.UNKNOWN


__all__ = [
    "RuntimeFailureCategory", "classify_runtime_failure", "exception_error_kind",
    "exception_type_name",
]
