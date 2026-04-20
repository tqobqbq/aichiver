from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

_WORKTREE_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _WORKTREE_ROOT / "scripts" / "system" / "baseline_script_base.py"
_MODULE_NAME = "task92_baseline_script_base"


def _load_baseline_module():
    for entry in (str(_WORKTREE_ROOT / "src"), str(_WORKTREE_ROOT)):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    sys.modules.pop(_MODULE_NAME, None)
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, _SCRIPT_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


class _RecordingDb:
    def __init__(self) -> None:
        self.add_calls: list[object] = []

    def add(self, value: object) -> None:
        self.add_calls.append(value)


class _RecordingContext:
    def __init__(self) -> None:
        self.db = _RecordingDb()
        self.ingested: list[tuple[str, str]] = []
        self.created: list[tuple[str, str]] = []

    def ingest_discovered_url(self, url: str, method_name: str = "get"):
        self.ingested.append((url, method_name))
        return SimpleNamespace(id=len(self.ingested))

    def get_or_create_url(self, url: str, method_name: str = "get"):
        self.created.append((url, method_name))
        return SimpleNamespace(id=len(self.created))


def test_record_discovered_urls_routes_candidates_through_shared_ingest_path() -> None:
    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()

    discovered = script._record_discovered_urls(
        ctx,
        capture_id=17,
        source_url="https://example.com/start",
        html="""
        <html><body>
            <a href="/about">About</a>
            <img src="https://cdn.example.com/logo.png">
            <a href="/about">Duplicate</a>
        </body></html>
        """,
    )

    assert discovered == [
        {
            "url": "https://example.com/about",
            "source_attr": "href",
            "source_selector": "a[href]",
            "suggested_priority": 50,
            "reason": "discovered_href",
        },
        {
            "url": "https://cdn.example.com/logo.png",
            "source_attr": "src",
            "source_selector": "img[src]",
            "suggested_priority": 25,
            "reason": "discovered_src",
        },
    ]
    assert ctx.ingested == [
        ("https://example.com/about", "get"),
        ("https://cdn.example.com/logo.png", "get"),
    ]
    assert ctx.created == []
    assert ctx.db.add_calls == []


def test_record_discovered_urls_deduplicates_before_ingest() -> None:
    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()

    discovered = script._record_discovered_urls(
        ctx,
        capture_id=17,
        source_url="https://example.com/start",
        html="""
        <html><body>
            <a href="/same">One</a>
            <a href="/same">Two</a>
            <img src="/same">
        </body></html>
        """,
    )

    assert discovered == [
        {
            "url": "https://example.com/same",
            "source_attr": "href",
            "source_selector": "a[href]",
            "suggested_priority": 50,
            "reason": "discovered_href",
        }
    ]
    assert ctx.ingested == [("https://example.com/same", "get")]
    assert ctx.created == []
    assert ctx.db.add_calls == []


def test_record_discovered_urls_skips_empty_html() -> None:
    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()

    discovered = script._record_discovered_urls(
        ctx,
        capture_id=17,
        source_url="https://example.com/start",
        html="",
    )

    assert discovered == []
    assert ctx.ingested == []
    assert ctx.created == []
    assert ctx.db.add_calls == []
