from __future__ import annotations

import random
from types import SimpleNamespace

import pytest

from webarchiver.ai.online_model import HashedFtrlModel, ModelPrediction
from webarchiver.candidate_discovery.config import (
    FastFeedbackProbabilities,
    policy_from_json,
)
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE, FastFeedbackLane, choose_fast_feedback
from webarchiver.candidate_discovery.fast_feedback_policy import (
    FastFeedbackProbabilityController,
)
from webarchiver.candidate_discovery.hard_filters import apply_hard_filters, normalize_url
from webarchiver.candidate_discovery.pending import PENDING_TRAINING_FEATURES, PendingTrainingFeatureCache
from webarchiver.candidate_discovery.priority import fuse_priority, ml_priority_adjustment
from webarchiver.candidate_discovery.pipeline import (
    DiscoveredUrlIngestor,
    admit_probability,
    evaluate_html_url_candidate,
    extract_html_url_candidates,
)
from webarchiver.candidate_discovery.types import (
    CandidateScore,
    DiscoveredUrlStage,
    FastFeedbackClass,
    HtmlDiscoveryContext,
    UrlCandidate,
)
from webarchiver.scoring.link_context import LinkDomContext
from webarchiver.scoring.topic_profile import TopicProfile, TopicSeedUrl


def _policy(**overrides):
    payload = {
        "version": "test",
        "auth_path_tokens": ["/login"],
        "utility_path_tokens": ["/feed"],
        "trap_path_tokens": ["/calendar"],
        "tracking_query_keys": ["utm_source"],
        "session_query_keys": ["sid"],
        **overrides,
    }
    return policy_from_json(payload)


def _feedback_probabilities(value: float) -> dict[str, float]:
    return FastFeedbackProbabilities(value, value, value).as_dict()


def _candidate(url: str, **kwargs) -> UrlCandidate:
    return UrlCandidate(
        url=url,
        source_url="https://source.example/",
        source_attr=kwargs.pop("source_attr", "href"),
        source_selector=kwargs.pop("source_selector", "a[href]"),
        raw_value=kwargs.pop("raw_value", url),
        **kwargs,
    )


def _profile() -> TopicProfile:
    return TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=(),
        transliterations=(),
        negative_terms=(),
        seed_urls=(TopicSeedUrl("https://example.com/start"),),
        approved_terms=(),
    )


class _Context:
    def __init__(self, history_class: FastFeedbackClass = FastFeedbackClass.NEW) -> None:
        self.db = object()
        self.ingested: list[tuple[str, str]] = []
        self.url_rows: list[SimpleNamespace] = []
        self.apex = SimpleNamespace(id=1, status="active")
        self.history_class = history_class

    def ingest_discovered_url(self, url: str, *, score: int, topic_score: int, uncertainty: int):
        self.ingested.append((url, "get"))
        row = SimpleNamespace(
            id=len(self.ingested),
            score=score,
            topic_score=topic_score,
            uncertainty=uncertainty,
        )
        self.url_rows.append(row)
        return DiscoveredUrlStage(
            accepted=True,
            canonical_url=url,
            url_id=row.id,
            fast_feedback_class=self.history_class,
        )

    def get_or_create_apex_domain(self, url: str):
        return self.apex


class _FixedRandom(random.Random):
    """Deterministic rng: always returns the configured value."""

    def __init__(self, value: float = 0.0) -> None:
        super().__init__(0)
        self._value = value

    def random(self) -> float:
        return self._value


# --- hard filters ------------------------------------------------------------


def test_normalize_strips_tracking_and_session_keys_and_sorts_query() -> None:
    policy = _policy()
    candidate = apply_hard_filters(
        _candidate("HTTPS://Example.COM:443/page?utm_source=x&sid=abc&b=2&a=1#frag"),
        policy,
    )
    assert candidate.decision == "accepted"
    assert candidate.url == "https://example.com/page?a=1&b=2"
    assert not hasattr(candidate, "penalty_reasons")


def test_asset_like_suffix_is_only_a_fetch_identity_detail() -> None:
    policy = _policy()
    asset = apply_hard_filters(_candidate("https://example.com/logo.png", source_attr="src"), policy)
    assert asset.decision == "accepted"
    assert not hasattr(policy, "asset_suffixes")


def test_fetch_safety_filters_do_not_create_relevance_metadata() -> None:
    policy = _policy()
    search = apply_hard_filters(_candidate("https://example.com/find?q=maria"), policy)
    assert search.decision == "accepted"
    assert not hasattr(search, "penalty_reasons")


