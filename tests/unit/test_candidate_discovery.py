from __future__ import annotations

from types import SimpleNamespace

from webarchiver.candidate_discovery.config import policy_from_json
from webarchiver.candidate_discovery.exploration import choose_probe
from webarchiver.candidate_discovery.hard_filters import apply_hard_filters
from webarchiver.ai.online_model import HashedFtrlModel
from webarchiver.candidate_discovery.pending import PendingProbeFeatureCache
from webarchiver.candidate_discovery.pipeline import DiscoveredUrlIngestor
from webarchiver.candidate_discovery.types import CandidateScore, UrlCandidate
from webarchiver.scoring.topic_profile import TopicProfile, TopicSeedUrl
from webarchiver.scoring.topic_scorer_versions import DEFAULT_TOPIC_SCORER_PARAMETERS


def _policy(**overrides):
    payload = {
        "version": "test",
        "asset_suffixes": [".png", ".js"],
        "auth_path_tokens": ["/login"],
        "utility_path_tokens": ["/feed"],
        "trap_path_tokens": ["/calendar"],
        "search_query_keys": ["q"],
        "tracking_query_keys": ["utm_source"],
        "session_query_keys": ["sid"],
        "accepted_per_page_limit": 10,
        "probe_probability": 0.0,
        **overrides,
    }
    return policy_from_json(payload)


def test_hard_filter_normalizes_tracking_query_and_rejects_assets() -> None:
    policy = _policy()
    candidate = apply_hard_filters(
        UrlCandidate(
            url="HTTPS://Example.COM:443/page?utm_source=x&b=2&a=1#frag",
            source_url="https://source.example/",
            source_attr="href",
            source_selector="a[href]",
            raw_value="/page",
        ),
        policy,
    )

    assert candidate.decision == "accepted"
    assert candidate.url == "https://example.com/page?a=1&b=2"

    asset = apply_hard_filters(
        UrlCandidate(
            url="https://example.com/logo.png",
            source_url="https://source.example/",
            source_attr="img",
            source_selector="img[src]",
            raw_value="/logo.png",
        ),
        policy,
    )

    assert asset.decision == "hard_rejected"
    assert asset.reject_reason == "non-html-asset"


def test_discovery_ingestor_ingests_accepted_and_probe() -> None:
    policy = _policy(probe_probability=1.0)
    ctx = _Context()
    calls = []

    def ensure_state(**kwargs):
        calls.append(kwargs)

    ingestor = DiscoveredUrlIngestor(policy=policy, rng=_FirstRandom(), ensure_frontier_state_fn=ensure_state)
    result = ingestor.ingest_html_links(
        ctx,
        capture_id=7,
        source_url="https://example.com/start",
        html='<main><a href="/topic/maria">Maria-sama ga Miteru</a></main><img src="/logo.png">',
        topic_profile=TopicProfile(
            canonical_name="Maria-sama ga Miteru",
            aliases=(),
            transliterations=(),
            negative_terms=(),
            seed_urls=(TopicSeedUrl("https://example.com/start"),),
            approved_terms=(),
        ),
        scorer_parameters=DEFAULT_TOPIC_SCORER_PARAMETERS,
        source_page_score=0,
    )

    assert ("https://example.com/topic/maria", "get") in ctx.ingested
    assert result.probe_url_id == 1
    assert calls[0]["url_id"] == 1
    assert calls[0]["priority_score"] > 0


def test_pending_probe_cache_evicts_by_domain_and_ttl() -> None:
    policy = _policy(max_pending_probe_features=3, max_pending_per_domain=1, pending_ttl_seconds=1)
    cache = PendingProbeFeatureCache(policy=policy)

    cache.put(1, apex_domain_id=1, x={1: 1.0})
    cache.put(2, apex_domain_id=1, x={2: 1.0})
    cache.put(3, apex_domain_id=2, x={3: 1.0})

    assert cache.pop(1) is None
    assert cache.pop(2) is not None
    assert cache.pop(3) is not None


