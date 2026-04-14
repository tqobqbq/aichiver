from webarchiver.capture.base import CaptureResult


def test_capture_result_can_store_raw_bytes() -> None:
    result = CaptureResult(request_url="https://example.com", raw_bytes=b"abc")
    assert result.raw_bytes == b"abc"