def test_local_and_unsafe_urls_are_hard_rejected() -> None:
    policy = _policy()
    expected = {
        "http://localhost/page": "local-address",
        "http://127.0.0.1/page": "local-address",
        "http://10.1.2.3/page": "local-address",
        "http://169.254.169.254/latest/meta-data": "local-address",
        "http://[::1]/page": "local-address",
        "http://metadata.internal/x": "local-address",
        "https://user:pass@example.com/": "credentials-in-url",
        "https://bad host.example/": "malformed-host",
        "https://ho%00st.example/": "malformed-host",
        "https://192.168.0.257/": "malformed-host",
        "https://example.com/pa%2gge": "malformed-percent-encoding",
        "https://#x": "fragment-only",
        "http:///a": "missing-host",
    }
    for url, reason in expected.items():
        candidate = apply_hard_filters(_candidate(url), policy)
        assert candidate.decision == "hard_rejected", url
        assert candidate.reject_reason == reason, url

    control = apply_hard_filters(_candidate("https://example.com/a\x00b"), policy)
    assert control.reject_reason == "control-characters"

    # a fragment on a real host is just that page — fetchable, not rejected
    homepage = apply_hard_filters(_candidate("https://example.com#top"), policy)
    assert homepage.decision == "accepted"


def test_normalize_host_idna_and_global_ipv6_are_fetch_safe() -> None:
    policy = _policy()

    assert normalize_url("https://例え.テスト/path", policy) == (
        "https://xn--r8jz45g.xn--zckzah/path",
        None,
    )
    assert normalize_url("https://[2001:4860:4860::8888]/dns", policy) == (
        "https://[2001:4860:4860::8888]/dns",
        None,
    )


def test_numeric_ipv4_hosts_are_canonicalized_before_safety_checks() -> None:
    policy = _policy()

    assert normalize_url("https://0x08080808/dns", policy) == (
        "https://8.8.8.8/dns",
        None,
    )
    assert normalize_url("https://999999999/", policy) == (
        "https://59.154.201.255/",
        None,
    )
    for url in (
        "http://0x7f000001/",
        "http://0177.0.0.1/",
        "http://2130706433/",
    ):
        assert normalize_url(url, policy) == (None, "local-address")


def test_numeric_ipv4_overflow_and_invalid_components_are_rejected() -> None:
    policy = _policy()

    for url in (
        "http://0xffffffff1/",
        "https://0x100000000/test",
        "http://0x100.2.3.4/",
        "http://0x1.2.3.4.5/",
        "http://foo.1.2.3.4/",
        "http://foo.09/",
        "http://foo.0x/",
        "http://xn--ls8h.123/",
    ):
        assert normalize_url(url, policy) == (None, "malformed-host")


def test_relative_fragment_and_traps_still_hard_rejected() -> None:
    policy = _policy()
    assert normalize_url("https://example.com/#top", policy) == ("https://example.com/", None)
    assert apply_hard_filters(_candidate("https://example.com/login"), policy).reject_reason == "auth-or-account"
    assert apply_hard_filters(_candidate("https://example.com/calendar"), policy).reject_reason == "path-trap"
    assert (
        apply_hard_filters(_candidate("https://example.com/a/a/a/a/a"), policy).reject_reason == "path-repetition"
    )


# --- probability admission ----------------------------------------------------


def test_admit_probability_shape() -> None:
    assert admit_probability(60, threshold=60, floor=20) == 1.0
    assert admit_probability(100, threshold=60, floor=20) == 1.0
    assert admit_probability(19, threshold=60, floor=20) == 0.0
    assert admit_probability(40, threshold=60, floor=20) == 0.5


def test_admission_threshold_probabilistic_quota_and_floor() -> None:
    policy = _policy(admit_threshold=60, admit_floor=20, probabilistic_admit_per_page=1)
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0.0))
    ctx = _Context()
    high = _candidate("https://example.com/high")
    high.score = CandidateScore(priority_score=80)
    mid_a = _candidate("https://example.com/mid-a")
    mid_a.score = CandidateScore(priority_score=40)
    mid_b = _candidate("https://example.com/mid-b")
    mid_b.score = CandidateScore(priority_score=40)
    low = _candidate("https://example.com/low")
    low.score = CandidateScore(priority_score=5)
    rejected = _candidate("https://example.com/rejected")
    rejected.decision = "hard_rejected"
    rejected.score = CandidateScore(priority_score=99)

    admitted = ingestor._admit(ctx, [high, mid_a, mid_b, low, rejected])

    admitted_urls = {candidate.url for candidate in admitted}
    assert "https://example.com/high" in admitted_urls
    # exactly one of the two mid candidates wins the per-page quota of 1;
    # which one is up to the rng draw order, not their (equal) scores
    mids = {mid_a.admission_reason, mid_b.admission_reason}
    assert mids == {"probabilistic", "probability-quota-exhausted"}
    assert len(admitted_urls) == 2
    assert high.admission_reason == "score-threshold"
    assert low.admission_reason == "below-floor"
    assert rejected.url_id is None
    assert high.url_id is not None
    # admitted rows got their scores persisted onto the url row
    assert ctx.url_rows[0].score == 80


