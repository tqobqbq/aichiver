from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any


RUNBOOK_ACTIONS = {
    "sampled_ready_queue_rows": {
        "recommended_action": "scale_or_unblock_frontier_ready_queue_consumers",
        "operator_steps": [
            "run_frontier_ready_queue_lag_profile",
            "run_frontier_ready_queue_claim_pressure_profile",
            "compare_frontier_worker_daemon_count_with_ready_queue_pressure",
        ],
        "related_cli": [
            "frontier-worker-daemon",
        ],
        "related_api": [
            "GET /api/frontier/ready-queue/lag-profile",
            "GET /api/frontier/ready-queue/claim-pressure-profile",
        ],
    },
    "oldest_ready_queue_lag_seconds": {
        "recommended_action": "prioritize_oldest_ready_queue_backlog",
        "operator_steps": [
            "run_frontier_ready_queue_lag_profile_with_shard_filter",
            "review_shard_and_ready_bucket_profiles",
            "check_host_budget_or_worker_lease_pressure_before_scaling",
        ],
        "related_cli": [
            "frontier-worker-daemon",
        ],
        "related_api": [
            "GET /api/frontier/ready-queue/lag-profile",
            "GET /api/frontier/worker-leases/liveness-profile",
        ],
    },
    "ready_queue_lag_sample_truncated": {
        "recommended_action": "narrow_or_increase_ready_queue_lag_sample_before_acting",
        "operator_steps": [
            "rerun_frontier_ready_queue_lag_profile_with_higher_limit",
            "rerun_frontier_ready_queue_lag_profile_per_shard",
            "avoid_treating_bounded_sample_as_exact_queue_depth",
        ],
        "related_cli": [
            "frontier-worker-daemon",
        ],
        "related_api": [
            "GET /api/frontier/ready-queue/lag-profile",
            "GET /api/frontier/ready-queue/lag-alert-profile",
        ],
    },
}


def profile(
    rows: list[Any],
    *,
    limit: int,
    shard_id: int | None,
    ready_at_lte: datetime,
    sample_truncated: bool,
) -> dict[str, object]:
    profile_now = _aware_datetime(ready_at_lte)
    ready_times = [_aware_datetime(row.ready_at) for row in rows if row.ready_at is not None]
    oldest_ready_at = min(ready_times) if ready_times else None
    newest_ready_at = max(ready_times) if ready_times else None
    shard_profiles = _shard_profiles(rows, profile_now, limit=limit)
    bucket_profiles = _bucket_profiles(rows, profile_now, limit=limit)
    return {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-profile-v1",
        "source": "frontier_ready_queue",
        "limit": limit,
        "shard_id": shard_id,
        "ready_at_lte": profile_now.isoformat(),
        "ready_row_sample_limit": limit,
        "ready_row_sample_count": len(rows),
        "ready_row_sample_truncated": sample_truncated,
        "oldest_ready_at": oldest_ready_at.isoformat() if oldest_ready_at is not None else None,
        "newest_ready_at": newest_ready_at.isoformat() if newest_ready_at is not None else None,
        "oldest_ready_lag_seconds": _ready_lag_seconds(profile_now, oldest_ready_at),
        "newest_ready_lag_seconds": _ready_lag_seconds(profile_now, newest_ready_at),
        "status_counts": dict(sorted(Counter(str(row.crawl_status) for row in rows).items())),
        "shard_profile_limit": limit,
        "shard_profile_count": len(shard_profiles),
        "shard_profiles_truncated": len(shard_profiles) < len({int(row.shard_id) for row in rows}),
        "shard_profiles": shard_profiles,
        "ready_bucket_profile_limit": limit,
        "ready_bucket_profile_count": len(bucket_profiles),
        "ready_bucket_profiles_truncated": len(bucket_profiles)
        < len({(int(row.shard_id), int(row.ready_bucket)) for row in rows}),
        "ready_bucket_profiles": bucket_profiles,
        "limitations": [
            "compact_profile_only",
            "bounded_ready_rows_only",
            "not_exact_queue_depth",
            "not_throughput_metric",
            "not_worker_lease",
            "raw_urls_not_returned",
        ],
    }