def test_weighted_probe_can_sample_bounded_hard_rejected_candidate() -> None:
    policy = _policy(probe_probability=1.0, accepted_per_page_limit=1)
    hard = UrlCandidate(
        url="https://example.com/logo.png",
        source_url="https://example.com/start",
        source_attr="src",
        source_selector="img[src]",
        raw_value="/logo.png",
        decision="hard_rejected",
        reject_reason="non-html-asset",
        suggested_priority=25,
        score=CandidateScore(priority_score=250),
    )

    probe = choose_probe([hard], policy=policy, rng=_FirstRandom())

    assert probe is hard


def test_hashed_ftrl_updates_prediction_toward_reward() -> None:
    model = HashedFtrlModel(alpha=0.1, beta=1.0, l2=1.0)
    x = {17: 1.0, 29: 0.5}

    before = model.predict(x)
    for _ in range(8):
        model.update(x, 1.0)
    after = model.predict(x)

    assert after > before


def test_frontier_admission_respects_domain_and_cached_robots_policy() -> None:
    policy = _policy()
    ctx = _Context()
    ctx.apex = SimpleNamespace(
        id=1,
        status="active",
        notes_json={"robots_txt_body": "User-agent: *\nDisallow: /blocked\n"},
    )
    calls = []
    ingestor = DiscoveredUrlIngestor(policy=policy, ensure_frontier_state_fn=lambda **kwargs: calls.append(kwargs))

    result = ingestor.ingest_html_links(
        ctx,
        capture_id=7,
        source_url="https://example.com/start",
        html='<a href="/allowed">Allowed</a><a href="/blocked/page">Blocked</a>',
        topic_profile=None,
        scorer_parameters=DEFAULT_TOPIC_SCORER_PARAMETERS,
        source_page_score=0,
    )

    assert ctx.ingested == [("https://example.com/allowed", "get"), ("https://example.com/blocked/page", "get")]
    assert [call["url_id"] for call in calls] == [1]
    assert [item["url"] for item in result.discovered] == ["https://example.com/allowed"]
    assert result.accepted_count == 1


def test_discovery_ingestor_emits_stepwise_diagnostics() -> None:
    policy = _policy()
    ctx = _Context()
    ingestor = DiscoveredUrlIngestor(policy=policy, ensure_frontier_state_fn=lambda **kwargs: None)

    result = ingestor.ingest_html_links(
        ctx,
        capture_id=7,
        source_url="https://example.com/start",
        html='<a href="/blocked/page">Blocked</a><img src="/logo.png">',
        topic_profile=None,
        scorer_parameters=DEFAULT_TOPIC_SCORER_PARAMETERS,
        source_page_score=0,
    )

    blocked = next(item for item in result.diagnostics if item["url"] == "https://example.com/logo.png")
    assert blocked["decision"] == "hard_rejected"
    assert blocked["reject_reason"] == "non-html-asset"
    assert blocked["steps"][1]["stage"] == "normalize_filter"
    assert blocked["steps"][1]["reason"] == "non-html-asset"
    assert blocked["steps"][-1]["stage"] == "frontier_admission"
    assert blocked["steps"][-1]["reason"] == "non-html-asset"


class _Context:
    def __init__(self) -> None:
        self.db = object()
        self.ingested: list[tuple[str, str]] = []
        self.apex = SimpleNamespace(id=1, status="active")

    def ingest_discovered_url(self, url: str, method_name: str = "get"):
        self.ingested.append((url, method_name))
        return SimpleNamespace(id=len(self.ingested))

    def get_or_create_apex_domain(self, url: str):
        return self.apex


class _FirstRandom:
    def random(self) -> float:
        return 0.0

    def betavariate(self, alpha: float, beta: float) -> float:
        _ = alpha, beta
        return 0.0