class _ReversingRandom(_FixedRandom):
    """Draws always succeed; shuffle deterministically reverses the sequence."""

    def shuffle(self, seq) -> None:  # type: ignore[override]
        seq.reverse()


def test_probabilistic_band_draws_in_random_order_not_by_rank() -> None:
    policy = _policy(admit_threshold=60, admit_floor=20, probabilistic_admit_per_page=1)
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_ReversingRandom(0.0))
    ctx = _Context()
    upper = _candidate("https://example.com/upper")
    upper.score = CandidateScore(priority_score=55)
    lower = _candidate("https://example.com/lower")
    lower.score = CandidateScore(priority_score=25)

    admitted = ingestor._admit(ctx, [upper, lower])

    # rank order would hand the quota to 55 every time; the shuffled draw
    # lets the low tail through, which is the whole point of the band
    assert [candidate.url for candidate in admitted] == ["https://example.com/lower"]
    assert lower.admission_reason == "probabilistic"
    assert upper.admission_reason == "probability-quota-exhausted"


def test_admission_probability_not_selected_and_safety_limit() -> None:
    policy = _policy(admit_threshold=60, admit_floor=20, probabilistic_admit_per_page=5, page_admit_safety_limit=1)
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0.99))
    ctx = _Context()
    mid = _candidate("https://example.com/mid")
    mid.score = CandidateScore(priority_score=40)
    admitted = ingestor._admit(ctx, [mid])
    assert admitted == []
    assert mid.admission_reason == "probability-not-selected"

    first = _candidate("https://example.com/a")
    first.score = CandidateScore(priority_score=90)
    second = _candidate("https://example.com/b")
    second.score = CandidateScore(priority_score=85)
    admitted = ingestor._admit(ctx, [first, second])
    assert len(admitted) == 1
    assert second.admission_reason == "safety-limit"


def test_equal_priority_safety_limit_preserves_dom_discovery_order() -> None:
    policy = _policy(
        admit_threshold=60,
        admit_floor=20,
        page_admit_safety_limit=1,
    )
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0.0))
    ctx = _Context()
    first = _candidate("https://z.example/path")
    first.score = CandidateScore(priority_score=80)
    second = _candidate("https://a.example/path")
    second.score = CandidateScore(priority_score=80)

    admitted = ingestor._admit(ctx, [first, second])

    assert admitted == [first]
    assert second.admission_reason == "safety-limit"


def test_banned_domain_never_admits() -> None:
    policy = _policy()
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0.0))
    ctx = _Context()
    ctx.apex = SimpleNamespace(id=1, status="banned")
    candidate = _candidate("https://example.com/high")
    candidate.score = CandidateScore(priority_score=90)
    assert ingestor._admit(ctx, [candidate]) == []
    assert candidate.admission_reason == "domain-gate"
    assert ctx.ingested == []


# --- end-to-end html ingest ----------------------------------------------------


def test_ingest_html_links_admits_scores_and_selects_fast_feedback() -> None:
    FAST_LANE.clear()
    policy = _policy(
        admit_threshold=10,
        admit_floor=1,
        fast_feedback_probabilities=_feedback_probabilities(1.0),
    )
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0.0))
    ctx = _Context()
    result = ingestor.ingest_html_links(
        ctx,
        source_url="https://example.com/start",
        html='<main><a href="/topic/maria">Maria-sama ga Miteru</a></main><img src="/logo.png">',
        topic_profile=_profile(),
        source_page_score=80,
    )
    assert ("https://example.com/topic/maria", "get") in ctx.ingested
    assert len(result.discovered) == 2
    assert result.fast_feedback_url_id is not None
    # the fast-feedback pick is the HTML link, never the asset
    picked = next(item for item in result.discovered if item["url_id"] == result.fast_feedback_url_id)
    assert picked["url"] == "https://example.com/topic/maria"
    assert picked["fast_feedback_class"] == "new"
    assert result.fast_feedback["reason"] == "published"
    assert result.fast_feedback["priority_class"] == "new"
    assert result.fast_feedback["probability"] == 1.0
    assert FAST_LANE.pop() == result.fast_feedback_url_id
    pending = PENDING_TRAINING_FEATURES.pop(result.fast_feedback_url_id)
    assert pending is not None
    assert 0.0 <= (pending.served_expected_reward or 0.0) <= 1.0
    assert pending.served_confidence == picked["ml_confidence"]
    # asset scored from the source page score minus the penalty
    asset = next(item for item in result.discovered if item["url"].endswith("logo.png"))
    assert asset["priority_score"] == 80 - policy.asset_cost_penalty