def alert_profile(
    lag_profile: dict[str, object],
    *,
    ready_row_sample_count_warning_threshold: int = 1,
    ready_row_sample_count_critical_threshold: int = 10_000,
    oldest_ready_lag_warning_seconds: int = 300,
    oldest_ready_lag_critical_seconds: int = 1800,
    ready_row_sample_truncated_warning_threshold: int = 1,
    ready_row_sample_truncated_critical_threshold: int = 1,
) -> dict[str, object]:
    thresholds = validate_alert_thresholds(
        ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
        ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
        oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
        oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
        ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
        ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
    )
    sampled_ready_rows = int(lag_profile["ready_row_sample_count"])
    oldest_ready_lag_seconds = int(lag_profile.get("oldest_ready_lag_seconds") or 0)
    ready_row_sample_truncated = 1 if lag_profile.get("ready_row_sample_truncated") is True else 0
    alert_specs = [
        (
            "sampled_ready_queue_rows",
            sampled_ready_rows,
            ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold,
        ),
        (
            "oldest_ready_queue_lag_seconds",
            oldest_ready_lag_seconds,
            oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds,
        ),
        (
            "ready_queue_lag_sample_truncated",
            ready_row_sample_truncated,
            ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold,
        ),
    ]
    severity_order = {"ok": 0, "warning": 1, "critical": 2}
    alert_status = "ok"
    alert_counts = {"ok": 0, "warning": 0, "critical": 0}
    alerts: list[dict[str, object]] = []
    for alert_name, observed_value, warning_threshold, critical_threshold in alert_specs:
        severity = _severity_for_thresholds(
            observed_value,
            warning_threshold=warning_threshold,
            critical_threshold=critical_threshold,
        )
        alert_counts[severity] += 1
        if severity_order[severity] > severity_order[alert_status]:
            alert_status = severity
        alerts.append(
            {
                "alert_name": alert_name,
                "severity": severity,
                "observed_value": observed_value,
                "warning_threshold": warning_threshold,
                "critical_threshold": critical_threshold,
                "source": "nats-jetstream-inspired-frontier-ready-queue-lag-profile-v1",
            }
        )

    return {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-alert-profile-v1",
        "source": "frontier_ready_queue",
        "as_of": lag_profile["ready_at_lte"],
        "alert_status": alert_status,
        "alert_counts": alert_counts,
        "alerts": alerts,
        "thresholds": thresholds,
        "lag_summary": {
            "ready_row_sample_count": sampled_ready_rows,
            "ready_row_sample_truncated": lag_profile["ready_row_sample_truncated"],
            "oldest_ready_lag_seconds": oldest_ready_lag_seconds,
            "newest_ready_lag_seconds": lag_profile["newest_ready_lag_seconds"],
            "status_counts": lag_profile["status_counts"],
            "shard_profile_count": lag_profile["shard_profile_count"],
            "ready_bucket_profile_count": lag_profile["ready_bucket_profile_count"],
        },
        "sample_coverage": {
            "limit": lag_profile["limit"],
            "shard_id": lag_profile["shard_id"],
            "observed_at": lag_profile["ready_at_lte"],
            "sample_count": sampled_ready_rows,
            "truncated": lag_profile["ready_row_sample_truncated"],
        },
        "execution_policy": {
            "metadata_only": True,
            "bounded_ready_queue_scan": True,
            "queue_mutation": False,
            "row_lock": False,
            "worker_lease_required": False,
            "raw_urls_returned": False,
            "derived_from_lag_profile": True,
        },
        "limitations": [
            "bounded_frontier_ready_queue_lag_alert_profile",
            "derived_from_frontier_ready_queue_lag_profile",
            "compact_profile_only",
            "bounded_ready_rows_only",
            "not_exact_queue_depth",
            "not_throughput_metric",
            "not_worker_lease",
            "not_prometheus_rule_engine",
            "not_notification_delivery",
            "not_queue_mutation",
            "raw_urls_not_returned",
        ],
    }


