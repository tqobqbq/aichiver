from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FrontierStrategyDescriptor:
    name: str
    version: str
    ranking_factors: tuple[str, ...]
    pacing_policy: dict[str, int]
    focus_policy: dict[str, str]
    refetch_policy: dict[str, object]
    robots_policy: dict[str, object]
    rendering_policy: dict[str, object]
    evaluation_policy: dict[str, object]
    queue_policy: dict[str, object]
    audit_policy: dict[str, object]

    def to_policy_snapshot(self) -> dict[str, object]:
        return {
            "strategy_version": self.version,
            "ranking_factors": list(self.ranking_factors),
            "pacing_policy": dict(self.pacing_policy),
            "focus_policy": dict(self.focus_policy),
            "refetch_policy": dict(self.refetch_policy),
            "robots_policy": dict(self.robots_policy),
            "rendering_policy": dict(self.rendering_policy),
            "evaluation_policy": _copy_policy_value(self.evaluation_policy),
            "queue_policy": dict(self.queue_policy),
            "audit_policy": dict(self.audit_policy),
        }

    def to_audit_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "version": self.version,
            "ranking_factors": list(self.ranking_factors),
            "pacing_policy": dict(self.pacing_policy),
            "focus_policy": dict(self.focus_policy),
            "refetch_policy": dict(self.refetch_policy),
            "robots_policy": dict(self.robots_policy),
            "rendering_policy": dict(self.rendering_policy),
            "evaluation_policy": _copy_policy_value(self.evaluation_policy),
            "queue_policy": dict(self.queue_policy),
            "audit_policy": dict(self.audit_policy),
        }


DEFAULT_FRONTIER_STRATEGY = FrontierStrategyDescriptor(
    name="single-topic-best-first",
    version="single-topic-best-first-v1",
    ranking_factors=(
        "domain_eligibility",
        "suppression",
        "topic_score",
        "branch_yield_adjustment",
        "uncertainty",
        "path_priority",
        "render_hint",
    ),
    pacing_policy={
        "low_yield_single_concurrency_threshold": -50,
        "high_latency_single_concurrency_ms": 5000,
        "low_yield_cooldown_threshold": -80,
        "low_yield_cooldown_seconds": 600,
        "slow_success_cooldown_latency_ms": 10000,
        "slow_success_cooldown_seconds": 300,
        "autothrottle_enabled": 1,
        "autothrottle_target_latency_ms": 3000,
        "autothrottle_max_concurrency": 4,
        "autothrottle_min_delay_ms": 500,
        "autothrottle_max_delay_ms": 30000,
    },
    focus_policy={
        "mode": "soft-focus",
        "irrelevant_page_outlink_policy": "score",
    },
    refetch_policy={
        "source": "path_heuristics.revisit_hint",
        "rapid_revisit_seconds": 3600,
        "normal_revisit_seconds": 604800,
        "slow_revisit_seconds": 2592000,
        "rare_revisit_seconds": 7776000,
    },
    robots_policy={
        "source": "robots_policy",
        "respect_allow_disallow": True,
        "respect_crawl_delay": True,
        "respect_request_rate": True,
    },
    rendering_policy={
        "source": "path_heuristics.should_render",
        "browser_capture_mode": "conditional",
        "browser_engine": "playwright",
        "archive_proxy": "not_configured",
    },
    evaluation_policy={
        "source": "historical_frontier_attempts",
        "comparison_mode": "shadow-replay",
        "baseline_strategy_version": "single-topic-best-first-v1",
        "lookback_attempts": 500,
        "minimum_labeled_outcomes": 25,
        "metrics": [
            "topic_hit_rate",
            "capture_success_rate",
            "mean_selected_priority",
            "host_budget_block_rate",
            "duplicate_suppression_rate",
            "discovery_hit_rate",
            "mean_discovered_url_count",
            "saved_information_hit_rate",
            "mean_saved_record_count",
            "mean_structured_field_count",
            "saved_identity_evidence_hit_rate",
            "mean_saved_identity_digest_count",
            "search_index_hit_rate",
            "mean_search_index_document_count",
            "readable_search_index_hit_rate",
            "mean_readable_search_index_document_count",
            "low_noise_search_index_hit_rate",
            "mean_low_noise_search_index_document_count",
        ],
        "auto_activation": False,
    },
    queue_policy={
        "source": "runtime_projection",
        "queue_model": "projection",
        "ordering": "priority",
        "dedupe_scope": "canonical_url",
        "max_retries": 3,
        "session_pool": "not_configured",
    },
    audit_policy={
        "source": "frontier_attempts.result_json.frontier_decision_audit",
        "candidate_snapshot_profile": "compact-frontier-candidate-snapshot-v1",
        "candidate_snapshot_limit": 25,
        "candidate_snapshot_max_limit": 100,
        "decision_audit_retention_days": 30,
    },
)


