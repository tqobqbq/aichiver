from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class FrontierDecisionEvidence:
    id: int | None = None
    decision_kind: str | None = None
    status: str | None = None
    reason: str | None = None
    selected_url_id: int | None = None
    selected_url: str | None = None
    selected_status: str | None = None
    decision_json: dict[str, object] = field(default_factory=dict)
    counts_json: dict[str, object] = field(default_factory=dict)
    result_json: dict[str, object] = field(default_factory=dict)
    created_at: datetime | None = None


@dataclass
class FrontierClaimMarker:
    id: int | None = None
    url_id: int | None = None
    url: str | None = None
    lease_token: str | None = None
    claim_token_hash: str | None = None
    claim_token_hash_prefix: str | None = None
    status: str = "claimed"
    expires_at: datetime | None = None
    created_at: datetime | None = None
    finished_at: datetime | None = None
    result_json: dict[str, object] = field(default_factory=dict)