def runbook_profile(alert_profile: dict[str, object]) -> dict[str, object]:
    alerts = alert_profile.get("alerts")
    recommended_actions: list[dict[str, object]] = []
    action_counts = {"warning": 0, "critical": 0, "unknown": 0}
    if isinstance(alerts, list):
        for alert in alerts:
            if not isinstance(alert, dict):
                continue
            severity = str(alert.get("severity") or "unknown")
            if severity == "ok":
                continue
            if severity not in action_counts:
                severity = "unknown"
            action_counts[severity] += 1
            alert_name = str(alert.get("alert_name") or "unknown")
            action = RUNBOOK_ACTIONS.get(
                alert_name,
                {
                    "recommended_action": "inspect_frontier_ready_queue_lag",
                    "operator_steps": [
                        "run_frontier_ready_queue_lag_profile",
                        "review_low_cardinality_lag_summary",
                    ],
                    "related_cli": ["frontier-worker-daemon"],
                    "related_api": ["GET /api/frontier/ready-queue/lag-profile"],
                },
            )
            recommended_actions.append(
                {
                    "alert_name": alert_name,
                    "severity": severity,
                    "observed_value": alert.get("observed_value"),
                    "warning_threshold": alert.get("warning_threshold"),
                    "critical_threshold": alert.get("critical_threshold"),
                    "recommended_action": action["recommended_action"],
                    "operator_steps": action["operator_steps"],
                    "related_cli": action["related_cli"],
                    "related_api": action["related_api"],
                    "automation_policy": {
                        "auto_remediation": False,
                        "requires_operator_review": True,
                    },
                }
            )

    return {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-runbook-profile-v1",
        "source": "frontier_ready_queue_lag_alert_profile",
        "as_of": alert_profile.get("as_of"),
        "runbook_status": alert_profile.get("alert_status"),
        "action_counts": action_counts,
        "recommended_action_count": len(recommended_actions),
        "recommended_actions": recommended_actions,
        "alert_summary": {
            "alert_status": alert_profile.get("alert_status"),
            "alert_counts": alert_profile.get("alert_counts"),
            "lag_summary": alert_profile.get("lag_summary"),
        },
        "sample_coverage": alert_profile.get("sample_coverage"),
        "execution_policy": {
            "metadata_only": True,
            "read_only": True,
            "derived_from_lag_alert_profile": True,
            "queue_mutation": False,
            "row_lock": False,
            "worker_process_probe": False,
            "auto_remediation": False,
            "raw_urls_returned": False,
        },
        "limitations": [
            "frontier_ready_queue_lag_runbook_profile",
            "metadata_only_runbook_profile",
            "derived_from_frontier_ready_queue_lag_alert_profile",
            "operator_guidance_only",
            "bounded_ready_rows_only",
            "not_exact_queue_depth",
            "not_throughput_metric",
            "not_prometheus_rule_engine",
            "not_notification_delivery",
            "not_auto_remediation",
            "not_worker_process_probe",
            "not_worker_lease",
            "not_queue_mutation",
            "raw_urls_not_returned",
        ],
    }