def test_ingest_html_links_deduplicates_canonical_variants() -> None:
    policy = _policy(
        admit_threshold=10,
        admit_floor=1,
        fast_feedback_probabilities=_feedback_probabilities(0.0),
    )
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0.0))
    ctx = _Context()
    result = ingestor.ingest_html_links(
        ctx,
        source_url="https://example.com/start",
        html='<a href="/page?utm_source=a">One</a><a href="/page">Two</a>',
        topic_profile=None,
        source_page_score=80,
    )
    assert len(result.discovered) <= 1
    duplicate = next(item for item in result.diagnostics if item["reject_reason"] == "duplicate-canonical-url")
    assert duplicate["decision"] == "hard_rejected"


def test_duplicate_url_keeps_strongest_html_structure_evidence() -> None:
    policy = _policy(
        admit_threshold=10,
        admit_floor=1,
        fast_feedback_probabilities=_feedback_probabilities(0.0),
    )
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0.0))
    ctx = _Context()

    result = ingestor.ingest_html_links(
        ctx,
        source_url="https://example.com/start",
        html=(
            '<nav><a href="/topic/same">Navigation copy</a></nav>'
            '<main><a href="/topic/same">Main copy</a></main>'
        ),
        topic_profile=None,
        source_page_score=80,
    )

    assert [item["url"] for item in result.discovered] == [
        "https://example.com/topic/same"
    ]
    admitted = next(item for item in result.diagnostics if item["admitted"])
    duplicate = next(
        item
        for item in result.diagnostics
        if item["reject_reason"] == "duplicate-canonical-url"
    )
    assert admitted["dom_region"] == "main"
    assert duplicate["dom_region"] == "nav"
    assert admitted["priority_score"] > duplicate["priority_score"]


def test_ingest_html_links_exposes_html_context_to_script_hooks() -> None:
    policy = _policy(
        admit_threshold=10,
        admit_floor=1,
        fast_feedback_probabilities=_feedback_probabilities(0.0),
    )
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0.0))
    ctx = _Context()
    observed: list[tuple[str | None, str | None, bool]] = []

    def extract(context):
        assert context.document.css_first("nav") is not None
        return extract_html_url_candidates(context)

    def evaluate(candidate, context):
        observed.append(
            (
                candidate.anchor_text,
                candidate.dom.region if candidate.dom else None,
                context.document.css_first("main") is not None,
            )
        )
        candidate = evaluate_html_url_candidate(candidate, context)
        if candidate.dom is not None and candidate.dom.region == "nav":
            candidate.decision = "script_rejected"
            candidate.reject_reason = "site-navigation"
        return candidate

    result = ingestor.ingest_html_links(
        ctx,
        source_url="https://example.com/start",
        html=(
            '<nav><a href="/topic/drop">Drop</a></nav>'
            '<main><a href="/topic/keep">Keep</a></main>'
        ),
        topic_profile=None,
        source_page_score=80,
        extract_candidates=extract,
        evaluate_candidate=evaluate,
    )

    assert [item["url"] for item in result.discovered] == [
        "https://example.com/topic/keep"
    ]
    assert observed == [("Drop", "nav", True), ("Keep", "main", True)]
    rejected = next(item for item in result.diagnostics if item["reject_reason"] == "site-navigation")
    assert rejected["decision"] == "script_rejected"


def test_ingest_network_urls_scores_as_assets_of_source_page() -> None:
    policy = _policy(admit_threshold=60, admit_floor=20)
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0.0))
    ctx = _Context()
    result = ingestor.ingest_network_urls(
        ctx,
        raw_urls=["https://cdn.example.com/app.js", "not-a-url", "https://cdn.example.com/app.js"],
        source_page_score=90,
    )
    assert len(result.discovered) == 1
    assert result.discovered[0]["priority_score"] == 90 - policy.asset_cost_penalty
    assert result.fast_feedback_url_id is None


