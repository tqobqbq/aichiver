from __future__ import annotations

from typing import Any

from webarchiver.scheduler.frontier_strategy import DEFAULT_FRONTIER_STRATEGY, validate_frontier_strategy_descriptor_json


def candidate_inputs(
    *,
    name: str,
    version: str,
    descriptor_json: dict | None,
    metadata_json: dict | None,
) -> dict[str, object]:
    strategy_name = str(name).strip()
    strategy_version = str(version).strip()
    if not strategy_name:
        raise ValueError("frontier strategy name is required")
    if not strategy_version:
        raise ValueError("frontier strategy version is required")
    validate_supported_strategy_name(strategy_name)
    validate_frontier_strategy_descriptor_json(descriptor_json)
    return {
        "name": strategy_name,
        "version": strategy_version,
        "descriptor_json": dict(descriptor_json or {}),
        "metadata_json": dict(metadata_json or {}),
    }


def validate_supported_strategy_name(strategy_name: str) -> None:
    if strategy_name != DEFAULT_FRONTIER_STRATEGY.name:
        raise ValueError(f"unsupported frontier strategy name: {strategy_name}")


def candidate_created_event_kwargs(
    *,
    strategy_name: str,
    strategy_version: str,
    created_by: str | None,
) -> dict[str, object]:
    return {
        "event_type": "frontier_strategy_candidate_created",
        "source": "human",
        "reviewed": False,
        "reviewer": created_by,
        "review_status": "pending",
        "policy_version": strategy_version,
        "after_json": {"strategy_version": strategy_version, "status": "candidate"},
        "evidence_json": {"frontier_strategy_name": strategy_name},
    }


def activated_event_kwargs(
    *,
    strategy_id: int,
    strategy_version: str,
    reviewer: str | None,
    effective_at: Any,
) -> dict[str, object]:
    return {
        "event_type": "frontier_strategy_manually_activated",
        "source": "human",
        "reviewed": True,
        "reviewed_at": effective_at,
        "reviewer": reviewer,
        "review_status": "accepted",
        "policy_version": strategy_version,
        "effective_at": effective_at,
        "after_json": {"strategy_version": strategy_version, "status": "active"},
        "evidence_json": {"frontier_strategy_version_id": strategy_id},
    }


def activation_blocker_error(scorecard: dict[str, object]) -> str | None:
    if scorecard["eligible_for_activation"]:
        return None
    blockers = ", ".join(str(item) for item in scorecard["activation_blockers"])
    return f"frontier strategy activation blocked: {blockers}"


def serialize_strategy_version(row: Any) -> dict[str, object]:
    return {
        "id": row.id,
        "name": row.name,
        "version": row.version,
        "status": row.status,
        "descriptor": row.descriptor_json,
        "descriptor_validation": descriptor_validation(row.descriptor_json),
        "activated_at": row.activated_at.isoformat() if row.activated_at else None,
        "metadata": row.metadata_json or {},
    }


def descriptor_validation(descriptor_json: dict | None) -> dict[str, object]:
    try:
        validate_frontier_strategy_descriptor_json(descriptor_json)
    except ValueError as exc:
        return {
            "status": "invalid",
            "validation_error": str(exc),
        }
    return {
        "status": "valid",
        "validation_error": None,
    }