def prometheus_metrics(runbook_profile: dict[str, object]) -> dict[str, object]:
    status = str(runbook_profile.get("runbook_status") or "unknown")
    status_value = {"ok": 0, "warning": 1, "critical": 2}.get(status, -1)
    action_counts = runbook_profile.get("action_counts")
    if not isinstance(action_counts, dict):
        action_counts = {}
    alert_summary = runbook_profile.get("alert_summary")
    if not isinstance(alert_summary, dict):
        alert_summary = {}
    lag_summary = alert_summary.get("lag_summary")
    if not isinstance(lag_summary, dict):
        lag_summary = {}
    sample_coverage = runbook_profile.get("sample_coverage")
    if not isinstance(sample_coverage, dict):
        sample_coverage = {}

    lines = [
        "# profile: nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-metrics-v1",
        "# limitations: minimal_prometheus_text_snapshot,low_cardinality_metrics_only,not_prometheus_rule_engine,raw_urls_not_returned",
        "# HELP webarchiver_frontier_ready_queue_lag_runbook_status Frontier ready queue lag runbook status (0 ok, 1 warning, 2 critical, -1 unknown).",
        "# TYPE webarchiver_frontier_ready_queue_lag_runbook_status gauge",
        _prometheus_metric_line("webarchiver_frontier_ready_queue_lag_runbook_status", status_value),
        "# HELP webarchiver_frontier_ready_queue_lag_runbook_actions_total Frontier ready queue lag recommended action count by severity.",
        "# TYPE webarchiver_frontier_ready_queue_lag_runbook_actions_total gauge",
    ]
    for severity in ("warning", "critical", "unknown"):
        lines.append(
            _prometheus_metric_line(
                "webarchiver_frontier_ready_queue_lag_runbook_actions_total",
                _safe_int(action_counts.get(severity)),
                {"severity": severity},
            )
        )
    lines.extend(
        [
            "# HELP webarchiver_frontier_ready_queue_lag_sampled_rows Ready queue rows in the bounded lag sample.",
            "# TYPE webarchiver_frontier_ready_queue_lag_sampled_rows gauge",
            _prometheus_metric_line(
                "webarchiver_frontier_ready_queue_lag_sampled_rows",
                _safe_int(lag_summary.get("ready_row_sample_count")),
            ),
            "# HELP webarchiver_frontier_ready_queue_oldest_ready_lag_seconds Oldest ready queue lag in the bounded sample.",
            "# TYPE webarchiver_frontier_ready_queue_oldest_ready_lag_seconds gauge",
            _prometheus_metric_line(
                "webarchiver_frontier_ready_queue_oldest_ready_lag_seconds",
                _safe_int(lag_summary.get("oldest_ready_lag_seconds")),
            ),
            "# HELP webarchiver_frontier_ready_queue_lag_sample_truncated Whether the bounded lag sample was truncated.",
            "# TYPE webarchiver_frontier_ready_queue_lag_sample_truncated gauge",
            _prometheus_metric_line(
                "webarchiver_frontier_ready_queue_lag_sample_truncated",
                1 if lag_summary.get("ready_row_sample_truncated") is True else 0,
            ),
            "# HELP webarchiver_frontier_ready_queue_lag_sample_limit Bounded ready queue sample limit used to derive this snapshot.",
            "# TYPE webarchiver_frontier_ready_queue_lag_sample_limit gauge",
            _prometheus_metric_line(
                "webarchiver_frontier_ready_queue_lag_sample_limit",
                _safe_int(sample_coverage.get("limit")),
            ),
        ]
    )
    text = "\n".join(lines) + "\n"
    return {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-metrics-v1",
        "source": "frontier_ready_queue_lag_runbook_profile",
        "as_of": runbook_profile.get("as_of"),
        "content_type": "text/plain; version=0.0.4",
        "text": text,
        "line_count": len(lines),
        "runbook_status": status,
        "action_counts": action_counts,
        "sample_coverage": runbook_profile.get("sample_coverage"),
        "execution_policy": {
            "metadata_only": True,
            "read_only": True,
            "derived_from_lag_runbook_profile": True,
            "low_cardinality_metrics_only": True,
            "queue_mutation": False,
            "row_lock": False,
            "worker_process_probe": False,
            "metrics_push": False,
            "raw_urls_returned": False,
        },
        "limitations": [
            "frontier_ready_queue_lag_prometheus_metrics",
            "minimal_prometheus_text_snapshot",
            "low_cardinality_metrics_only",
            "derived_from_frontier_ready_queue_lag_runbook_profile",
            "bounded_ready_rows_only",
            "not_exact_queue_depth",
            "not_throughput_metric",
            "not_prometheus_rule_engine",
            "not_opentelemetry_exporter",
            "not_notification_delivery",
            "not_worker_process_probe",
            "not_queue_mutation",
            "raw_urls_not_returned",
        ],
    }