_ALLOWED_EVALUATION_METRICS = {
    "topic_hit_rate",
    "capture_success_rate",
    "mean_selected_priority",
    "host_budget_block_rate",
    "duplicate_suppression_rate",
    "discovery_hit_rate",
    "mean_discovered_url_count",
    "saved_information_hit_rate",
    "mean_saved_record_count",
    "mean_structured_field_count",
    "saved_identity_evidence_hit_rate",
    "mean_saved_identity_digest_count",
    "search_index_hit_rate",
    "mean_search_index_document_count",
    "readable_search_index_hit_rate",
    "mean_readable_search_index_document_count",
    "low_noise_search_index_hit_rate",
    "mean_low_noise_search_index_document_count",
}

_ALLOWED_RANKING_FACTORS = set(DEFAULT_FRONTIER_STRATEGY.ranking_factors)


def _copy_policy_value(value: dict[str, object]) -> dict[str, object]:
    copied: dict[str, object] = {}
    for key, item in value.items():
        copied[key] = list(item) if isinstance(item, list) else item
    return copied


def frontier_strategy_descriptor(name: str | None) -> FrontierStrategyDescriptor:
    if name in {None, "", DEFAULT_FRONTIER_STRATEGY.name}:
        return DEFAULT_FRONTIER_STRATEGY
    return FrontierStrategyDescriptor(
        name=str(name),
        version=f"{name}-unversioned",
        ranking_factors=DEFAULT_FRONTIER_STRATEGY.ranking_factors,
        pacing_policy=dict(DEFAULT_FRONTIER_STRATEGY.pacing_policy),
        focus_policy=dict(DEFAULT_FRONTIER_STRATEGY.focus_policy),
        refetch_policy=dict(DEFAULT_FRONTIER_STRATEGY.refetch_policy),
        robots_policy=dict(DEFAULT_FRONTIER_STRATEGY.robots_policy),
        rendering_policy=dict(DEFAULT_FRONTIER_STRATEGY.rendering_policy),
        evaluation_policy=_copy_policy_value(DEFAULT_FRONTIER_STRATEGY.evaluation_policy),
        queue_policy=dict(DEFAULT_FRONTIER_STRATEGY.queue_policy),
        audit_policy=dict(DEFAULT_FRONTIER_STRATEGY.audit_policy),
    )