def test_diagnostics_show_admission_stage() -> None:
    policy = _policy(
        admit_threshold=10,
        admit_floor=1,
        fast_feedback_probabilities=_feedback_probabilities(0.0),
    )
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0.0))
    ctx = _Context()
    result = ingestor.ingest_html_links(
        ctx,
        source_url="https://example.com/start",
        html='<a href="/login">Login</a><a href="/topic/x">X</a>',
        topic_profile=None,
        source_page_score=50,
    )
    blocked = next(item for item in result.diagnostics if item["url"].endswith("/login"))
    assert blocked["decision"] == "hard_rejected"
    assert blocked["steps"][1]["stage"] == "normalize_filter"
    assert blocked["steps"][2]["stage"] == "score"
    assert blocked["steps"][2]["status"] == "scored_then_rejected"
    assert blocked["steps"][2]["reason"] == "rule_ml_scored_before_safety_gate"
    assert blocked["steps"][-1]["stage"] == "admission"
    assert blocked["steps"][-1]["status"] == "not_admitted"
    admitted = next(item for item in result.diagnostics if item["url"].endswith("/topic/x"))
    assert admitted["admitted"] is True
    assert admitted["steps"][-1]["status"] == "admitted"
    assert {
        "ml_confidence",
        "ml_evidence_count",
        "ml_feature_coverage",
        "ml_channel_coverage",
        "ml_estimated_accuracy",
    } <= admitted.keys()
    assert {
        "ml_confidence",
        "ml_evidence_count",
        "ml_feature_coverage",
        "ml_channel_coverage",
        "ml_estimated_accuracy",
    } <= result.discovered[0].keys()


def test_anchor_score_and_features_ignore_url_and_link_metadata() -> None:
    policy = _policy()

    def evaluated(source_url: str, html: str) -> UrlCandidate:
        context = HtmlDiscoveryContext(
            source_url=source_url,
            html=html,
            source_page_score=80,
            topic_profile=_profile(),
            policy=policy,
        )
        [candidate] = extract_html_url_candidates(context)
        return evaluate_html_url_candidate(candidate, context)

    first = evaluated(
        "https://source-one.example/start?tracking=1",
        (
            '<main><p>Read <a href="https://target-one.example/Maria-sama?q=topic" '
            'title="Maria-sama ga Miteru" aria-label="topic" rel="nofollow">'
            "Maria-sama ga Miteru</a> coverage.</p></main>"
        ),
    )
    second = evaluated(
        "https://source-two.example/entirely/different",
        (
            '<main><p>Read <a href="https://unrelated.example/assets/random.png?campaign=2" '
            'title="unrelated" aria-label="different" rel="external">'
            "Maria-sama ga Miteru</a> coverage.</p></main>"
        ),
    )
    safety_rejected = evaluated(
        "https://source-two.example/entirely/different",
        '<main><p>Read <a href="/calendar">Maria-sama ga Miteru</a> coverage.</p></main>',
    )

    assert first.dom == second.dom
    assert first.score.relevance_score == second.score.relevance_score
    assert first.score.rule_score == second.score.rule_score
    assert first.score.feature_vector == second.score.feature_vector
    assert first.score.priority_score == second.score.priority_score
    assert safety_rejected.reject_reason == "path-trap"
    assert safety_rejected.score.relevance_score == first.score.relevance_score
    assert safety_rejected.score.rule_score == first.score.rule_score
    assert safety_rejected.score.feature_vector == first.score.feature_vector
    assert safety_rejected.score.priority_score == first.score.priority_score


# --- fast feedback -------------------------------------------------------------


def _admitted(
    url: str,
    url_id: int,
    priority: int,
    uncertainty: int = 100,
    *,
    history_class: FastFeedbackClass = FastFeedbackClass.NEW,
) -> UrlCandidate:
    candidate = _candidate(url)
    candidate.url_id = url_id
    candidate.fast_feedback_class = history_class
    candidate.score = CandidateScore(
        priority_score=priority,
        uncertainty_score=uncertainty,
        feature_vector=(1, 2, 3),
    )
    return candidate


def test_choose_fast_feedback_skips_resource_nodes_and_has_no_min_score() -> None:
    policy = _policy(fast_feedback_probabilities=_feedback_probabilities(1.0))
    anchor_with_asset_suffix = _admitted("https://example.com/app.js", 1, 0)
    resource = _admitted("https://example.com/runtime", 2, 90)
    resource.source_attr = "src"
    resource.source_selector = "script[src]"

    decision = choose_fast_feedback(
        [anchor_with_asset_suffix, resource],
        policy=policy,
        rng=_FixedRandom(0.0),
    )

    assert decision.candidate is anchor_with_asset_suffix
    assert decision.priority_class == FastFeedbackClass.NEW