def prometheus_alert_rules() -> dict[str, object]:
    text = "\n".join(
        [
            "# profile: nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-alert-rules-v1",
            "# limitations: prometheus_alert_rule_template,not_prometheus_rule_engine,not_alertmanager_delivery,not_notification_delivery",
            "groups:",
            "- name: webarchiver.frontier_ready_queue_lag",
            "  rules:",
            "  - alert: WebArchiverFrontierReadyQueueLagCritical",
            "    expr: webarchiver_frontier_ready_queue_lag_runbook_status >= 2",
            "    for: 2m",
            "    labels:",
            "      severity: critical",
            "      service: webarchiver",
            "      subsystem: frontier",
            "    annotations:",
            "      summary: Frontier ready queue lag is critical",
            "      description: Ready queue lag has critical sampled row, oldest lag, or sample truncation pressure.",
            "      runbook: GET /api/frontier/ready-queue/lag-runbook-profile",
            "  - alert: WebArchiverFrontierReadyQueueLagWarning",
            "    expr: webarchiver_frontier_ready_queue_lag_runbook_status == 1",
            "    for: 5m",
            "    labels:",
            "      severity: warning",
            "      service: webarchiver",
            "      subsystem: frontier",
            "    annotations:",
            "      summary: Frontier ready queue lag needs review",
            "      description: Ready queue lag has warning-level sampled row or oldest lag pressure.",
            "      runbook: GET /api/frontier/ready-queue/lag-runbook-profile",
            "  - alert: WebArchiverFrontierReadyQueueLagSampleTruncated",
            "    expr: webarchiver_frontier_ready_queue_lag_sample_truncated > 0",
            "    for: 5m",
            "    labels:",
            "      severity: warning",
            "      service: webarchiver",
            "      subsystem: frontier",
            "    annotations:",
            "      summary: Frontier ready queue lag sample is truncated",
            "      description: The bounded lag sample is truncated; use shard filters or a larger limit before treating it as queue depth.",
            "      runbook: GET /api/frontier/ready-queue/lag-runbook-profile",
        ]
    ) + "\n"
    return {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-alert-rules-v1",
        "source": "frontier_ready_queue_lag_prometheus_metrics",
        "content_type": "application/yaml",
        "text": text,
        "rule_count": 3,
        "execution_policy": {
            "metadata_only": True,
            "read_only": True,
            "database_read": False,
            "prometheus_rule_execution": False,
            "notification_delivery": False,
            "queue_mutation": False,
            "row_lock": False,
            "worker_process_probe": False,
        },
        "limitations": [
            "frontier_ready_queue_lag_prometheus_alert_rules",
            "prometheus_alert_rule_template",
            "derived_from_frontier_ready_queue_lag_prometheus_metrics",
            "not_prometheus_rule_engine",
            "not_alertmanager_delivery",
            "not_notification_delivery",
            "not_worker_process_probe",
            "not_queue_mutation",
            "raw_urls_not_returned",
        ],
    }


