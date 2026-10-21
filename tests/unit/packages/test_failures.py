from __future__ import annotations

import httpx
import pytest

from aichiver.db.enums import GetUrlErrorKind
from aichiver.http_content_encoding import ContentDecodingError
from aichiver.packages.cell import _error_record, _raise_remote
from aichiver.packages.contracts import PackageCallFailed
from aichiver.packages.failures import (
    RuntimeFailureCategory, classify_runtime_failure, exception_error_kind,
)
from site_package_sdk import FetchError


@pytest.mark.parametrize(("error", "category"), [
    (httpx.ConnectError("offline"), RuntimeFailureCategory.NETWORK),
    (httpx.RemoteProtocolError("peer disconnected"), RuntimeFailureCategory.NETWORK),
    (httpx.ReadTimeout("no response"), RuntimeFailureCategory.TIMEOUT),
    (ContentDecodingError("truncated gzip"), RuntimeFailureCategory.CONTENT_DECODING),
    (AssertionError("content order changed"), RuntimeFailureCategory.UNKNOWN),
    (ValueError("unexpected source shape"), RuntimeFailureCategory.UNKNOWN),
    (KeyError("missing parser field"), RuntimeFailureCategory.UNKNOWN),
])
@pytest.mark.parametrize("remote", [False, True])
def test_known_failure_classification_survives_the_package_boundary(error, category, remote):
    if remote:
        error = PackageCallFailed(type(error).__name__, str(error), "source frame")
    assert classify_runtime_failure(error) is category


@pytest.mark.parametrize(("cause", "kind", "category"), [
    (httpx.ReadTimeout("stalled"), GetUrlErrorKind.TIMEOUT, RuntimeFailureCategory.TIMEOUT),
    (httpx.ConnectError("offline"), GetUrlErrorKind.NETWORK_ERROR, RuntimeFailureCategory.NETWORK),
    (httpx.CloseError("close interrupted"), GetUrlErrorKind.NETWORK_ERROR, RuntimeFailureCategory.NETWORK),
    (httpx.LocalProtocolError("invalid caller header"), GetUrlErrorKind.RUNTIME_ERROR, RuntimeFailureCategory.UNKNOWN),
    (httpx.UnsupportedProtocol("unsupported URL scheme"), GetUrlErrorKind.RUNTIME_ERROR, RuntimeFailureCategory.UNKNOWN),
    (httpx.TransportError("unspecified transport failure"), GetUrlErrorKind.RUNTIME_ERROR, RuntimeFailureCategory.UNKNOWN),
])
def test_fetch_error_preserves_original_classification_across_cell_boundary(cause, kind, category):
    error = FetchError(cause)
    assert exception_error_kind(error) is kind
    assert classify_runtime_failure(error) is category
    record = _error_record(error)
    assert record[1] == type(cause).__name__
    with pytest.raises(PackageCallFailed) as raised:
        _raise_remote(*record)
    assert exception_error_kind(raised.value) is kind
    assert classify_runtime_failure(raised.value) is category
    assert str(cause) in raised.value.remote_traceback


@pytest.mark.parametrize("remote", [False, True])
def test_content_decoding_error_has_a_dedicated_stored_kind(remote):
    error = ContentDecodingError("truncated gzip")
    if remote:
        error = PackageCallFailed("ContentDecodingError", str(error))
    assert exception_error_kind(error) is GetUrlErrorKind.CONTENT_DECODING_ERROR
