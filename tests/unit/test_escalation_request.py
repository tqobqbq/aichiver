from __future__ import annotations

import pytest

from webarchiver.capture import escalation
from webarchiver.capture.escalation import CaptureRequest
from webarchiver.integer_limits import SIGNED_INT32_MAX


def test_capture_request_normalizes_get_defaults() -> None:
    request = CaptureRequest("  https://example.com/site.css  ")

    assert request.url == "https://example.com/site.css"
    assert request.method == "get"
    assert request.request_body == b""
    assert request.request_content_type is None
    assert request.request_kind == "other"
    assert request.request_cost is None
    assert request.extra == {}


def test_capture_request_keeps_fire_once_post_payload() -> None:
    request = CaptureRequest(
        "https://example.com/api",
        method="post",
        request_body=b'{"value": 1}',
        extra={"headers": {"Content-Type": "application/json"}},
    )

    assert request.method == "post"
    assert request.request_body == b'{"value": 1}'
    assert request.request_content_type == "application/json"
    assert request.extra == {"headers": {"Content-Type": "application/json"}}


def test_capture_request_does_not_invent_a_post_content_type() -> None:
    request = CaptureRequest("https://example.com/api", method="post")

    assert request.request_content_type is None


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"method": "put"}, "method"),
        ({"request_body": b"payload"}, "GET request"),
        ({"request_content_type": "application/json"}, "GET request"),
        ({"extra": {"proxy": "http://proxy"}}, "platform-managed"),
        ({"request_cost": 0}, "request cost"),
        ({"request_cost": SIGNED_INT32_MAX + 1}, "request cost"),
    ],
)
def test_capture_request_rejects_invalid_or_unsafe_inputs(
    kwargs: dict[str, object],
    message: str,
) -> None:
    with pytest.raises((TypeError, ValueError), match=message):
        CaptureRequest("https://example.com/", **kwargs)


def test_capture_request_accepts_largest_signed_int32_cost() -> None:
    request = CaptureRequest(
        "https://example.com/",
        request_cost=SIGNED_INT32_MAX,
    )

    assert request.request_cost == SIGNED_INT32_MAX


def test_escalation_exports_no_legacy_script_request_alias() -> None:
    assert not hasattr(escalation, "ScriptRequestSpec")
