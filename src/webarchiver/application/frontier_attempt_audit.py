from __future__ import annotations

from webarchiver.application.frontier_evidence import FrontierDecisionEvidence
from webarchiver.application.frontier_feedback import int_or_default
from webarchiver.db.models import FrontierAttempt


def decision_audits_from_attempts(
    attempts: list[FrontierAttempt],
    *,
    decision_kind: str | None = None,
    limit: int | None = None,
) -> list[FrontierDecisionEvidence]:
    rows: list[FrontierDecisionEvidence] = []
    for attempt in attempts:
        result = attempt.result_json if isinstance(getattr(attempt, "result_json", None), dict) else {}
        payload = result.get("frontier_decision_audit")
        if not isinstance(payload, dict):
            continue
        payload_decision_kind = str(payload.get("decision_kind") or "")
        if decision_kind is not None and payload_decision_kind != decision_kind:
            continue
        rows.append(_decision_evidence(attempt, payload, result, payload_decision_kind=payload_decision_kind))
        if limit is not None and len(rows) >= limit:
            break
    return rows


def _decision_evidence(
    attempt: FrontierAttempt,
    payload: dict[str, object],
    result: dict[str, object],
    *,
    payload_decision_kind: str,
) -> FrontierDecisionEvidence:
    return FrontierDecisionEvidence(
        id=getattr(attempt, "id", None),
        decision_kind=payload_decision_kind or None,
        status=str(payload.get("status") or getattr(attempt, "status", "") or "") or None,
        reason=str(payload.get("reason") or "") or None,
        selected_url_id=int_or_default(payload.get("selected_url_id"), 0)
        or int_or_default(getattr(attempt, "url_id", None), 0)
        or None,
        selected_url=payload.get("selected_url") if isinstance(payload.get("selected_url"), str) else None,
        selected_status=payload.get("selected_status") if isinstance(payload.get("selected_status"), str) else None,
        decision_json=payload.get("decision_json") if isinstance(payload.get("decision_json"), dict) else {},
        counts_json=payload.get("counts_json") if isinstance(payload.get("counts_json"), dict) else {},
        result_json=payload.get("result_json") if isinstance(payload.get("result_json"), dict) else result,
        created_at=getattr(attempt, "started_at", None) or getattr(attempt, "created_at", None),
    )


__all__ = ["decision_audits_from_attempts"]
