from __future__ import annotations

import pickle

import pytest
from pydantic import ValidationError

from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.capture.request_cost import classify_request_kind, request_cost_for_url
from aichiver.config import Settings


def test_rate_limit_deferred_round_trips_through_pickle_with_sent_count() -> None:
    restored = pickle.loads(pickle.dumps(RateLimitDeferred("example.com", 3.5, 10, 2)))

    assert (restored.apex_hostname, restored.retry_after_seconds, restored.cost, restored.sent_count) == (
        "example.com", 3.5, 10, 2,
    )
    assert "2 started transport attempt" in str(restored)


def test_settings_accept_rate_limit_windows_as_env_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AICHIVER_CRAWL_APEX_RATE_LIMIT_WINDOWS", "[[60, 50], [10, 20]]")

    assert Settings(_env_file=None).crawl_apex_rate_limit_windows == ((10, 20), (60, 50))


def test_default_rate_limit_policy_uses_cost_capacities() -> None:
    assert Settings(_env_file=None).crawl_apex_rate_limit_windows == ((30, 30), (3600, 500), (86400, 1500))


@pytest.mark.parametrize("windows", [
    (),
    ((0, 30),),
    ((30, 9),),  # cannot admit one document request
    ((30, 30), (30, 40)),
    ((2**31, 30),),
])
def test_invalid_rate_limit_windows_fail_at_startup(windows) -> None:
    with pytest.raises(ValidationError, match="rate-limit windows"):
        Settings(_env_file=None, crawl_apex_rate_limit_windows=windows)


@pytest.mark.parametrize(
    "path",
    ["api/data.json", "feed.xml", "export.csv", "readme.txt", "archive.zip", "backup.tar.gz", "bundle.wasm", "report.docx"],
)
def test_known_non_html_extensions_use_other_cost(path: str) -> None:
    url = f"https://example.com/{path}?download=1"

    assert classify_request_kind(url) == "other"
    assert request_cost_for_url(url) == 1


@pytest.mark.parametrize("path", ["", "articles/7", "data.unknown", "index.html", "index.php", "default.asp"])
def test_html_dynamic_and_unknown_routes_remain_document_cost(path: str) -> None:
    url = f"https://example.com/{path}"

    assert classify_request_kind(url) == "document"
    assert request_cost_for_url(url) == 10