def test_default_evaluation_exposes_cold_model_confidence(monkeypatch) -> None:
    policy = _policy()
    context = HtmlDiscoveryContext(
        source_url="https://source.example/start",
        html='<main><a href="/topic">Maria-sama ga Miteru</a></main>',
        source_page_score=80,
        topic_profile=_profile(),
        policy=policy,
    )
    [candidate] = extract_html_url_candidates(context)
    monkeypatch.setattr(
        "webarchiver.candidate_discovery.pipeline.predict_reward",
        lambda _features: ModelPrediction(
            expected_reward=0.5,
            confidence=0.0,
            evidence_count=0,
            feature_coverage=0.0,
            estimated_accuracy=0.0,
        ),
    )

    evaluated = evaluate_html_url_candidate(candidate, context)

    assert evaluated.score.relevance_score > 0
    assert evaluated.score.priority_score == evaluated.score.rule_score
    assert evaluated.score.uncertainty_score == 100
    assert evaluated.score.ml_confidence == 0.0
    assert evaluated.score.ml_feature_coverage == 0.0
    assert evaluated.score.ml_channel_coverage == {}
    assert evaluated.score.ml_estimated_accuracy == 0.0


def test_choose_fast_feedback_respects_probability_gate() -> None:
    policy = _policy(fast_feedback_probabilities=_feedback_probabilities(0.5))
    candidate = _admitted("https://example.com/x", 1, 50)
    decision = choose_fast_feedback([candidate], policy=policy, rng=_FixedRandom(0.9))
    assert decision.candidate is None
    assert decision.reason == "probability_rejected"


def test_fast_feedback_uses_strict_history_priority_before_weight() -> None:
    policy = _policy(fast_feedback_probabilities=_feedback_probabilities(1.0))
    fetched = _admitted(
        "https://example.com/fetched",
        1,
        100,
        history_class=FastFeedbackClass.EXISTING_FETCHED,
    )
    new = _admitted("https://example.com/new", 2, 100)
    unfetched = _admitted(
        "https://example.com/unfetched",
        3,
        1,
        history_class=FastFeedbackClass.EXISTING_UNFETCHED,
    )

    decision = choose_fast_feedback(
        [fetched, new, unfetched],
        policy=policy,
        rng=_FixedRandom(0.0),
    )

    assert decision.candidate is unfetched
    assert decision.priority_class == FastFeedbackClass.EXISTING_UNFETCHED
    assert dict(decision.eligible_counts) == {
        FastFeedbackClass.EXISTING_UNFETCHED: 1,
        FastFeedbackClass.NEW: 1,
        FastFeedbackClass.EXISTING_FETCHED: 1,
    }


def test_fast_feedback_probability_failure_never_falls_through() -> None:
    policy = _policy()
    controller = FastFeedbackProbabilityController(
        FastFeedbackProbabilities(existing_unfetched=0.0, new=1.0, existing_fetched=1.0)
    )
    unfetched = _admitted(
        "https://example.com/unfetched",
        1,
        10,
        history_class=FastFeedbackClass.EXISTING_UNFETCHED,
    )
    new = _admitted("https://example.com/new", 2, 100)

    decision = choose_fast_feedback(
        [new, unfetched],
        policy=policy,
        rng=_FixedRandom(0.0),
        probabilities=controller.snapshot(),
    )

    assert decision.candidate is None
    assert decision.reason == "probability_rejected"
    assert decision.priority_class == FastFeedbackClass.EXISTING_UNFETCHED


def test_ineligible_high_class_does_not_hide_lower_class() -> None:
    policy = _policy(fast_feedback_probabilities=_feedback_probabilities(1.0))
    unflushed = _admitted(
        "https://example.com/unflushed",
        -1,
        100,
        history_class=FastFeedbackClass.EXISTING_UNFETCHED,
    )
    new = _admitted("https://example.com/new", 2, 1)

    decision = choose_fast_feedback(
        [unflushed, new],
        policy=policy,
        rng=_FixedRandom(0.0),
    )

    assert decision.candidate is new
    assert decision.priority_class == FastFeedbackClass.NEW


def test_uncertainty_weighting_defaults_off_and_ignores_uncertainty() -> None:
    policy = _policy(fast_feedback_probabilities=_feedback_probabilities(1.0))
    assert policy.fast_feedback_uncertainty_weighting is False
    from webarchiver.candidate_discovery.fast_feedback import fast_feedback_weight

    # off: weight is priority only, uncertainty makes no difference
    assert fast_feedback_weight(_admitted("u", 1, 40, uncertainty=0), policy=policy) == 40.0
    assert fast_feedback_weight(_admitted("u", 1, 40, uncertainty=100), policy=policy) == 40.0


def test_uncertainty_weighting_on_biases_toward_uncertain_candidates() -> None:
    from webarchiver.candidate_discovery.fast_feedback import fast_feedback_weight

    policy = _policy(
        fast_feedback_probabilities=_feedback_probabilities(1.0),
        fast_feedback_uncertainty_weighting=True,
    )
    certain = _admitted("c", 1, 40, uncertainty=0)
    uncertain = _admitted("u", 2, 40, uncertainty=100)

    assert fast_feedback_weight(certain, policy=policy) == 40.0
    assert fast_feedback_weight(uncertain, policy=policy) == 80.0


