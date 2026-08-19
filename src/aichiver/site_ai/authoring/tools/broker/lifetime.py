"""Atomically published state for one broker capability lifetime."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from aichiver.site_ai.authoring.tools.broker.audit import _AuthoringToolUsageLedger
from aichiver.site_ai.authoring.tools.broker.stage_gate import _AuthoringClosureGate
from aichiver.site_ai.authoring.tools.live_fetch_provenance import LiveFetchProvenance


@dataclass(slots=True)
class _AuthoringCapabilityLifetime:
    """Atomically published usage and closure state for one capability."""

    usage_ledger: _AuthoringToolUsageLedger
    closure_gate: _AuthoringClosureGate
    audit_lock: Any
    live_fetch_provenance: LiveFetchProvenance | None
