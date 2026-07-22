from __future__ import annotations

import importlib.util
import random
import sys
from pathlib import Path
from types import SimpleNamespace

from webarchiver.capture.base import CaptureResult
from webarchiver.candidate_discovery.config import policy_from_json
from webarchiver.candidate_discovery.pipeline import DiscoveredUrlIngestor
from webarchiver.db.enums import TopicTermStatus
from webarchiver.db.models import GetUrl, TopicTermCandidate
from webarchiver.scoring.topic_profile import TopicProfile, TopicSeedUrl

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


def _profile(**overrides) -> TopicProfile:
    payload = {
        "canonical_name": "Maria-sama ga Miteru",
        "aliases": ("マリみて",),
        "transliterations": (),
        "negative_terms": (),
        "seed_urls": (TopicSeedUrl("https://example.com/start"),),
        "approved_terms": (),
        **overrides,
    }
    return TopicProfile(**payload)


class _FixedRandom(random.Random):
    def __init__(self, value: float = 0.0) -> None:
        super().__init__(0)
        self._value = value

    def random(self) -> float:
        return self._value


def _test_ingestor(**policy_overrides) -> DiscoveredUrlIngestor:
    policy = policy_from_json(
        {
            "version": "test",
            "admit_threshold": 10,
            "admit_floor": 1,
            "fast_feedback_probability": 0.0,
            **policy_overrides,
        }
    )
    return DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0.0))


def _script(module, ingestor: DiscoveredUrlIngestor | None = None):
    script = module.BaselineCrawlerScript()
    if ingestor is not None:
        script._discovered_url_ingestor = lambda: ingestor
    return script


class _RowsQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def filter(self, *args: object) -> "_RowsQuery":
        return self

    def order_by(self, *args: object) -> "_RowsQuery":
        return self

    def first(self) -> object | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[object]:
        return self._rows

    def one_or_none(self) -> object | None:
        if not self._rows:
            return None
        if len(self._rows) > 1:
            raise AssertionError(f"Expected one row, found {len(self._rows)}")
        return self._rows[0]


class _FakeDb:
    def __init__(self, rows_by_model: dict[object, list[object]] | None = None) -> None:
        self.rows_by_model = rows_by_model or {}
        self.add_calls: list[object] = []

    def add(self, value: object) -> None:
        self.add_calls.append(value)

    def query(self, model: object) -> _RowsQuery:
        return _RowsQuery(self.rows_by_model.get(model, []))


class _RecordingContext:
    def __init__(self, db: _FakeDb | None = None) -> None:
        self.db = db or _FakeDb()
        self.ingested: list[tuple[str, str]] = []
        self.url_rows: list[SimpleNamespace] = []

    def ingest_discovered_url(self, url: str, method_name: str = "get"):
        self.ingested.append((url, method_name))
        row = SimpleNamespace(id=len(self.ingested), score=0, topic_score=0, uncertainty=100)
        self.url_rows.append(row)
        return row

    def get_or_create_apex_domain(self, url: str):
        return SimpleNamespace(id=1, status="active")


# --- content-type routing -------------------------------------------------------


def test_is_html_capture_routes_on_response_content_type() -> None:
    module = _load_baseline_module()
    assert module.is_html_capture(CaptureResult(request_url="u", content_type="text/html; charset=utf-8"))
    assert not module.is_html_capture(CaptureResult(request_url="u", content_type="image/png", html="<p>x</p>"))
    # no content type: fall back to the presence of parsed html
    assert module.is_html_capture(CaptureResult(request_url="u", html="<p>x</p>"))
    assert not module.is_html_capture(CaptureResult(request_url="u", raw_bytes=b"\x89PNG"))


def test_artifact_payload_stores_non_html_as_raw_bytes_even_in_useful_mode() -> None:
    module = _load_baseline_module()
    script = _script(module)
    script.codec_records = True

    png = CaptureResult(request_url="u", content_type="image/png", raw_bytes=b"\x89PNG-bytes")
    payload, content_type, processor_script_id = script.artifact_payload(script_id=5, url="u", capture_result=png)
    assert payload == b"\x89PNG-bytes"
    assert content_type == "image/png"
    assert processor_script_id == 0

    html = CaptureResult(request_url="u", content_type="text/html", html="<main><p>Useful body text.</p></main>")
    payload, content_type, processor_script_id = script.artifact_payload(script_id=5, url="u", capture_result=html)
    assert content_type.startswith("application/json")
    assert processor_script_id == 5
    assert b"Useful body text." in payload


