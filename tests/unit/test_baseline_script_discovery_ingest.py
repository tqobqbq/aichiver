from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from webarchiver.db.enums import TopicTermApprovalStatus
from webarchiver.db.models import TopicFrontierState, TopicScorerVersion, TopicTermCandidate, Url
from webarchiver.scoring.topic_profile import TopicProfile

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

    def record_topic_link_observation(
        self,
        *,
        source_url: str,
        target_url: str,
        source_url_id: int | None = None,
        target_url_id: int | None = None,
        anchor_text: str | None,
        surrounding_text: str | None,
        dom_region: str | None,
        score_json: dict | None = None,
    ):
        return SimpleNamespace(
            source_url=source_url,
            target_url=target_url,
            source_url_id=source_url_id,
            target_url_id=target_url_id,
            anchor_text=anchor_text,
            surrounding_text=surrounding_text,
            dom_region=dom_region,
            score_json=score_json,
        )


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


class _ApprovedTermDb(_RecordingDb):
    def __init__(self, candidates: list[TopicTermCandidate]) -> None:
        super().__init__()
        self.candidates = candidates

    def query(self, model: object) -> _RowsQuery:
        assert model is TopicTermCandidate
        return _RowsQuery(self.candidates)


class _ActiveScorerDb(_RecordingDb):
    def __init__(self, scorer: TopicScorerVersion) -> None:
        super().__init__()
        self.rows_by_model = {
            TopicScorerVersion: [scorer],
            TopicTermCandidate: [],
            Url: [],
            TopicFrontierState: [],
        }

    def query(self, model: object) -> _RowsQuery:
        assert model in self.rows_by_model
        return _RowsQuery(self.rows_by_model[model])


class _SourcePageScoreDb(_RecordingDb):
    def __init__(self, *, source_url: Url, source_state: TopicFrontierState) -> None:
        super().__init__()
        self.rows_by_model = {
            TopicTermCandidate: [],
            Url: [source_url],
            TopicFrontierState: [source_state],
        }

    def query(self, model: object) -> _RowsQuery:
        assert model in self.rows_by_model
        return _RowsQuery(self.rows_by_model[model])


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


def test_record_discovered_urls_initializes_topic_frontier_state_for_ingested_urls() -> None:
    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()
    module.ensure_topic_frontier_state = Mock()

    script._record_discovered_urls(
        ctx,
        capture_id=17,
        source_url="https://example.com/start",
        html='<html><body><a href="/about">About</a></body></html>',
    )

    module.ensure_topic_frontier_state.assert_called_once()
    kwargs = module.ensure_topic_frontier_state.call_args.kwargs
    assert kwargs["db"] is ctx.db
    assert kwargs["url_id"] == 1
    assert kwargs["discovery_depth"] == 1
    assert kwargs["discovery_source_capture_kind"] == "get"
    assert kwargs["discovery_source_capture_id"] == 17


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


def test_record_discovered_urls_persists_topic_link_observations() -> None:
    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()
    ctx.record_topic_link_observation = Mock()

    script._record_discovered_urls(
        ctx,
        capture_id=17,
        source_url="https://example.com/start",
        html='<html><body><main><a href="/topic/maria-sama">マリみて</a></main></body></html>',
    )

    ctx.record_topic_link_observation.assert_called_once()
    kwargs = ctx.record_topic_link_observation.call_args.kwargs
    assert kwargs["source_url"] == "https://example.com/start"
    assert kwargs["target_url"] == "https://example.com/topic/maria-sama"
    assert kwargs["anchor_text"] == "マリみて"
    assert kwargs["dom_region"] == "main"


def test_record_discovered_urls_scores_topic_evidence_for_frontier_state_and_observation() -> None:
    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()
    ctx.record_topic_link_observation = Mock()
    module.ensure_topic_frontier_state = Mock()
    module.load_topic_profile = Mock(
        return_value=TopicProfile(
            canonical_name="Maria-sama ga Miteru",
            aliases=("マリみて",),
            transliterations=(),
            negative_terms=("fanfiction",),
            seed_urls=("https://example.com/start",),
            approved_terms=("福沢祐巳",),
        )
    )
    module.get_settings = Mock(return_value=SimpleNamespace(topic_profile_path="config/topic-profile.json"))

    script._record_discovered_urls(
        ctx,
        capture_id=17,
        source_url="https://example.com/start",
        html="""
        <html><body><main>
          <p>作品紹介 <a href="/topic/maria-sama">マリみて</a> 福沢祐巳まとめ</p>
        </main></body></html>
        """,
    )

    observation_score = ctx.record_topic_link_observation.call_args.kwargs["score_json"]
    assert observation_score["scorer_version"] == "topic-link-rule-v1"
    assert observation_score["hit_score"] == 85
    assert observation_score["uncertainty_score"] == 15
    assert observation_score["breakdown"]["anchor_match"] == 40
    assert observation_score["breakdown"]["surrounding_text_match"] == 25
    assert observation_score["breakdown"]["approved_term_match"] == 10
    assert observation_score["breakdown"]["main_region_bonus"] == 10
    assert observation_score["feature_log"] == {
        "same_domain": True,
        "likely_content_path": True,
        "looks_like_trap": False,
        "dom_region": "main",
        "source_page_score": 0,
        "matched_signals": [
            "anchor_match",
            "surrounding_text_match",
            "approved_term_match",
            "main_region_bonus",
        ],
    }

    frontier_kwargs = module.ensure_topic_frontier_state.call_args.kwargs
    assert frontier_kwargs["priority_score"] == 85
    assert frontier_kwargs["topic_score"] == 85
    assert frontier_kwargs["uncertainty_score"] == 15
    assert frontier_kwargs["score_breakdown_json"] == observation_score["breakdown"]
    assert frontier_kwargs["feature_log_json"] == observation_score["feature_log"]