def webhook_payload_profile(runbook_profile: dict[str, object], *, min_status: str = "warning") -> dict[str, object]:
    validate_webhook_min_status(min_status)
    status = str(runbook_profile.get("runbook_status") or "unknown")
    status_rank = {"ok": 0, "warning": 1, "critical": 2}.get(status, -1)
    min_status_rank = {"warning": 1, "critical": 2}[min_status]
    delivery_recommended = status_rank >= min_status_rank
    payload = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-webhook-payload-v1",
        "source": "frontier_ready_queue_lag_runbook_profile",
        "alert_status": status,
        "min_status": min_status,
        "delivery_recommended": delivery_recommended,
        "recommended_action_count": runbook_profile.get("recommended_action_count"),
        "action_counts": runbook_profile.get("action_counts"),
        "recommended_actions": runbook_profile.get("recommended_actions"),
        "alert_summary": runbook_profile.get("alert_summary"),
        "sample_coverage": runbook_profile.get("sample_coverage"),
        "related_profiles": {
            "lag_profile": "GET /api/frontier/ready-queue/lag-profile",
            "alert_profile": "GET /api/frontier/ready-queue/lag-alert-profile",
            "runbook_profile": "GET /api/frontier/ready-queue/lag-runbook-profile",
            "metrics_profile": "GET /api/frontier/ready-queue/lag-prometheus-metrics",
        },
        "delivery_boundaries": {
            "low_cardinality_payload_only": True,
            "webhook_url_included": False,
            "raw_urls_included": False,
            "raw_hosts_included": False,
            "worker_identity_included": False,
            "shard_dimension_included": False,
            "ready_bucket_dimension_included": False,
            "claim_tokens_included": False,
            "payload_bytes_included": False,
            "notification_delivery_performed": False,
        },
    }
    return {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-webhook-payload-profile-v1",
        "source": "frontier_ready_queue_lag_runbook_profile",
        "as_of": runbook_profile.get("as_of"),
        "delivery_recommended": delivery_recommended,
        "payload": payload,
        "execution_policy": {
            "metadata_only": True,
            "read_only": True,
            "derived_from_lag_runbook_profile": True,
            "low_cardinality_payload_only": True,
            "webhook_url_accepted": False,
            "notification_delivery": False,
            "queue_mutation": False,
            "row_lock": False,
            "worker_process_probe": False,
            "raw_urls_returned": False,
        },
        "limitations": [
            "frontier_ready_queue_lag_webhook_payload_profile",
            "low_cardinality_notification_payload",
            "payload_preview_only",
            "derived_from_frontier_ready_queue_lag_runbook_profile",
            "not_webhook_sender",
            "not_notification_delivery",
            "not_notification_retry_queue",
            "not_secret_manager",
            "not_alertmanager_delivery",
            "not_on_call_rotation_system",
            "not_worker_process_probe",
            "not_worker_lease",
            "not_queue_mutation",
            "raw_urls_not_returned",
        ],
    }


def validate_alert_thresholds(
    *,
    ready_row_sample_count_warning_threshold: int,
    ready_row_sample_count_critical_threshold: int,
    oldest_ready_lag_warning_seconds: int,
    oldest_ready_lag_critical_seconds: int,
    ready_row_sample_truncated_warning_threshold: int,
    ready_row_sample_truncated_critical_threshold: int,
) -> dict[str, int]:
    thresholds = {
        "ready_row_sample_count_warning_threshold": ready_row_sample_count_warning_threshold,
        "ready_row_sample_count_critical_threshold": ready_row_sample_count_critical_threshold,
        "oldest_ready_lag_warning_seconds": oldest_ready_lag_warning_seconds,
        "oldest_ready_lag_critical_seconds": oldest_ready_lag_critical_seconds,
        "ready_row_sample_truncated_warning_threshold": ready_row_sample_truncated_warning_threshold,
        "ready_row_sample_truncated_critical_threshold": ready_row_sample_truncated_critical_threshold,
    }
    for name, value in thresholds.items():
        _validate_alert_threshold(value, name=name)
    for warning_name, critical_name in (
        ("ready_row_sample_count_warning_threshold", "ready_row_sample_count_critical_threshold"),
        ("oldest_ready_lag_warning_seconds", "oldest_ready_lag_critical_seconds"),
        (
            "ready_row_sample_truncated_warning_threshold",
            "ready_row_sample_truncated_critical_threshold",
        ),
    ):
        if thresholds[warning_name] > thresholds[critical_name]:
            raise ValueError(f"{warning_name} must be <= {critical_name}")
    return thresholds