def test_artifact_payload_defaults_to_raw_passthrough() -> None:
    module = _load_baseline_module()
    script = _script(module)
    html = CaptureResult(request_url="u", content_type="text/html", html="<p>page</p>")
    payload, content_type, processor_script_id = script.artifact_payload(script_id=5, url="u", capture_result=html)
    assert payload == b"<p>page</p>"
    assert content_type == "text/html"
    assert processor_script_id == 0


# --- html link discovery ---------------------------------------------------------


def test_record_discovered_urls_routes_candidates_through_shared_ingest_path() -> None:
    module = _load_baseline_module()
    script = _script(module, _test_ingestor())
    ctx = _RecordingContext()

    discovered = script._record_discovered_urls(
        ctx,
        source_url="https://example.com/start",
        html="""
        <html><body>
            <a href="/about">About</a>
            <img src="https://cdn.example.com/logo.png">
            <a href="/about">Duplicate</a>
        </body></html>
        """,
    )

    # the page link is admitted; the asset inherits source_page_score(0) - penalty,
    # which lands below the admit floor and is dropped
    assert [item["url"] for item in discovered] == ["https://example.com/about"]
    assert ctx.ingested == [("https://example.com/about", "get")]
    assert ctx.db.add_calls == []


def test_record_discovered_urls_admits_assets_scored_from_source_page() -> None:
    module = _load_baseline_module()
    script = _script(module, _test_ingestor())
    ctx = _RecordingContext()

    discovered = script._record_discovered_urls(
        ctx,
        source_url="https://example.com/start",
        html='<img src="https://cdn.example.com/logo.png">',
        source_page_score=80,
    )

    assert [item["url"] for item in discovered] == ["https://cdn.example.com/logo.png"]
    assert discovered[0]["priority_score"] == 70
    assert ctx.ingested == [("https://cdn.example.com/logo.png", "get")]


def test_record_discovered_urls_deduplicates_before_ingest() -> None:
    module = _load_baseline_module()
    script = _script(module, _test_ingestor())
    ctx = _RecordingContext()

    discovered = script._record_discovered_urls(
        ctx,
        source_url="https://example.com/start",
        html="""
        <html><body>
            <a href="/same">One</a>
            <a href="/same">Two</a>
            <img src="/same">
        </body></html>
        """,
    )

    assert [item["url"] for item in discovered] == ["https://example.com/same"]
    assert ctx.ingested == [("https://example.com/same", "get")]


def test_record_discovered_urls_skips_empty_html() -> None:
    module = _load_baseline_module()
    script = _script(module, _test_ingestor())
    ctx = _RecordingContext()

    discovered = script._record_discovered_urls(
        ctx,
        source_url="https://example.com/start",
        html="",
    )

    assert discovered == []
    assert ctx.ingested == []


def test_record_discovered_urls_scores_topic_links_above_plain_links(monkeypatch) -> None:
    module = _load_baseline_module()
    script = _script(module, _test_ingestor())
    ctx = _RecordingContext()
    monkeypatch.setattr(module, "load_topic_profile", lambda _settings: _profile())
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(topic_profile_path="config/topic-profile.json"))

    discovered = script._record_discovered_urls(
        ctx,
        source_url="https://example.com/start",
        html="""
        <html><body><main>
            <a href="/topic/maria-sama">マリみて</a>
            <a href="/plain">Details</a>
        </main></body></html>
        """,
    )

    by_url = {item["url"]: item for item in discovered}
    topic = by_url["https://example.com/topic/maria-sama"]
    plain = by_url["https://example.com/plain"]
    assert topic["priority_score"] > plain["priority_score"]
    assert topic["topic_score"] > plain["topic_score"]
    assert topic["ml_confidence"] == plain["ml_confidence"] == 0.0
    assert topic["uncertainty_score"] == plain["uncertainty_score"] == 100


def test_visible_hub_credit_count_ignores_target_url_safety_outcome() -> None:
    module = _load_baseline_module()
    profile = _profile()
    safe_html = '<main><p>Read <a href="/story">マリみて</a> coverage.</p></main>'
    rejected_html = '<main><p>Read <a href="/calendar">マリみて</a> coverage.</p></main>'

    safe_count = module._visible_relevant_child_count(
        "https://example.com/start",
        safe_html,
        profile,
        0,
    )
    rejected_count = module._visible_relevant_child_count(
        "https://example.com/start",
        rejected_html,
        profile,
        0,
    )

    assert safe_count == rejected_count == 1


