from __future__ import annotations

import hashlib
from collections import Counter
from datetime import UTC, datetime
from typing import Any


RUNBOOK_ACTIONS = {
    "expiring_soon_frontier_worker_leases": {
        "recommended_action": "renew_or_replace_expiring_frontier_worker_leases",
        "operator_steps": [
            "check_frontier_worker_daemon_process_count",
            "run_frontier_worker_lease_liveness_profile",
            "verify_worker_tick_or_renew_calls_are_happening_before_expiry",
        ],
        "related_cli": [
            "frontier-worker-daemon",
        ],
        "related_api": [
            "GET /api/frontier/worker-leases/liveness-profile",
            "POST /api/frontier/worker-leases/{shard_id}/renew",
        ],
    },
    "expired_active_frontier_worker_leases": {
        "recommended_action": "reacquire_or_replace_expired_frontier_worker_leases",
        "operator_steps": [
            "run_frontier_worker_lease_liveness_profile",
            "check_worker_crash_or_supervisor_restart_events",
            "start_replacement_frontier_worker_for_affected_shards_after_review",
        ],
        "related_cli": [
            "frontier-worker-daemon",
        ],
        "related_api": [
            "GET /api/frontier/worker-leases/liveness-profile",
            "POST /api/frontier/worker-leases/acquire",
        ],
    },
    "oldest_expired_active_lease_age_seconds": {
        "recommended_action": "prioritize_oldest_expired_frontier_worker_leases",
        "operator_steps": [
            "inspect_expired_active_shard_ids",
            "compare_worker_lease_duration_with_worker_tick_interval",
            "repair_or_restart_worker_supervisor_before_enabling_more_shards",
        ],
        "related_cli": [
            "frontier-worker-daemon",
        ],
        "related_api": [
            "GET /api/frontier/worker-leases/liveness-profile",
            "GET /api/frontier/worker-leases/liveness-alert-profile",
        ],
    },
}


def profile(
    rows: list[Any],
    *,
    limit: int,
    shard_id: int | None,
    observed_at: datetime,
    sample_truncated: bool,
) -> dict[str, object]:
    profile_now = _aware_datetime(observed_at)
    status_counts: Counter[str] = Counter()
    liveness_counts: Counter[str] = Counter()
    generation_counts: Counter[str] = Counter()
    active_shard_ids: set[int] = set()
    expired_shard_ids: set[int] = set()
    worker_hash_counts: Counter[str] = Counter()
    lease_profiles: list[dict[str, object]] = []
    for row in rows:
        status = str(row.status or "unknown")
        status_counts[status] += 1
        expires_at = _optional_aware_datetime(row.expires_at)
        renewed_at = _optional_aware_datetime(row.renewed_at)
        seconds_until_expiry = int((expires_at - profile_now).total_seconds()) if expires_at is not None else None
        renewable = status == "active" and expires_at is not None and expires_at > profile_now
        heartbeat_interval = int(row.heartbeat_interval_seconds or 0)
        if renewable:
            liveness = "active"
            if seconds_until_expiry is not None and heartbeat_interval > 0 and seconds_until_expiry <= heartbeat_interval:
                liveness = "expiring_soon"
            active_shard_ids.add(int(row.shard_id))
        elif status == "active":
            liveness = "expired_active"
            expired_shard_ids.add(int(row.shard_id))
        else:
            liveness = status or "unknown"
        liveness_counts[liveness] += 1
        generation_counts[str(int(row.lease_generation or 0))] += 1
        worker_hash = hashlib.sha256(str(row.worker_id or "").encode("utf-8")).hexdigest()[:16]
        worker_hash_counts[worker_hash] += 1
        lease_profiles.append(
            {
                "worker_lease_id": row.id,
                "worker_id_hash_prefix": worker_hash,
                "shard_id": row.shard_id,
                "host_partition_id": row.host_partition_id,
                "lease_generation": row.lease_generation,
                "status": status,
                "liveness": liveness,
                "renewable": renewable,
                "renewed_at": renewed_at.isoformat() if renewed_at is not None else None,
                "expires_at": expires_at.isoformat() if expires_at is not None else None,
                "seconds_until_expiry": seconds_until_expiry,
                "heartbeat_interval_seconds": row.heartbeat_interval_seconds,
                "transition_count": row.transition_count,
                "worker_set_hash_prefix": str(row.worker_set_hash)[:16] if row.worker_set_hash else None,
            }
        )
    return {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-profile-v1",
        "source": "frontier_worker_leases",
        "sample_coverage": {
            "lease_limit": limit,
            "sampled_lease_count": len(rows),
            "lease_sample_truncated": sample_truncated,
            "shard_id": shard_id,
            "observed_at": profile_now.isoformat(),
        },
        "status_counts": dict(sorted(status_counts.items())),
        "liveness_counts": dict(sorted(liveness_counts.items())),
        "worker_hash_counts": dict(sorted(worker_hash_counts.items())),
        "generation_counts": dict(sorted(generation_counts.items())),
        "ownership_summary": {
            "active_shard_count": len(active_shard_ids),
            "expired_active_shard_count": len(expired_shard_ids),
            "active_shard_ids": sorted(active_shard_ids)[:25],
            "expired_active_shard_ids": sorted(expired_shard_ids)[:25],
            "shard_sample_truncated": len(active_shard_ids) > 25 or len(expired_shard_ids) > 25,
        },
        "lease_profiles": lease_profiles,
        "execution_policy": {
            "metadata_only": True,
            "bounded_worker_lease_scan": True,
            "lease_mutation": False,
            "worker_process_probe": False,
            "raw_worker_identity_returned": False,
        },
        "limitations": [
            "metadata_only_worker_lease_liveness_profile",
            "bounded_worker_lease_scan",
            "not_worker_process_probe",
            "not_worker_membership_registry",
            "not_auto_rebalance",
            "not_leader_election",
            "not_exactly_once_worker_runtime",
            "raw_worker_identity_not_returned",
        ],
    }