def test_record_discovered_urls_applies_boilerplate_region_penalty_to_topic_evidence() -> None:
    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()
    ctx.record_topic_link_observation = Mock()
    module.ensure_topic_frontier_state = Mock()
    module.load_topic_profile = Mock(
        return_value=TopicProfile(
            canonical_name="Maria-sama ga Miteru",
            aliases=("マリみて",),
            transliterations=(),
            negative_terms=(),
            seed_urls=("https://example.com/start",),
            approved_terms=(),
        )
    )
    module.get_settings = Mock(return_value=SimpleNamespace(topic_profile_path="config/topic-profile.json"))

    script._record_discovered_urls(
        ctx,
        capture_id=17,
        source_url="https://example.com/start",
        html="""
        <html><body>
          <section class="related-articles">
            <a href="/topic/maria-sama">マリみて</a>
          </section>
        </body></html>
        """,
    )

    observation_score = ctx.record_topic_link_observation.call_args.kwargs["score_json"]
    assert observation_score["hit_score"] == 50
    assert observation_score["breakdown"]["anchor_match"] == 40
    assert observation_score["breakdown"]["surrounding_text_match"] == 25
    assert observation_score["breakdown"]["boilerplate_region_penalty"] == -15

    frontier_kwargs = module.ensure_topic_frontier_state.call_args.kwargs
    assert frontier_kwargs["priority_score"] == 50
    assert frontier_kwargs["topic_score"] == 50
    assert frontier_kwargs["score_breakdown_json"] == observation_score["breakdown"]


def test_record_discovered_urls_uses_active_topic_scorer_version_for_observation_scores() -> None:
    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()
    ctx.db = _ActiveScorerDb(
        TopicScorerVersion(
            version="topic-link-rule-v1-learned-7",
            status="active",
            scorer_kind="rule_weighted_topic_link",
            weights_json={
                "anchor_match": 60,
                "surrounding_text_match": 5,
                "main_region_bonus": 0,
                "approved_term_match": 0,
                "url_token_match": 0,
                "footer_penalty": -20,
                "negative_term_penalty": -35,
                "source_page_bonus_cap": 15,
                "trap_penalty": 0,
            },
            thresholds_json={"strong": 70, "weak": 35, "irrelevant": 20},
        )
    )
    ctx.record_topic_link_observation = Mock()
    module.ensure_topic_frontier_state = Mock()
    module.load_topic_profile = Mock(
        return_value=TopicProfile(
            canonical_name="Maria-sama ga Miteru",
            aliases=("マリみて",),
            transliterations=(),
            negative_terms=(),
            seed_urls=("https://example.com/start",),
            approved_terms=(),
        )
    )
    module.get_settings = Mock(return_value=SimpleNamespace(topic_profile_path="config/topic-profile.json"))

    script._record_discovered_urls(
        ctx,
        capture_id=17,
        source_url="https://example.com/start",
        html='<html><body><main><a href="/topic/maria-sama">マリみて</a></main></body></html>',
    )

    observation_score = ctx.record_topic_link_observation.call_args.kwargs["score_json"]
    assert observation_score["scorer_version"] == "topic-link-rule-v1-learned-7"
    assert observation_score["hit_score"] == 65
    assert observation_score["breakdown"]["anchor_match"] == 60
    assert observation_score["breakdown"]["surrounding_text_match"] == 5


