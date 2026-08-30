from __future__ import annotations

import builtins
from types import SimpleNamespace

import pytest

from aichiver.site_ai.runtime.context.browser import DirectBrowserClient
from aichiver.site_ai.runtime.operation_graph import _OperationResources


def _install_playwright(
    monkeypatch: pytest.MonkeyPatch,
    manager: object,
) -> None:
    real_import = builtins.__import__
    fake_sync_api = SimpleNamespace(sync_playwright=lambda: manager)

    def import_playwright(
        name: str,
        globals: object = None,
        locals: object = None,
        fromlist: object = (),
        level: int = 0,
    ) -> object:
        if name == "playwright.sync_api":
            return fake_sync_api
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", import_playwright)


def test_browser_is_lazy_reused_and_closes_each_fetch_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[object] = []

    class Response:
        status = 200

        @staticmethod
        def all_headers() -> dict[str, str]:
            return {"content-type": "text/html; charset=utf-8"}

    class Page:
        url = "https://example.com/final"

        def goto(self, url: str, **kwargs: object) -> Response:
            events.append(("goto", url, kwargs))
            return Response()

        @staticmethod
        def content() -> str:
            return "<main>ok</main>"

    class Context:
        @staticmethod
        def new_page() -> Page:
            return Page()

        @staticmethod
        def cookies() -> list[dict[str, object]]:
            return []

        @staticmethod
        def close() -> None:
            events.append("context.close")

    class Browser:
        def new_context(self, **kwargs: object) -> Context:
            events.append(("new_context", kwargs))
            return Context()

        @staticmethod
        def close() -> None:
            events.append("browser.close")

    browser = Browser()

    class Chromium:
        @staticmethod
        def launch(**kwargs: object) -> Browser:
            events.append(("launch", kwargs))
            return browser

    class Manager:
        @staticmethod
        def start() -> object:
            events.append("manager.start")
            return SimpleNamespace(chromium=Chromium())

        @staticmethod
        def stop() -> None:
            events.append("manager.stop")

    _install_playwright(monkeypatch, Manager())
    client = DirectBrowserClient()
    assert events == []

    first = client.fetch(
        "https://example.com/one",
        headers={"X-Operation": "one"},
        timeout_seconds=1.25,
    )
    second = client.fetch("https://example.com/two")

    assert first.body == b"<main>ok</main>"
    assert second.final_url == "https://example.com/final"
    assert events.count("manager.start") == 1
    assert events.count(("launch", {"headless": True})) == 1
    assert events.count("context.close") == 2
    assert "browser.close" not in events
    assert (
        "goto",
        "https://example.com/one",
        {"wait_until": "networkidle", "timeout": 1250},
    ) in events
    assert (
        "new_context",
        {"extra_http_headers": {"X-Operation": "one"}},
    ) in events

    client.close()
    client.close()
    assert events.count("browser.close") == 1
    assert events.count("manager.stop") == 1
    with pytest.raises(RuntimeError, match="closed"):
        client.fetch("https://example.com/three")


def test_browser_navigation_failure_closes_context_and_operation_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    class Page:
        @staticmethod
        def goto(_url: str, **_kwargs: object) -> None:
            raise TimeoutError("navigation timed out")

    class Context:
        @staticmethod
        def new_page() -> Page:
            return Page()

        @staticmethod
        def close() -> None:
            events.append("context.close")

    class Browser:
        @staticmethod
        def new_context(**_kwargs: object) -> Context:
            return Context()

        @staticmethod
        def close() -> None:
            events.append("browser.close")

    class Manager:
        @staticmethod
        def start() -> object:
            return SimpleNamespace(
                chromium=SimpleNamespace(launch=lambda **_kwargs: Browser())
            )

        @staticmethod
        def stop() -> None:
            events.append("manager.stop")

    _install_playwright(monkeypatch, Manager())
    client = DirectBrowserClient()

    with pytest.raises(TimeoutError, match="navigation timed out"):
        client.fetch("https://example.com/")
    assert events == ["context.close"]

    client.close()
    assert events == ["context.close", "browser.close", "manager.stop"]


def test_partial_playwright_start_failure_stops_manager_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    class Manager:
        @staticmethod
        def start() -> object:
            events.append("manager.start")
            raise RuntimeError("driver start failed")

        @staticmethod
        def stop() -> None:
            events.append("manager.stop")

    _install_playwright(monkeypatch, Manager())
    client = DirectBrowserClient()

    with pytest.raises(RuntimeError, match="driver start failed"):
        client.fetch("https://example.com/")

    client.close()
    assert events == ["manager.start", "manager.stop"]


def test_operation_resource_close_owns_browser_http_and_scratch() -> None:
    events: list[str] = []

    class Resource:
        def __init__(self, label: str) -> None:
            self.label = label

        def close(self) -> None:
            events.append(self.label)

        def cleanup(self) -> None:
            events.append(self.label)

    resources = _OperationResources(
        browser=Resource("browser"),  # type: ignore[arg-type]
        http=Resource("http"),  # type: ignore[arg-type]
        scratch=Resource("scratch"),  # type: ignore[arg-type]
    )

    resources.close()

    assert events == ["browser", "http", "scratch"]