def frontier_strategy_descriptor_from_json(
    *,
    name: str,
    version: str,
    descriptor_json: dict | None,
) -> FrontierStrategyDescriptor:
    descriptor_json = descriptor_json or {}
    ranking_factors = descriptor_json.get("ranking_factors")
    if (
        not isinstance(ranking_factors, list)
        or not ranking_factors
        or not all(isinstance(item, str) and item.strip() in _ALLOWED_RANKING_FACTORS for item in ranking_factors)
        or len(set(ranking_factors)) != len(ranking_factors)
    ):
        ranking_factors = list(DEFAULT_FRONTIER_STRATEGY.ranking_factors)
    pacing_policy = dict(DEFAULT_FRONTIER_STRATEGY.pacing_policy)
    raw_pacing_policy = descriptor_json.get("pacing_policy")
    if isinstance(raw_pacing_policy, dict):
        for key, value in raw_pacing_policy.items():
            if key in pacing_policy:
                try:
                    pacing_policy[key] = int(value)
                except (TypeError, ValueError):
                    continue
    focus_policy = dict(DEFAULT_FRONTIER_STRATEGY.focus_policy)
    raw_focus_policy = descriptor_json.get("focus_policy")
    if isinstance(raw_focus_policy, dict):
        mode = raw_focus_policy.get("mode")
        outlink_policy = raw_focus_policy.get("irrelevant_page_outlink_policy")
        if mode in {"soft-focus", "hard-focus"}:
            focus_policy["mode"] = mode
        if outlink_policy in {"score", "discard"}:
            focus_policy["irrelevant_page_outlink_policy"] = outlink_policy
    refetch_policy = dict(DEFAULT_FRONTIER_STRATEGY.refetch_policy)
    raw_refetch_policy = descriptor_json.get("refetch_policy")
    if isinstance(raw_refetch_policy, dict):
        source = raw_refetch_policy.get("source")
        if isinstance(source, str) and source:
            refetch_policy["source"] = source
        for key in (
            "rapid_revisit_seconds",
            "normal_revisit_seconds",
            "slow_revisit_seconds",
            "rare_revisit_seconds",
        ):
            value = raw_refetch_policy.get(key)
            if value is None:
                continue
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                continue
            if parsed > 0:
                refetch_policy[key] = parsed
    robots_policy = dict(DEFAULT_FRONTIER_STRATEGY.robots_policy)
    raw_robots_policy = descriptor_json.get("robots_policy")
    if isinstance(raw_robots_policy, dict):
        source = raw_robots_policy.get("source")
        if isinstance(source, str) and source:
            robots_policy["source"] = source
        for key in ("respect_crawl_delay", "respect_request_rate"):
            value = raw_robots_policy.get(key)
            if isinstance(value, bool):
                robots_policy[key] = value
    rendering_policy = dict(DEFAULT_FRONTIER_STRATEGY.rendering_policy)
    raw_rendering_policy = descriptor_json.get("rendering_policy")
    if isinstance(raw_rendering_policy, dict):
        source = raw_rendering_policy.get("source")
        if isinstance(source, str) and source:
            rendering_policy["source"] = source
        browser_capture_mode = raw_rendering_policy.get("browser_capture_mode")
        if browser_capture_mode in {"conditional", "always", "never"}:
            rendering_policy["browser_capture_mode"] = browser_capture_mode
        browser_engine = raw_rendering_policy.get("browser_engine")
        if browser_engine in {"playwright"}:
            rendering_policy["browser_engine"] = browser_engine
        archive_proxy = raw_rendering_policy.get("archive_proxy")
        if archive_proxy in {"not_configured", "warcprox"}:
            rendering_policy["archive_proxy"] = archive_proxy
    evaluation_policy = _copy_policy_value(DEFAULT_FRONTIER_STRATEGY.evaluation_policy)
    raw_evaluation_policy = descriptor_json.get("evaluation_policy")
    if isinstance(raw_evaluation_policy, dict):
        source = raw_evaluation_policy.get("source")
        if isinstance(source, str) and source:
            evaluation_policy["source"] = source
        comparison_mode = raw_evaluation_policy.get("comparison_mode")
        if comparison_mode in {"shadow-replay", "offline-scorecard"}:
            evaluation_policy["comparison_mode"] = comparison_mode
        baseline_strategy_version = raw_evaluation_policy.get("baseline_strategy_version")
        if isinstance(baseline_strategy_version, str) and baseline_strategy_version:
            evaluation_policy["baseline_strategy_version"] = baseline_strategy_version
        for key in ("lookback_attempts", "minimum_labeled_outcomes"):
            value = raw_evaluation_policy.get(key)
            if value is None:
                continue
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                continue
            if parsed > 0:
                evaluation_policy[key] = parsed
        metrics = raw_evaluation_policy.get("metrics")
        if isinstance(metrics, list) and metrics and all(
            isinstance(item, str) and item in _ALLOWED_EVALUATION_METRICS for item in metrics
        ):
            evaluation_policy["metrics"] = list(dict.fromkeys(metrics))
        auto_activation = raw_evaluation_policy.get("auto_activation")
        if isinstance(auto_activation, bool):
            evaluation_policy["auto_activation"] = auto_activation
    queue_policy = dict(DEFAULT_FRONTIER_STRATEGY.queue_policy)
    raw_queue_policy = descriptor_json.get("queue_policy")
    if isinstance(raw_queue_policy, dict):
        source = raw_queue_policy.get("source")
        if isinstance(source, str) and source:
            queue_policy["source"] = source
        queue_model = raw_queue_policy.get("queue_model")
        if queue_model in {"projection", "durable_request_queue"}:
            queue_policy["queue_model"] = queue_model
        ordering = raw_queue_policy.get("ordering")
        if ordering in {"priority", "fifo", "lifo"}:
            queue_policy["ordering"] = ordering
        dedupe_scope = raw_queue_policy.get("dedupe_scope")
        if dedupe_scope in {"canonical_url", "none"}:
            queue_policy["dedupe_scope"] = dedupe_scope
        max_retries = raw_queue_policy.get("max_retries")
        if max_retries is not None and not isinstance(max_retries, bool):
            try:
                parsed = int(max_retries)
            except (TypeError, ValueError):
                parsed = 0
            if parsed > 0:
                queue_policy["max_retries"] = parsed
        session_pool = raw_queue_policy.get("session_pool")
        if session_pool in {"not_configured", "host_scoped", "domain_scoped"}:
            queue_policy["session_pool"] = session_pool
    audit_policy = dict(DEFAULT_FRONTIER_STRATEGY.audit_policy)
    raw_audit_policy = descriptor_json.get("audit_policy")
    if isinstance(raw_audit_policy, dict):
        source = raw_audit_policy.get("source")
        if isinstance(source, str) and source:
            audit_policy["source"] = source
        profile = raw_audit_policy.get("candidate_snapshot_profile")
        if profile == "compact-frontier-candidate-snapshot-v1":
            audit_policy["candidate_snapshot_profile"] = profile
        for key in ("candidate_snapshot_limit", "candidate_snapshot_max_limit", "decision_audit_retention_days"):
            value = raw_audit_policy.get(key)
            if value is None or isinstance(value, bool):
                continue
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                continue
            if parsed > 0:
                audit_policy[key] = parsed
        if int(audit_policy["candidate_snapshot_limit"]) > int(audit_policy["candidate_snapshot_max_limit"]):
            audit_policy["candidate_snapshot_limit"] = int(audit_policy["candidate_snapshot_max_limit"])
    return FrontierStrategyDescriptor(
        name=name or DEFAULT_FRONTIER_STRATEGY.name,
        version=version or DEFAULT_FRONTIER_STRATEGY.version,
        ranking_factors=tuple(ranking_factors),
        pacing_policy=pacing_policy,
        focus_policy=focus_policy,
        refetch_policy=refetch_policy,
        robots_policy=robots_policy,
        rendering_policy=rendering_policy,
        evaluation_policy=evaluation_policy,
        queue_policy=queue_policy,
        audit_policy=audit_policy,
    )