def test_record_discovered_urls_scores_database_approved_terms_as_active_topic_terms() -> None:
    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()
    ctx.db = _ApprovedTermDb(
        [
            TopicTermCandidate(
                id=9,
                term="福沢祐巳",
                status=TopicTermApprovalStatus.APPROVED,
                evidence_json={"strong_count": 4},
            )
        ]
    )
    ctx.record_topic_link_observation = Mock()
    module.ensure_topic_frontier_state = Mock()
    module.load_topic_profile = Mock(
        return_value=TopicProfile(
            canonical_name="Maria-sama ga Miteru",
            aliases=(),
            transliterations=(),
            negative_terms=(),
            seed_urls=("https://example.com/start",),
            approved_terms=(),
        )
    )
    module.get_settings = Mock(return_value=SimpleNamespace(topic_profile_path="config/topic-profile.json"))

    script._record_discovered_urls(
        ctx,
        capture_id=17,
        source_url="https://example.com/start",
        html='<html><body><main><a href="/character/yumi">福沢祐巳</a></main></body></html>',
    )

    observation_score = ctx.record_topic_link_observation.call_args.kwargs["score_json"]
    assert observation_score["hit_score"] == 85
    assert observation_score["breakdown"]["anchor_match"] == 40
    assert observation_score["breakdown"]["surrounding_text_match"] == 25
    assert observation_score["breakdown"]["approved_term_match"] == 10
    assert observation_score["breakdown"]["main_region_bonus"] == 10


def test_record_discovered_urls_scores_source_page_topic_strength() -> None:
    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()
    source_url = Url(
        id=42,
        full_domain_id=1,
        scheme_code=1,
        method_code=1,
        path="/source",
        original_url="https://example.com/source",
    )
    ctx.db = _SourcePageScoreDb(
        source_url=source_url,
        source_state=TopicFrontierState(
            id=9,
            url_id=source_url.id,
            crawl_status="queued",
            priority_score=80,
            topic_score=80,
            uncertainty_score=20,
        ),
    )
    ctx.record_topic_link_observation = Mock()
    module.ensure_topic_frontier_state = Mock()
    module.load_topic_profile = Mock(
        return_value=TopicProfile(
            canonical_name="Maria-sama ga Miteru",
            aliases=("マリみて",),
            transliterations=(),
            negative_terms=(),
            seed_urls=("https://example.com/source",),
            approved_terms=(),
        )
    )
    module.get_settings = Mock(return_value=SimpleNamespace(topic_profile_path="config/topic-profile.json"))

    script._record_discovered_urls(
        ctx,
        capture_id=17,
        source_url="https://example.com/source",
        html='<html><body><main><a href="/plain-destination">Details</a></main></body></html>',
    )

    observation_score = ctx.record_topic_link_observation.call_args.kwargs["score_json"]
    assert observation_score["breakdown"]["source_page_bonus"] == 8
    assert observation_score["hit_score"] == 18


def test_record_discovered_urls_records_observation_url_ids_for_term_mining() -> None:
    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()
    source_url = Url(
        id=42,
        full_domain_id=1,
        scheme_code=1,
        method_code=1,
        path="/source",
        original_url="https://example.com/source",
    )
    ctx.db = _SourcePageScoreDb(
        source_url=source_url,
        source_state=TopicFrontierState(
            id=9,
            url_id=source_url.id,
            crawl_status="queued",
            priority_score=0,
            topic_score=0,
            uncertainty_score=100,
        ),
    )
    ctx.record_topic_link_observation = Mock()
    module.ensure_topic_frontier_state = Mock()
    module.load_topic_profile = Mock(
        return_value=TopicProfile(
            canonical_name="Maria-sama ga Miteru",
            aliases=(),
            transliterations=(),
            negative_terms=(),
            seed_urls=("https://example.com/source",),
            approved_terms=(),
        )
    )
    module.get_settings = Mock(return_value=SimpleNamespace(topic_profile_path="config/topic-profile.json"))

    script._record_discovered_urls(
        ctx,
        capture_id=17,
        source_url="https://example.com/source",
        html='<html><body><main><a href="/target">福沢祐巳</a></main></body></html>',
    )

    kwargs = ctx.record_topic_link_observation.call_args.kwargs
    assert kwargs["source_url_id"] == 42
    assert kwargs["target_url_id"] == 1


def test_record_network_discovered_urls_initializes_topic_frontier_state_for_ingested_urls() -> None:
    from webarchiver.capture.base import CaptureResult

    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()
    module.ensure_topic_frontier_state = Mock()
    capture_result = CaptureResult(
        request_url="https://example.com/",
        final_url="https://example.com/",
        metadata={"route_discovered_urls": ["https://cdn.example.com/app.js"]},
    )

    script._record_network_discovered_urls(ctx, capture_result, source_capture_id=7)

    module.ensure_topic_frontier_state.assert_called_once()
    kwargs = module.ensure_topic_frontier_state.call_args.kwargs
    assert kwargs["db"] is ctx.db
    assert kwargs["url_id"] == 1
    assert kwargs["discovery_depth"] == 1
    assert kwargs["discovery_source_capture_kind"] == "get"
    assert kwargs["discovery_source_capture_id"] == 7
