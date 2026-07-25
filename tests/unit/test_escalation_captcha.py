from __future__ import annotations

import sys

from webarchiver.capture.escalation.captcha import apply_captcha_token


def test_captcha_token_uses_one_page_navigation_and_one_form_submission(monkeypatch) -> None:
    class TimeoutError(Exception):
        pass

    calls: list[tuple] = []

    class FakePage:
        url = "https://example.com/cleared"

        def goto(self, url, wait_until, timeout):
            calls.append(("goto", url, wait_until, timeout))
            raise TimeoutError("initial DOM timeout")

        def wait_for_load_state(self, state, timeout):
            calls.append(("wait_for_load_state", state, timeout))
            raise TimeoutError("bounded settle timeout")

        def wait_for_timeout(self, timeout):
            calls.append(("wait_for_timeout", timeout))

        def evaluate(self, script, args):
            calls.append(("submit", script, args))

        def content(self):
            return "<html><body>challenge cleared</body></html>"

    class FakeContext:
        def new_page(self):
            return FakePage()

        def storage_state(self):
            return {"cookies": [{"name": "clearance", "value": "1"}], "origins": []}

    class FakeBrowser:
        def new_context(self, **kwargs):
            calls.append(("new_context", kwargs))
            return FakeContext()

        def close(self):
            calls.append(("close",))

    class FakeChromium:
        def launch(self, **kwargs):
            calls.append(("launch", kwargs))
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

    class FakeSyncPlaywright:
        def __enter__(self):
            return FakePlaywright()

        def __exit__(self, exc_type, exc, tb):
            return None

    monkeypatch.setitem(
        sys.modules,
        "playwright.sync_api",
        type(
            "FakeModule",
            (),
            {"sync_playwright": staticmethod(lambda: FakeSyncPlaywright())},
        )(),
    )
    monkeypatch.setattr(
        "webarchiver.capture.escalation.captcha.get_settings",
        lambda: type("Settings", (), {"default_playwright_timeout_seconds": 0.25})(),
    )

    result = apply_captcha_token(
        "https://example.com/challenge",
        kind="turnstile",
        token="SOLVED",
    )

    assert result.final_url == "https://example.com/cleared"
    assert result.html == "<html><body>challenge cleared</body></html>"
    assert [call for call in calls if call[0] == "goto"] == [
        ("goto", "https://example.com/challenge", "domcontentloaded", 250)
    ]
    [submission] = [call for call in calls if call[0] == "submit"]
    assert submission[2] == ["cf-turnstile-response", "SOLVED"]
    assert [call[1] for call in calls if call[0] == "wait_for_load_state"] == [
        "load",
        "load",
    ]
    assert all("networkidle" not in call for call in calls)
