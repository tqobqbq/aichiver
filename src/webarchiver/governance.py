from __future__ import annotations

from dataclasses import dataclass
from typing import TypeAlias

from sqlalchemy.orm import Session

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript, ScriptTrial
from webarchiver.script_helpers import (
    ScriptHelperError,
    can_enable_real_ddl,
    get_script_trial_summary,
    record_script_trial,
    review_script,
)
from webarchiver.structured_tables import (
    DdlGateContext,
    DdlGateDecision,
    GateMode,
    StructuredTablePlacementContext,
    StructuredTableSpec,
    decide_ddl_gate,
)

TrialSummary: TypeAlias = dict[str, object]
TrustState: TypeAlias = dict[str, object]


@dataclass(slots=True)
class GovernanceService:
    def record_trial(
        self,
        db: Session,
        script_id: int,
        *,
        capture_kind: str,
        capture_id: int | None,
        success: bool,
        self_validation_passed: bool,
        validation_report_json: dict | None,
    ) -> ScriptTrial:
        return record_script_trial(
            db,
            script_id=script_id,
            capture_kind=capture_kind,
            capture_id=capture_id,
            success=success,
            self_validation_passed=self_validation_passed,
            validation_report_json=validation_report_json,
        )

    def get_trial_summary(self, db: Session, script_id: int) -> TrialSummary:
        return get_script_trial_summary(db, script_id)

    def review_script(
        self,
        db: Session,
        script_id: int,
        *,
        review_note: str | None,
        activate: bool,
    ) -> TrialSummary:
        return review_script(
            db,
            script_id,
            review_note=review_note,
            activate=activate,
        )

    def can_enable_ddl(self, db: Session, script_id: int) -> bool:
        return can_enable_real_ddl(db, script_id)

    def decide_structured_table_ddl(
        self,
        db: Session,
        script_id: int,
        *,
        spec: StructuredTableSpec,
        requested_mode: GateMode,
        trial_schema_name: str | None,
        review_event_type: str | None,
        reviewer: str | None = None,
        placement: StructuredTablePlacementContext | None = None,
    ) -> DdlGateDecision:
        return decide_ddl_gate(
            spec,
            DdlGateContext(
                requested_mode=requested_mode,
                can_enable_real_ddl=self.can_enable_ddl(db, script_id),
                trial_schema_name=trial_schema_name,
                review_event_type=review_event_type,
                reviewer=reviewer,
                placement=placement,
            ),
        )

    def rollback_to_trial(self, db: Session, script_id: int) -> dict[str, object]:
        script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
        if script is None:
            raise ScriptHelperError(f"Unknown script: {script_id}")
        if script.status is ScriptStatus.TRIAL:
            return self.get_trust_state(db, script_id)
        if script.status not in {ScriptStatus.ACTIVE, ScriptStatus.VALIDATED}:
            raise ScriptHelperError(f"Unsupported rollback status: {script.status.value}")
        script.status = ScriptStatus.TRIAL
        db.commit()
        return self.get_trust_state(db, script_id)

    def get_trust_state(self, db: Session, script_id: int) -> TrustState:
        """Return the public trust-state snapshot for a script."""
        trust_state = get_script_trial_summary(db, script_id)
        return dict(trust_state)