def test_uncertainty_weighting_weight_floor_holds() -> None:
    from webarchiver.candidate_discovery.fast_feedback import fast_feedback_weight

    policy = _policy(
        fast_feedback_probabilities=_feedback_probabilities(1.0),
        fast_feedback_uncertainty_weighting=True,
    )
    assert fast_feedback_weight(_admitted("z", 1, 0, uncertainty=0), policy=policy) == 1.0


def test_fast_lane_push_pop_and_duplicate_rejection() -> None:
    lane = FastFeedbackLane(capacity=2)
    assert lane.push(7) is True
    assert lane.push(7) is False
    assert lane.push(8) is True
    assert lane.push(9) is False  # capacity
    assert lane.pop() == 7
    assert lane.pop() == 8
    assert lane.pop() is None


def test_fast_lane_prepare_finishes_before_id_becomes_visible() -> None:
    lane = FastFeedbackLane(capacity=1)
    observed_during_prepare: list[int | None] = []

    def prepare() -> int:
        observed_during_prepare.append(lane.pop())
        return 1

    assert lane.push(7, prepare=prepare) is True

    assert observed_during_prepare == [None]
    assert lane.pop() == 7


def test_full_fast_lane_means_no_pending_features_are_cached() -> None:
    """A full lane rejects publication without installing a pending snapshot."""
    FAST_LANE.clear()
    while FAST_LANE.push(-(FAST_LANE.size() + 1)):  # fill to capacity with sentinel ids
        pass
    policy = _policy(
        admit_threshold=10,
        admit_floor=1,
        fast_feedback_probabilities=_feedback_probabilities(1.0),
    )
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FixedRandom(0.0))
    ctx = _Context()

    result = ingestor.ingest_html_links(
        ctx,
        source_url="https://example.com/start",
        html='<a href="/topic/a">A</a>',
        topic_profile=None,
        source_page_score=80,
    )

    assert len(result.discovered) == 1
    assert result.fast_feedback_url_id is None
    admitted_id = result.discovered[0]["url_id"]
    assert PENDING_TRAINING_FEATURES.pop(admitted_id) is None
    FAST_LANE.clear()


def test_pending_training_cache_evicts_oldest_by_capacity() -> None:
    policy = _policy(max_pending_training_features=3, pending_training_ttl_seconds=60)
    cache = PendingTrainingFeatureCache(policy=policy)

    cache.put(1, x=(1,))
    cache.put(2, x=(2,))
    cache.put(3, x=(3, 3, 1))
    cache.put(4, x=(4,))

    assert cache.pop(1) is None
    assert cache.pop(2) is not None
    row = cache.pop(3)
    assert row is not None
    assert row.x == (1, 3)
    assert cache.pop(4) is not None


def test_pending_training_cache_preserves_served_prediction_snapshot() -> None:
    cache = PendingTrainingFeatureCache(policy=_policy(max_pending_training_features=3))
    cache.put(1, x=(1,), served_expected_reward=0.75, served_confidence=0.25)

    row = cache.pop(1)
    assert row is not None
    assert row.served_expected_reward == pytest.approx(0.75)
    assert row.served_confidence == pytest.approx(0.25)


def test_pending_training_cache_preserves_first_attempt_and_matches_token() -> None:
    cache = PendingTrainingFeatureCache(policy=_policy(max_pending_training_features=3))
    first = cache.put(1, x=(1,), served_expected_reward=0.75, served_confidence=0.25)

    assert first is not None
    assert cache.put(1, x=(2,), served_expected_reward=0.1, served_confidence=0.9) is None
    assert cache.pop(1, attempt_id=first.attempt_id + 1) is None
    assert cache.attempt_id(1) == first.attempt_id
    assert cache.pop(1, attempt_id=first.attempt_id) == first


# --- model ----------------------------------------------------------------------


def test_hashed_ftrl_updates_prediction_toward_reward() -> None:
    model = HashedFtrlModel(alpha=0.1, beta=1.0, l2=1.0)
    x = (17, 29)

    before = model.predict(x)
    for _ in range(8):
        model.update(x, 1.0)
    after = model.predict(x)

    assert after > before
    assert model.update_count == 8


def test_priority_fusion_is_neutral_at_cold_start_and_confidence_weighted() -> None:
    assert fuse_priority(40, 0.5, confidence=0.0, scale=40.0) == 40
    assert fuse_priority(40, 1.0, confidence=1.0, scale=40.0) == 60
    assert fuse_priority(40, 0.0, confidence=1.0, scale=40.0) == 20
    assert ml_priority_adjustment(0.75, confidence=1.0, scale=40.0) == 10.0
    assert ml_priority_adjustment(0.75, confidence=0.0, scale=40.0) == 0.0


