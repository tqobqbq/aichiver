"""Classify exceptions into the stored URL error kinds."""

from __future__ import annotations

from aichiver.db.enums import GetUrlErrorKind
from aichiver.packages.contracts import PackageCallFailed

_KINDS_BY_CLASS = {
    **dict.fromkeys(
        ("ConnectError", "ConnectionError", "NetworkError", "ProxyError", "ReadError",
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
}


def exception_error_kind(exc: BaseException) -> GetUrlErrorKind:
    # A package failure carries the class name of the exception its code raised.
    name = exc.error_kind if isinstance(exc, PackageCallFailed) else type(exc).__name__
    return _KINDS_BY_CLASS.get(name, GetUrlErrorKind.RUNTIME_ERROR)


__all__ = ["exception_error_kind"]
