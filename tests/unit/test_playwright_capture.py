from webarchiver.capture.playwright_capture import capture_with_playwright


def test_playwright_capture_callable() -> None:
    assert callable(capture_with_playwright)
