import pytest

from webarchiver.capture.base import CaptureResult


def test_capture_result_can_store_raw_bytes() -> None:
    result = CaptureResult(request_url="https://example.com", raw_bytes=b"abc")
    assert result.raw_bytes == b"abc"


@pytest.mark.parametrize("status", [None, 100, 599])
def test_capture_result_accepts_persistable_http_status(status: int | None) -> None:
    result = CaptureResult(request_url="https://example.com", status_code=status)

    assert result.status_code == status


@pytest.mark.parametrize("status", [True, 99, 600, 32_768, "200"])
def test_capture_result_rejects_invalid_http_status(status: object) -> None:
    with pytest.raises(ValueError, match="HTTP status"):
        CaptureResult(
            request_url="https://example.com",
            status_code=status,  # type: ignore[arg-type]
        )