def validate_webhook_min_status(min_status: str) -> None:
    if min_status not in {"warning", "critical"}:
        raise ValueError("min_status must be warning or critical")


def validate_lag_profile_inputs(*, limit: int, shard_id: int | None) -> None:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    if limit > 10_000:
        raise ValueError("limit must be <= 10000")
    if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
        raise ValueError("shard_id must be >= 0")


def _shard_profiles(
    rows: list[Any],
    now: datetime,
    *,
    limit: int,
) -> list[dict[str, object]]:
    by_shard: dict[int, list[Any]] = {}
    for row in rows:
        by_shard.setdefault(int(row.shard_id), []).append(row)
    profiles: list[dict[str, object]] = []
    for shard, shard_rows in by_shard.items():
        ready_times = [_aware_datetime(row.ready_at) for row in shard_rows if row.ready_at is not None]
        oldest_ready_at = min(ready_times) if ready_times else None
        profiles.append(
            {
                "shard_id": shard,
                "ready_row_count": len(shard_rows),
                "oldest_ready_at": oldest_ready_at.isoformat() if oldest_ready_at is not None else None,
                "oldest_ready_lag_seconds": _ready_lag_seconds(now, oldest_ready_at),
                "ready_bucket_count": len({int(row.ready_bucket) for row in shard_rows}),
                "status_counts": dict(sorted(Counter(str(row.crawl_status) for row in shard_rows).items())),
            }
        )
    profiles.sort(
        key=lambda item: (
            -int(item["oldest_ready_lag_seconds"] or 0),
            -int(item["ready_row_count"]),
            int(item["shard_id"]),
        )
    )
    return profiles[:limit]


def _bucket_profiles(
    rows: list[Any],
    now: datetime,
    *,
    limit: int,
) -> list[dict[str, object]]:
    by_bucket: dict[tuple[int, int], list[Any]] = {}
    for row in rows:
        by_bucket.setdefault((int(row.shard_id), int(row.ready_bucket)), []).append(row)
    profiles: list[dict[str, object]] = []
    for (shard, bucket), bucket_rows in by_bucket.items():
        ready_times = [_aware_datetime(row.ready_at) for row in bucket_rows if row.ready_at is not None]
        oldest_ready_at = min(ready_times) if ready_times else None
        profiles.append(
            {
                "shard_id": shard,
                "ready_bucket": bucket,
                "ready_row_count": len(bucket_rows),
                "oldest_ready_at": oldest_ready_at.isoformat() if oldest_ready_at is not None else None,
                "oldest_ready_lag_seconds": _ready_lag_seconds(now, oldest_ready_at),
                "max_priority_score": max(int(row.priority_score) for row in bucket_rows),
                "status_counts": dict(sorted(Counter(str(row.crawl_status) for row in bucket_rows).items())),
            }
        )
    profiles.sort(
        key=lambda item: (
            -int(item["oldest_ready_lag_seconds"] or 0),
            -int(item["ready_row_count"]),
            int(item["shard_id"]),
            int(item["ready_bucket"]),
        )
    )
    return profiles[:limit]


def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _ready_lag_seconds(now: datetime, ready_at: datetime | None) -> int | None:
    if ready_at is None:
        return None
    return max(0, int((_aware_datetime(now) - _aware_datetime(ready_at)).total_seconds()))


def _severity_for_thresholds(value: int, *, warning_threshold: int, critical_threshold: int) -> str:
    if value >= critical_threshold:
        return "critical"
    if value >= warning_threshold:
        return "warning"
    return "ok"


def _validate_alert_threshold(value: int, *, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be >= 0")


def _safe_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _prometheus_label_value(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _prometheus_metric_line(name: str, value: int | float, labels: dict[str, object] | None = None) -> str:
    if not labels:
        return f"{name} {value}"
    label_text = ",".join(f'{key}="{_prometheus_label_value(label_value)}"' for key, label_value in labels.items())
    return f"{name}{{{label_text}}} {value}"