def test_script_can_refine_candidate_judgment_with_html_structure() -> None:
    module = _load_baseline_module()

    class StructureAwareScript(module.BaselineCrawlerScript):
        def __init__(self) -> None:
            self.observed: list[tuple[str | None, str | None, bool]] = []

        def evaluate_url_candidate(self, candidate, context):
            self.observed.append(
                (
                    candidate.anchor_text,
                    candidate.dom_region,
                    context.document.css_first("main") is not None,
                )
            )
            candidate = super().evaluate_url_candidate(candidate, context)
            if candidate.dom_region == "nav":
                candidate.decision = "script_rejected"
                candidate.reject_reason = "site-navigation"
            return candidate

    script = StructureAwareScript()
    ingestor = _test_ingestor()
    script._discovered_url_ingestor = lambda: ingestor
    ctx = _RecordingContext()

    discovered = script._record_discovered_urls(
        ctx,
        source_url="https://example.com/start",
        html=(
            '<nav><a href="/topic/drop">Drop</a></nav>'
            '<main><a href="/topic/keep">Keep</a></main>'
        ),
        source_page_score=80,
    )

    assert [item["url"] for item in discovered] == [
        "https://example.com/topic/keep"
    ]
    assert script.observed == [("Drop", "nav", True), ("Keep", "main", True)]


def test_script_can_refine_candidate_extraction_before_judgment() -> None:
    module = _load_baseline_module()

    class MainOnlyScript(module.BaselineCrawlerScript):
        def extract_url_candidates(self, context):
            candidates = super().extract_url_candidates(context)
            assert context.document.css_first("nav") is not None
            return [candidate for candidate in candidates if candidate.dom_region == "main"]

    script = MainOnlyScript()
    ingestor = _test_ingestor()
    script._discovered_url_ingestor = lambda: ingestor
    ctx = _RecordingContext()

    discovered = script._record_discovered_urls(
        ctx,
        source_url="https://example.com/start",
        html=(
            '<nav><a href="/topic/drop">Drop</a></nav>'
            '<main><a href="/topic/keep">Keep</a></main>'
        ),
        source_page_score=80,
    )

    assert [item["url"] for item in discovered] == [
        "https://example.com/topic/keep"
    ]
    assert ctx.ingested == [("https://example.com/topic/keep", "get")]


# --- database-backed profile ------------------------------------------------------


def test_merge_database_approved_terms_extends_profile() -> None:
    module = _load_baseline_module()
    script = _script(module)
    db = _FakeDb(
        {
            TopicTermCandidate: [
                TopicTermCandidate(id=9, term="福沢祐巳", status=TopicTermStatus.APPROVED, evidence_json={}),
                TopicTermCandidate(id=10, term="ignored", status=TopicTermStatus.PENDING, evidence_json={}),
            ]
        }
    )

    merged = script._merge_database_approved_terms(_profile(), db)

    assert merged.approved_terms == ("福沢祐巳",)
    # no db rows -> profile returned untouched
    assert script._merge_database_approved_terms(_profile(), None).approved_terms == ()


def test_source_page_topic_score_reads_url_row() -> None:
    module = _load_baseline_module()
    script = _script(module)
    source_url = GetUrl(
        id=42,
        full_domain_id=1,
        scheme_code=1,
        path="/source",
        original_url="https://example.com/source",
        topic_score=80,
    )
    db = _FakeDb({GetUrl: [source_url]})

    assert script._source_page_topic_score(db, "https://example.com/source") == 80
    assert script._source_page_topic_score(_FakeDb(), "https://example.com/missing") == 0
    assert script._source_page_topic_score(None, "https://example.com/source") == 0


# --- network-discovered urls ------------------------------------------------------


def test_record_network_discovered_urls_ingests_assets_of_source_page() -> None:
    module = _load_baseline_module()
    script = _script(module, _test_ingestor())
    ctx = _RecordingContext()
    capture_result = CaptureResult(
        request_url="https://example.com/",
        final_url="https://example.com/",
        metadata={"route_discovered_urls": ["https://cdn.example.com/page.js"]},
    )

    discovered = script._record_network_discovered_urls(ctx, capture_result, source_page_score=90)

    assert [item["url"] for item in discovered] == ["https://cdn.example.com/page.js"]
    assert discovered[0]["priority_score"] == 80
    assert ctx.ingested == [("https://cdn.example.com/page.js", "get")]
    assert ctx.db.add_calls == []


def test_record_network_discovered_urls_without_metadata_is_noop() -> None:
    module = _load_baseline_module()
    script = _script(module, _test_ingestor())
    ctx = _RecordingContext()

    discovered = script._record_network_discovered_urls(
        ctx,
        CaptureResult(request_url="https://example.com/"),
    )

    assert discovered == []
    assert ctx.ingested == []