def alert_profile(
    liveness_profile: dict[str, object],
    *,
    expiring_soon_warning_threshold: int = 1,
    expiring_soon_critical_threshold: int = 100,
    expired_active_warning_threshold: int = 1,
    expired_active_critical_threshold: int = 10,
    oldest_expired_active_age_warning_seconds: int = 300,
    oldest_expired_active_age_critical_seconds: int = 1800,
) -> dict[str, object]:
    thresholds = validate_alert_thresholds(
        expiring_soon_warning_threshold=expiring_soon_warning_threshold,
        expiring_soon_critical_threshold=expiring_soon_critical_threshold,
        expired_active_warning_threshold=expired_active_warning_threshold,
        expired_active_critical_threshold=expired_active_critical_threshold,
        oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
        oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
    )
    liveness_counts = liveness_profile["liveness_counts"]
    assert isinstance(liveness_counts, dict)
    lease_profiles = liveness_profile["lease_profiles"]
    assert isinstance(lease_profiles, list)
    oldest_expired_active_age_seconds = 0
    for lease_profile in lease_profiles:
        if not isinstance(lease_profile, dict) or lease_profile.get("liveness") != "expired_active":
            continue
        seconds_until_expiry = lease_profile.get("seconds_until_expiry")
        if isinstance(seconds_until_expiry, int) and seconds_until_expiry < 0:
            oldest_expired_active_age_seconds = max(
                oldest_expired_active_age_seconds,
                abs(seconds_until_expiry),
            )

    alert_specs = [
        (
            "expiring_soon_frontier_worker_leases",
            int(liveness_counts.get("expiring_soon") or 0),
            expiring_soon_warning_threshold,
            expiring_soon_critical_threshold,
        ),
        (
            "expired_active_frontier_worker_leases",
            int(liveness_counts.get("expired_active") or 0),
            expired_active_warning_threshold,
            expired_active_critical_threshold,
        ),
        (
            "oldest_expired_active_lease_age_seconds",
            oldest_expired_active_age_seconds,
            oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds,
        ),
    ]
    alerts: list[dict[str, object]] = []
    severity_order = {"ok": 0, "warning": 1, "critical": 2}
    alert_status = "ok"
    alert_counts = {"ok": 0, "warning": 0, "critical": 0}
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
                "source": "kubernetes-inspired-frontier-worker-lease-liveness-profile-v1",
            }
        )

    sample_coverage = liveness_profile["sample_coverage"]
    assert isinstance(sample_coverage, dict)
    return {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-alert-profile-v1",
        "source": "frontier_worker_leases",
        "as_of": sample_coverage["observed_at"],
        "alert_status": alert_status,
        "alert_counts": alert_counts,
        "alerts": alerts,
        "thresholds": thresholds,
        "sample_coverage": sample_coverage,
        "status_counts": liveness_profile["status_counts"],
        "liveness_counts": liveness_counts,
        "ownership_summary": liveness_profile["ownership_summary"],
        "liveness_summary": {
            "expiring_soon_count": int(liveness_counts.get("expiring_soon") or 0),
            "expired_active_count": int(liveness_counts.get("expired_active") or 0),
            "oldest_expired_active_age_seconds": oldest_expired_active_age_seconds,
        },
        "execution_policy": {
            "metadata_only": True,
            "bounded_worker_lease_scan": True,
            "lease_mutation": False,
            "worker_process_probe": False,
            "worker_membership_mutation": False,
            "raw_worker_identity_returned": False,
            "derived_from_liveness_profile": True,
        },
        "limitations": [
            "bounded_frontier_worker_lease_liveness_alert_profile",
            "derived_from_frontier_worker_lease_liveness_profile",
            "metadata_only_worker_lease_liveness_profile",
            "not_prometheus_rule_engine",
            "not_notification_delivery",
            "not_worker_process_probe",
            "not_worker_membership_registry",
            "not_auto_rebalance",
            "not_leader_election",
            "not_exactly_once_worker_runtime",
            "raw_worker_identity_not_returned",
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
                    "recommended_action": "inspect_frontier_worker_lease_liveness",
                    "operator_steps": [
                        "run_frontier_worker_lease_liveness_profile",
                        "review_low_cardinality_liveness_counts",
                    ],
                    "related_cli": ["frontier-worker-daemon"],
                    "related_api": ["GET /api/frontier/worker-leases/liveness-profile"],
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
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-runbook-profile-v1",
        "source": "frontier_worker_lease_liveness_alert_profile",
        "as_of": alert_profile.get("as_of"),
        "runbook_status": alert_profile.get("alert_status"),
        "action_counts": action_counts,
        "recommended_action_count": len(recommended_actions),
        "recommended_actions": recommended_actions,
        "alert_summary": {
            "alert_status": alert_profile.get("alert_status"),
            "alert_counts": alert_profile.get("alert_counts"),
            "liveness_summary": alert_profile.get("liveness_summary"),
            "ownership_summary": alert_profile.get("ownership_summary"),
        },
        "sample_coverage": alert_profile.get("sample_coverage"),
        "execution_policy": {
            "metadata_only": True,
            "read_only": True,
            "derived_from_liveness_alert_profile": True,
            "lease_mutation": False,
            "worker_process_probe": False,
            "worker_membership_mutation": False,
            "auto_remediation": False,
            "raw_worker_identity_returned": False,
        },
        "limitations": [
            "frontier_worker_lease_liveness_runbook_profile",
            "metadata_only_runbook_profile",
            "derived_from_frontier_worker_lease_liveness_alert_profile",
            "operator_guidance_only",
            "not_prometheus_rule_engine",
            "not_notification_delivery",
            "not_auto_remediation",
            "not_on_call_rotation_system",
            "not_worker_process_probe",
            "not_worker_membership_registry",
            "not_auto_rebalance",
            "not_leader_election",
            "not_exactly_once_worker_runtime",
            "raw_worker_identity_not_returned",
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
    liveness_summary = alert_summary.get("liveness_summary")
    if not isinstance(liveness_summary, dict):
        liveness_summary = {}
    sample_coverage = runbook_profile.get("sample_coverage")
    if not isinstance(sample_coverage, dict):
        sample_coverage = {}

    lines = [
        "# profile: kubernetes-inspired-frontier-worker-lease-liveness-prometheus-metrics-v1",
        "# limitations: minimal_prometheus_text_snapshot,low_cardinality_metrics_only,not_prometheus_rule_engine,not_worker_process_probe",
        "# HELP webarchiver_frontier_worker_lease_runbook_status Frontier worker lease liveness runbook status (0 ok, 1 warning, 2 critical, -1 unknown).",
        "# TYPE webarchiver_frontier_worker_lease_runbook_status gauge",
        _prometheus_metric_line("webarchiver_frontier_worker_lease_runbook_status", status_value),
        "# HELP webarchiver_frontier_worker_lease_runbook_actions_total Frontier worker lease liveness recommended action count by severity.",
        "# TYPE webarchiver_frontier_worker_lease_runbook_actions_total gauge",
    ]
    for severity in ("warning", "critical", "unknown"):
        lines.append(
            _prometheus_metric_line(
                "webarchiver_frontier_worker_lease_runbook_actions_total",
                _safe_int(action_counts.get(severity)),
                {"severity": severity},
            )
        )
    lines.extend(
        [
            "# HELP webarchiver_frontier_worker_lease_expiring_soon_total Frontier worker leases expiring soon in the bounded sample.",
            "# TYPE webarchiver_frontier_worker_lease_expiring_soon_total gauge",
            _prometheus_metric_line(
                "webarchiver_frontier_worker_lease_expiring_soon_total",
                _safe_int(liveness_summary.get("expiring_soon_count")),
            ),
            "# HELP webarchiver_frontier_worker_lease_expired_active_total Frontier worker leases active but expired in the bounded sample.",
            "# TYPE webarchiver_frontier_worker_lease_expired_active_total gauge",
            _prometheus_metric_line(
                "webarchiver_frontier_worker_lease_expired_active_total",
                _safe_int(liveness_summary.get("expired_active_count")),
            ),
            "# HELP webarchiver_frontier_worker_lease_oldest_expired_active_age_seconds Oldest expired active frontier worker lease age in seconds.",
            "# TYPE webarchiver_frontier_worker_lease_oldest_expired_active_age_seconds gauge",
            _prometheus_metric_line(
                "webarchiver_frontier_worker_lease_oldest_expired_active_age_seconds",
                _safe_int(liveness_summary.get("oldest_expired_active_age_seconds")),
            ),
            "# HELP webarchiver_frontier_worker_lease_liveness_sample_limit Bounded worker lease sample limit used to derive this snapshot.",
            "# TYPE webarchiver_frontier_worker_lease_liveness_sample_limit gauge",
            _prometheus_metric_line(
                "webarchiver_frontier_worker_lease_liveness_sample_limit",
                _safe_int(sample_coverage.get("lease_limit")),
            ),
        ]
    )
    text = "\n".join(lines) + "\n"
    return {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-prometheus-metrics-v1",
        "source": "frontier_worker_lease_liveness_runbook_profile",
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
            "derived_from_liveness_runbook_profile": True,
            "low_cardinality_metrics_only": True,
            "lease_mutation": False,
            "worker_process_probe": False,
            "metrics_push": False,
            "raw_worker_identity_returned": False,
        },
        "limitations": [
            "frontier_worker_lease_liveness_prometheus_metrics",
            "minimal_prometheus_text_snapshot",
            "low_cardinality_metrics_only",
            "derived_from_frontier_worker_lease_liveness_runbook_profile",
            "not_prometheus_rule_engine",
            "not_opentelemetry_exporter",
            "not_notification_delivery",
            "not_worker_process_probe",
            "not_worker_membership_registry",
            "not_auto_rebalance",
            "raw_worker_identity_not_returned",
        ],
    }


def prometheus_alert_rules() -> dict[str, object]:
    text = "\n".join(
        [
            "# profile: kubernetes-inspired-frontier-worker-lease-liveness-prometheus-alert-rules-v1",
            "# limitations: prometheus_alert_rule_template,not_prometheus_rule_engine,not_alertmanager_delivery,not_notification_delivery",
            "groups:",
            "- name: webarchiver.frontier_worker_lease_liveness",
            "  rules:",
            "  - alert: WebArchiverFrontierWorkerLeaseLivenessCritical",
            "    expr: webarchiver_frontier_worker_lease_runbook_status >= 2",
            "    for: 2m",
            "    labels:",
            "      severity: critical",
            "      service: webarchiver",
            "      subsystem: frontier",
            "    annotations:",
            "      summary: Frontier worker lease liveness is critical",
            "      description: Frontier worker leases have critical expired-active or oldest-expired lease pressure.",
            "      runbook: GET /api/frontier/worker-leases/liveness-runbook-profile",
            "  - alert: WebArchiverFrontierWorkerLeaseLivenessWarning",
            "    expr: webarchiver_frontier_worker_lease_runbook_status == 1",
            "    for: 5m",
            "    labels:",
            "      severity: warning",
            "      service: webarchiver",
            "      subsystem: frontier",
            "    annotations:",
            "      summary: Frontier worker lease liveness needs review",
            "      description: Frontier worker leases have warning-level expiring-soon or expired-active pressure.",
            "      runbook: GET /api/frontier/worker-leases/liveness-runbook-profile",
            "  - alert: WebArchiverFrontierWorkerLeaseExpiredActiveBacklog",
            "    expr: webarchiver_frontier_worker_lease_expired_active_total > 0",
            "    for: 5m",
            "    labels:",
            "      severity: warning",
            "      service: webarchiver",
            "      subsystem: frontier",
            "    annotations:",
            "      summary: Frontier worker leases include expired active holders",
            "      description: One or more frontier worker leases are still marked active after expiration.",
            "      runbook: GET /api/frontier/worker-leases/liveness-runbook-profile",
        ]
    ) + "\n"
    return {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-prometheus-alert-rules-v1",
        "source": "frontier_worker_lease_liveness_prometheus_metrics",
        "content_type": "application/yaml",
        "text": text,
        "rule_count": 3,
        "execution_policy": {
            "metadata_only": True,
            "read_only": True,
            "database_read": False,
            "prometheus_rule_execution": False,
            "notification_delivery": False,
            "lease_mutation": False,
            "worker_process_probe": False,
        },
        "limitations": [
            "frontier_worker_lease_liveness_prometheus_alert_rules",
            "prometheus_alert_rule_template",
            "derived_from_frontier_worker_lease_liveness_prometheus_metrics",
            "not_prometheus_rule_engine",
            "not_alertmanager_delivery",
            "not_notification_delivery",
            "not_worker_process_probe",
            "not_worker_membership_registry",
            "not_auto_rebalance",
            "raw_worker_identity_not_returned",
        ],
    }


def webhook_payload_profile(runbook_profile: dict[str, object], *, min_status: str = "warning") -> dict[str, object]:
    validate_webhook_min_status(min_status)
    status = str(runbook_profile.get("runbook_status") or "unknown")
    status_rank = {"ok": 0, "warning": 1, "critical": 2}.get(status, -1)
    min_status_rank = {"warning": 1, "critical": 2}[min_status]
    delivery_recommended = status_rank >= min_status_rank
    payload = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-webhook-payload-v1",
        "source": "frontier_worker_lease_liveness_runbook_profile",
        "alert_status": status,
        "min_status": min_status,
        "delivery_recommended": delivery_recommended,
        "recommended_action_count": runbook_profile.get("recommended_action_count"),
        "action_counts": runbook_profile.get("action_counts"),
        "recommended_actions": runbook_profile.get("recommended_actions"),
        "alert_summary": runbook_profile.get("alert_summary"),
        "sample_coverage": runbook_profile.get("sample_coverage"),
        "related_profiles": {
            "liveness_profile": "GET /api/frontier/worker-leases/liveness-profile",
            "alert_profile": "GET /api/frontier/worker-leases/liveness-alert-profile",
            "runbook_profile": "GET /api/frontier/worker-leases/liveness-runbook-profile",
            "metrics_profile": "GET /api/frontier/worker-leases/liveness-prometheus-metrics",
        },
        "delivery_boundaries": {
            "low_cardinality_payload_only": True,
            "webhook_url_included": False,
            "raw_worker_identity_included": False,
            "worker_hash_included": False,
            "claim_tokens_included": False,
            "raw_urls_included": False,
            "payload_bytes_included": False,
            "notification_delivery_performed": False,
        },
    }
    return {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-webhook-payload-profile-v1",
        "source": "frontier_worker_lease_liveness_runbook_profile",
        "as_of": runbook_profile.get("as_of"),
        "delivery_recommended": delivery_recommended,
        "payload": payload,
        "execution_policy": {
            "metadata_only": True,
            "read_only": True,
            "derived_from_liveness_runbook_profile": True,
            "low_cardinality_payload_only": True,
            "webhook_url_accepted": False,
            "notification_delivery": False,
            "lease_mutation": False,
            "worker_process_probe": False,
            "raw_worker_identity_returned": False,
        },
        "limitations": [
            "frontier_worker_lease_liveness_webhook_payload_profile",
            "low_cardinality_notification_payload",
            "payload_preview_only",
            "derived_from_frontier_worker_lease_liveness_runbook_profile",
            "not_webhook_sender",
            "not_notification_delivery",
            "not_notification_retry_queue",
            "not_secret_manager",
            "not_alertmanager_delivery",
            "not_on_call_rotation_system",
            "not_worker_process_probe",
            "not_worker_membership_registry",
            "raw_worker_identity_not_returned",
        ],
    }


def validate_alert_thresholds(
    *,
    expiring_soon_warning_threshold: int,
    expiring_soon_critical_threshold: int,
    expired_active_warning_threshold: int,
    expired_active_critical_threshold: int,
    oldest_expired_active_age_warning_seconds: int,
    oldest_expired_active_age_critical_seconds: int,
) -> dict[str, int]:
    thresholds = {
        "expiring_soon_warning_threshold": expiring_soon_warning_threshold,
        "expiring_soon_critical_threshold": expiring_soon_critical_threshold,
        "expired_active_warning_threshold": expired_active_warning_threshold,
        "expired_active_critical_threshold": expired_active_critical_threshold,
        "oldest_expired_active_age_warning_seconds": oldest_expired_active_age_warning_seconds,
        "oldest_expired_active_age_critical_seconds": oldest_expired_active_age_critical_seconds,
    }
    for name, value in thresholds.items():
        _validate_alert_threshold(value, name=name)
    for warning_name, critical_name in (
        ("expiring_soon_warning_threshold", "expiring_soon_critical_threshold"),
        ("expired_active_warning_threshold", "expired_active_critical_threshold"),
        (
            "oldest_expired_active_age_warning_seconds",
            "oldest_expired_active_age_critical_seconds",
        ),
    ):
        if thresholds[warning_name] > thresholds[critical_name]:
            raise ValueError(f"{warning_name} must be <= {critical_name}")
    return thresholds


def validate_webhook_min_status(min_status: str) -> None:
    if min_status not in {"warning", "critical"}:
        raise ValueError("min_status must be warning or critical")


def validate_liveness_profile_inputs(*, limit: int, shard_id: int | None) -> None:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    if limit > 1000:
        raise ValueError("limit must be <= 1000")
    if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
        raise ValueError("shard_id must be >= 0")


def _optional_aware_datetime(value: object) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return _aware_datetime(value)


def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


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