def test_policy_clamps_floor_below_threshold() -> None:
    policy = _policy(admit_threshold=50, admit_floor=90)
    assert policy.admit_floor == 49


def test_policy_accepts_zero_floor() -> None:
    # floor 0 is a legitimate band edge: every accepted URL gets some probability
    policy = _policy(admit_threshold=50, admit_floor=0)
    assert policy.admit_floor == 0


def test_policy_rejects_removed_url_learning_fields() -> None:
    for field in ("asset_suffixes", "search_query_keys", "pending_training_per_domain"):
        payload = {
            "version": "test",
            "allowed_schemes": ["http", "https"],
            field: [],
        }

        with pytest.raises(ValueError, match="unknown URL filter policy fields"):
            policy_from_json(payload)


@pytest.mark.parametrize("value", [1.5, -0.1, float("nan"), float("inf"), "0.5", True])
def test_policy_rejects_invalid_fast_feedback_probabilities(value: object) -> None:
    probabilities: dict[str, object] = {
        "existing_unfetched": 0.9,
        "new": value,
        "existing_fetched": 0.9,
    }

    with pytest.raises(ValueError, match=r"new must be in \[0, 1\]"):
        policy_from_json({"fast_feedback_probabilities": probabilities})


def test_policy_requires_all_fast_feedback_probability_classes() -> None:
    with pytest.raises(ValueError, match="missing fields: existing_fetched"):
        policy_from_json(
            {
                "fast_feedback_probabilities": {
                    "existing_unfetched": 0.9,
                    "new": 0.9,
                }
            }
        )


# --- hashed features ---------------------------------------------------------


def test_hashed_feature_vector_includes_visible_text_and_dom_layout_channels() -> None:
    from webarchiver.candidate_discovery.features import _hash_name, hashed_feature_vector

    candidate = _candidate(
        "https://forum.example.co.uk/post/1",
        anchor_text="Next Page",
        surrounding_text="more Maria articles",
        dom=LinkDomContext.bounded(
            region="main",
            tag_path=("main", "article", "p", "a"),
            container_tag="p",
            link_position="first",
            link_count_bucket="2-3",
            container_text_length_bucket="40-159",
        ),
    )
    vector = set(hashed_feature_vector(candidate))

    assert _hash_name("anchor_word=next") in vector
    assert _hash_name("anchor_word=page") in vector
    assert _hash_name("context_word=maria") in vector
    assert _hash_name("dom_region=main") in vector
    assert _hash_name("dom_path=main/article/p/a") in vector
    assert _hash_name("container_tag=p") in vector
    assert _hash_name("link_position=first") in vector


def test_hashed_feature_vector_cjk_anchor_keeps_run_and_adds_bigrams() -> None:
    from webarchiver.candidate_discovery.features import _hash_name, hashed_feature_vector

    candidate = _candidate("https://example.com/圣母在上", anchor_text="下一页")
    vector = set(hashed_feature_vector(candidate))

    assert _hash_name("anchor_word=下一页") in vector
    assert _hash_name("anchor_ngram=下一") in vector
    assert _hash_name("anchor_ngram=一页") in vector


def test_hashed_feature_vector_caps_text_tokens_per_channel() -> None:
    from webarchiver.candidate_discovery.features import _hash_name, hashed_feature_vector

    words = " ".join(f"word{i}" for i in range(20))
    candidate = _candidate("https://example.com/p", anchor_text=words)
    vector = set(hashed_feature_vector(candidate))

    present = sum(1 for i in range(20) if _hash_name(f"anchor_word=word{i}") in vector)
    assert present == 8


def test_hashed_feature_vector_absent_text_adds_no_channel_features() -> None:
    from webarchiver.candidate_discovery.features import _hash_name, hashed_feature_vector

    bare = _candidate("https://example.com/p")
    with_text = _candidate("https://example.com/p", anchor_text="maria")

    assert set(hashed_feature_vector(bare)) != set(hashed_feature_vector(with_text))
    assert _hash_name("anchor_present=False") in set(hashed_feature_vector(bare))
    assert _hash_name("anchor_present=True") in set(hashed_feature_vector(with_text))


def test_hashed_feature_vector_normalizes_whitespace_before_presence_buckets() -> None:
    from webarchiver.candidate_discovery.features import hashed_feature_vector

    bare = _candidate("https://example.com/p")
    whitespace = _candidate(
        "https://example.com/p",
        anchor_text=" \n\t ",
        surrounding_text="   ",
    )

    assert hashed_feature_vector(whitespace) == hashed_feature_vector(bare)