def validate_frontier_strategy_descriptor_json(descriptor_json: dict | None) -> None:
    if descriptor_json is None:
        return
    if not isinstance(descriptor_json, dict):
        raise ValueError("invalid frontier strategy descriptor: descriptor must be an object")

    if "ranking_factors" in descriptor_json:
        ranking_factors = descriptor_json["ranking_factors"]
        if (
            not isinstance(ranking_factors, list)
            or not ranking_factors
            or not all(isinstance(item, str) and item.strip() for item in ranking_factors)
        ):
            raise ValueError("invalid frontier strategy descriptor: ranking_factors must be a non-empty string list")
        for item in ranking_factors:
            if item not in _ALLOWED_RANKING_FACTORS:
                raise ValueError(f"invalid frontier strategy descriptor: unknown ranking factor {item}")
        if len(set(ranking_factors)) != len(ranking_factors):
            raise ValueError("invalid frontier strategy descriptor: ranking_factors must not contain duplicates")

    if "focus_policy" in descriptor_json:
        focus_policy = descriptor_json["focus_policy"]
        if not isinstance(focus_policy, dict):
            raise ValueError("invalid frontier strategy descriptor: focus_policy must be an object")
        allowed_keys = {"mode", "irrelevant_page_outlink_policy"}
        for key in focus_policy:
            if key not in allowed_keys:
                raise ValueError(f"invalid frontier strategy descriptor: unknown focus_policy key {key}")
        mode = focus_policy.get("mode", DEFAULT_FRONTIER_STRATEGY.focus_policy["mode"])
        outlink_policy = focus_policy.get(
            "irrelevant_page_outlink_policy",
            DEFAULT_FRONTIER_STRATEGY.focus_policy["irrelevant_page_outlink_policy"],
        )
        if mode not in {"soft-focus", "hard-focus"}:
            raise ValueError("invalid frontier strategy descriptor: focus_policy.mode must be soft-focus or hard-focus")
        expected_outlink_policy = "discard" if mode == "hard-focus" else "score"
        if outlink_policy != expected_outlink_policy:
            raise ValueError(
                "invalid frontier strategy descriptor: "
                f"focus_policy.irrelevant_page_outlink_policy must be {expected_outlink_policy} for {mode}"
            )

    if "refetch_policy" in descriptor_json:
        refetch_policy = descriptor_json["refetch_policy"]
        if not isinstance(refetch_policy, dict):
            raise ValueError("invalid frontier strategy descriptor: refetch_policy must be an object")
        allowed_keys = set(DEFAULT_FRONTIER_STRATEGY.refetch_policy)
        interval_keys = {
            "rapid_revisit_seconds",
            "normal_revisit_seconds",
            "slow_revisit_seconds",
            "rare_revisit_seconds",
        }
        for key, value in refetch_policy.items():
            if key not in allowed_keys:
                raise ValueError(f"invalid frontier strategy descriptor: unknown refetch_policy key {key}")
            if key == "source":
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("invalid frontier strategy descriptor: refetch_policy.source must be non-empty")
                continue
            if key in interval_keys:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError(f"invalid frontier strategy descriptor: refetch_policy.{key} must be an integer")
                if value <= 0:
                    raise ValueError(f"invalid frontier strategy descriptor: refetch_policy.{key} must be positive")

    if "robots_policy" in descriptor_json:
        robots_policy = descriptor_json["robots_policy"]
        if not isinstance(robots_policy, dict):
            raise ValueError("invalid frontier strategy descriptor: robots_policy must be an object")
        allowed_keys = set(DEFAULT_FRONTIER_STRATEGY.robots_policy)
        for key, value in robots_policy.items():
            if key not in allowed_keys:
                raise ValueError(f"invalid frontier strategy descriptor: unknown robots_policy key {key}")
            if key == "source":
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("invalid frontier strategy descriptor: robots_policy.source must be non-empty")
                continue
            if key == "respect_allow_disallow" and value is not True:
                raise ValueError(
                    "invalid frontier strategy descriptor: robots_policy.respect_allow_disallow must be true"
                )
            if not isinstance(value, bool):
                raise ValueError(f"invalid frontier strategy descriptor: robots_policy.{key} must be a boolean")

    if "rendering_policy" in descriptor_json:
        rendering_policy = descriptor_json["rendering_policy"]
        if not isinstance(rendering_policy, dict):
            raise ValueError("invalid frontier strategy descriptor: rendering_policy must be an object")
        allowed_keys = set(DEFAULT_FRONTIER_STRATEGY.rendering_policy)
        for key, value in rendering_policy.items():
            if key not in allowed_keys:
                raise ValueError(f"invalid frontier strategy descriptor: unknown rendering_policy key {key}")
            if key == "source":
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("invalid frontier strategy descriptor: rendering_policy.source must be non-empty")
                continue
            if key == "browser_capture_mode":
                if value not in {"conditional", "always", "never"}:
                    raise ValueError(
                        "invalid frontier strategy descriptor: "
                        "rendering_policy.browser_capture_mode must be conditional, always, or never"
                    )
                continue
            if key == "browser_engine":
                if value not in {"playwright"}:
                    raise ValueError(
                        "invalid frontier strategy descriptor: rendering_policy.browser_engine must be playwright"
                    )
                continue
            if key == "archive_proxy" and value not in {"not_configured", "warcprox"}:
                raise ValueError(
                    "invalid frontier strategy descriptor: rendering_policy.archive_proxy must be not_configured or warcprox"
                )

    if "evaluation_policy" in descriptor_json:
        evaluation_policy = descriptor_json["evaluation_policy"]
        if not isinstance(evaluation_policy, dict):
            raise ValueError("invalid frontier strategy descriptor: evaluation_policy must be an object")
        allowed_keys = set(DEFAULT_FRONTIER_STRATEGY.evaluation_policy)
        for key, value in evaluation_policy.items():
            if key not in allowed_keys:
                raise ValueError(f"invalid frontier strategy descriptor: unknown evaluation_policy key {key}")
            if key in {"source", "baseline_strategy_version"}:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"invalid frontier strategy descriptor: evaluation_policy.{key} must be non-empty")
                continue
            if key == "comparison_mode":
                if value not in {"shadow-replay", "offline-scorecard"}:
                    raise ValueError(
                        "invalid frontier strategy descriptor: "
                        "evaluation_policy.comparison_mode must be shadow-replay or offline-scorecard"
                    )
                continue
            if key in {"lookback_attempts", "minimum_labeled_outcomes"}:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError(f"invalid frontier strategy descriptor: evaluation_policy.{key} must be an integer")
                if value <= 0:
                    raise ValueError(f"invalid frontier strategy descriptor: evaluation_policy.{key} must be positive")
                continue
            if key == "metrics":
                if (
                    not isinstance(value, list)
                    or not value
                    or not all(isinstance(item, str) and item in _ALLOWED_EVALUATION_METRICS for item in value)
                ):
                    raise ValueError(
                        "invalid frontier strategy descriptor: evaluation_policy.metrics must be known non-empty metrics"
                    )
                continue
            if key == "auto_activation" and not isinstance(value, bool):
                raise ValueError(
                    "invalid frontier strategy descriptor: evaluation_policy.auto_activation must be a boolean"
                )

    if "queue_policy" in descriptor_json:
        queue_policy = descriptor_json["queue_policy"]
        if not isinstance(queue_policy, dict):
            raise ValueError("invalid frontier strategy descriptor: queue_policy must be an object")
        allowed_keys = set(DEFAULT_FRONTIER_STRATEGY.queue_policy)
        for key, value in queue_policy.items():
            if key not in allowed_keys:
                raise ValueError(f"invalid frontier strategy descriptor: unknown queue_policy key {key}")
            if key == "source":
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("invalid frontier strategy descriptor: queue_policy.source must be non-empty")
                continue
            if key == "queue_model":
                if value not in {"projection", "durable_request_queue"}:
                    raise ValueError(
                        "invalid frontier strategy descriptor: "
                        "queue_policy.queue_model must be projection or durable_request_queue"
                    )
                continue
            if key == "ordering":
                if value not in {"priority", "fifo", "lifo"}:
                    raise ValueError(
                        "invalid frontier strategy descriptor: queue_policy.ordering must be priority, fifo, or lifo"
                    )
                continue
            if key == "dedupe_scope":
                if value not in {"canonical_url", "none"}:
                    raise ValueError(
                        "invalid frontier strategy descriptor: queue_policy.dedupe_scope must be canonical_url or none"
                    )
                continue
            if key == "max_retries":
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError("invalid frontier strategy descriptor: queue_policy.max_retries must be an integer")
                if value <= 0:
                    raise ValueError("invalid frontier strategy descriptor: queue_policy.max_retries must be positive")
                continue
            if key == "session_pool" and value not in {"not_configured", "host_scoped", "domain_scoped"}:
                raise ValueError(
                    "invalid frontier strategy descriptor: "
                    "queue_policy.session_pool must be not_configured, host_scoped, or domain_scoped"
                )

    if "audit_policy" in descriptor_json:
        audit_policy = descriptor_json["audit_policy"]
        if not isinstance(audit_policy, dict):
            raise ValueError("invalid frontier strategy descriptor: audit_policy must be an object")
        allowed_keys = set(DEFAULT_FRONTIER_STRATEGY.audit_policy)
        for key, value in audit_policy.items():
            if key not in allowed_keys:
                raise ValueError(f"invalid frontier strategy descriptor: unknown audit_policy key {key}")
            if key == "source":
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("invalid frontier strategy descriptor: audit_policy.source must be non-empty")
                continue
            if key == "candidate_snapshot_profile":
                if value != "compact-frontier-candidate-snapshot-v1":
                    raise ValueError(
                        "invalid frontier strategy descriptor: "
                        "audit_policy.candidate_snapshot_profile must be compact-frontier-candidate-snapshot-v1"
                    )
                continue
            if key in {
                "candidate_snapshot_limit",
                "candidate_snapshot_max_limit",
                "decision_audit_retention_days",
            }:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError(f"invalid frontier strategy descriptor: audit_policy.{key} must be an integer")
                if value <= 0:
                    raise ValueError(f"invalid frontier strategy descriptor: audit_policy.{key} must be positive")

    if "pacing_policy" not in descriptor_json:
        return
    pacing_policy = descriptor_json["pacing_policy"]
    if not isinstance(pacing_policy, dict):
        raise ValueError("invalid frontier strategy descriptor: pacing_policy must be an object")

    allowed_keys = set(DEFAULT_FRONTIER_STRATEGY.pacing_policy)
    threshold_keys = {
        "low_yield_single_concurrency_threshold",
        "low_yield_cooldown_threshold",
    }
    for key, value in pacing_policy.items():
        if key not in allowed_keys:
            raise ValueError(f"invalid frontier strategy descriptor: unknown pacing_policy key {key}")
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"invalid frontier strategy descriptor: pacing_policy.{key} must be an integer")
        if key in threshold_keys:
            if value < -100 or value > 100:
                raise ValueError(
                    f"invalid frontier strategy descriptor: pacing_policy.{key} must be between -100 and 100"
                )
            continue
        if value < 0:
            raise ValueError(f"invalid frontier strategy descriptor: pacing_policy.{key} must be non-negative")
