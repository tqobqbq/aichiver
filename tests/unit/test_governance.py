import inspect
from datetime import UTC, datetime
from unittest.mock import patch, sentinel

import pytest

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript, ScriptTrial
from webarchiver.governance import GovernanceService
from webarchiver.script_helpers import ScriptHelperError
from webarchiver.structured_tables import (
    StructuredColumnSpec,
    StructuredTablePlacementContext,
    StructuredTableSpec,
)


def _assert_task_64_governance_boundary(service_cls) -> None:
    public_methods = {
        name: method
        for name, method in inspect.getmembers(service_cls, predicate=inspect.isfunction)
        if not name.startswith("_")
    }
    required_methods = {
        "record_trial",
        "get_trial_summary",
        "review_script",
        "can_enable_ddl",
        "rollback_to_trial",
        "get_trust_state",
    }

    assert required_methods <= set(public_methods)

    record_trial = inspect.signature(public_methods["record_trial"])
    assert list(record_trial.parameters) == [
        "self",
        "db",
        "script_id",
        "capture_kind",
        "capture_id",
        "success",
        "self_validation_passed",
        "validation_report_json",
    ]
    assert record_trial.parameters["capture_kind"].kind is inspect.Parameter.KEYWORD_ONLY
    assert record_trial.parameters["capture_id"].kind is inspect.Parameter.KEYWORD_ONLY
    assert record_trial.parameters["success"].kind is inspect.Parameter.KEYWORD_ONLY
    assert record_trial.parameters["self_validation_passed"].kind is inspect.Parameter.KEYWORD_ONLY
    assert record_trial.parameters["validation_report_json"].kind is inspect.Parameter.KEYWORD_ONLY
    assert public_methods["record_trial"].__annotations__["return"] == "ScriptTrial"

    get_trial_summary = inspect.signature(public_methods["get_trial_summary"])
    assert list(get_trial_summary.parameters) == ["self", "db", "script_id"]
    assert public_methods["get_trial_summary"].__annotations__["return"] == "TrialSummary"

    review_script = inspect.signature(public_methods["review_script"])
    assert list(review_script.parameters) == ["self", "db", "script_id", "review_note", "activate"]
    assert review_script.parameters["review_note"].kind is inspect.Parameter.KEYWORD_ONLY
    assert review_script.parameters["activate"].kind is inspect.Parameter.KEYWORD_ONLY
    assert public_methods["review_script"].__annotations__["return"] == "TrialSummary"

    can_enable_ddl = inspect.signature(public_methods["can_enable_ddl"])
    assert list(can_enable_ddl.parameters) == ["self", "db", "script_id"]
    assert public_methods["can_enable_ddl"].__annotations__["return"] == "bool"

    rollback_to_trial = inspect.signature(public_methods["rollback_to_trial"])
    assert list(rollback_to_trial.parameters) == ["self", "db", "script_id"]

    get_trust_state = inspect.signature(public_methods["get_trust_state"])
    assert list(get_trust_state.parameters) == ["self", "db", "script_id"]
    assert public_methods["get_trust_state"].__annotations__["return"] == "TrustState"

    decide_structured_table_ddl = inspect.signature(public_methods["decide_structured_table_ddl"])
    assert list(decide_structured_table_ddl.parameters) == [
        "self",
        "db",
        "script_id",
        "spec",
        "requested_mode",
        "trial_schema_name",
        "review_event_type",
        "reviewer",
        "placement",
    ]


def test_governance_service_exposes_task_64_boundary() -> None:
    _assert_task_64_governance_boundary(GovernanceService)


def test_governance_service_boundary_allows_additional_public_methods() -> None:
    class ExtendedGovernanceService(GovernanceService):
        def future_public_method(self) -> None:
            return None

    _assert_task_64_governance_boundary(ExtendedGovernanceService)


def test_get_trial_summary_returns_helper_summary() -> None:
    service = GovernanceService()
    expected = {"script_id": 7, "status": "trial"}

    with patch("webarchiver.governance.get_script_trial_summary", return_value=expected) as get_script_trial_summary:
        result = service.get_trial_summary(sentinel.db, 7)

    get_script_trial_summary.assert_called_once_with(sentinel.db, 7)
    assert result is expected


def test_review_script_delegates_to_helper_and_returns_result() -> None:
    service = GovernanceService()
    expected = {"script_id": 7, "status": "active"}

    with patch("webarchiver.governance.review_script", return_value=expected) as review_script:
        result = service.review_script(sentinel.db, 7, review_note="looks good", activate=True)

    review_script.assert_called_once_with(sentinel.db, 7, review_note="looks good", activate=True)
    assert result is expected


def test_can_enable_ddl_delegates_to_helper() -> None:
    service = GovernanceService()

    with patch("webarchiver.governance.can_enable_real_ddl", return_value=True) as can_enable_real_ddl:
        result = service.can_enable_ddl(sentinel.db, 7)

    can_enable_real_ddl.assert_called_once_with(sentinel.db, 7)
    assert result is True


def test_decide_structured_table_ddl_uses_script_gate_and_placement() -> None:
    service = GovernanceService()
    spec = StructuredTableSpec(
        table_name="example_articles",
        owner_script_id=7,
        owner_script_version="v3",
        schema_version="articles-v1",
        columns=(StructuredColumnSpec("title", "text"),),
    )

    with patch("webarchiver.governance.can_enable_real_ddl", return_value=True) as can_enable_real_ddl:
        decision = service.decide_structured_table_ddl(
            sentinel.db,
            script_id=7,
            spec=spec,
            requested_mode="public",
            trial_schema_name=None,
            review_event_type="review",
            reviewer="alice",
            placement=StructuredTablePlacementContext(mode="package_version", package_id=5, package_version=2),
        )

    can_enable_real_ddl.assert_called_once_with(sentinel.db, 7)
    assert decision.allowed is True
    assert decision.target_schema == "pkg_5_v2"
    assert decision.audit_event["placement_mode"] == "package_version"
    assert decision.audit_event["reviewer"] == "alice"


def test_get_trust_state_returns_public_read_snapshot() -> None:
    summary = {
        "script_id": 7,
        "script_path": "scripts/example.py",
        "status": "validated",
        "reviewed_at": None,
        "review_note": None,
        "successful_validated_trials": 3,
        "trial_success_threshold": 10,
        "can_enable_real_ddl": False,
        "recent_trials": [],
    }
    service = GovernanceService()

    with patch("webarchiver.governance.get_script_trial_summary", return_value=summary):
        trust_state = service.get_trust_state(db=sentinel.db, script_id=7)

    assert trust_state == summary
    assert trust_state is not summary


class _RollbackQuery:
    def __init__(self, script: CrawlerScript | None):
        self._script = script

    def filter(self, *args, **kwargs) -> "_RollbackQuery":
        return self

    def one_or_none(self) -> CrawlerScript | None:
        return self._script


class _RollbackSession:
    def __init__(self, script: CrawlerScript):
        self.script = script
        self.trials: list[ScriptTrial] = []
        self.commits = 0

    def query(self, model):
        if model is CrawlerScript:
            return _RollbackQuery(self.script)
        if model is ScriptTrial:
            return self.trials
        raise AssertionError(f"Unexpected model queried: {model!r}")

    def commit(self) -> None:
        self.commits += 1

    def refresh(self, instance) -> None:
        assert instance is self.script



def test_rollback_to_trial_downgrades_active_script() -> None:
    service = GovernanceService()
    reviewed_at = datetime(2026, 4, 15, tzinfo=UTC)
    script = CrawlerScript(
        id=7,
        script_path="scripts/example.py",
        status=ScriptStatus.ACTIVE,
        reviewed_at=reviewed_at,
        review_note="approved",
        is_active=True,
    )
    trial = ScriptTrial(
        id=11,
        script_id=7,
        capture_kind="get",
        capture_id=101,
        success=True,
        self_validation_passed=True,
        validation_report_json={"ok": True},
    )
    session = _RollbackSession(script)
    session.trials.append(trial)

    with patch("webarchiver.governance.GovernanceService.get_trust_state") as get_trust_state:
        get_trust_state.return_value = {
            "script_id": 7,
            "status": "trial",
            "reviewed_at": reviewed_at.isoformat(),
            "review_note": "approved",
            "recent_trials": [{"id": 11}],
        }

        summary = service.rollback_to_trial(session, script.id)

    session.refresh(script)
    assert script.status is ScriptStatus.TRIAL
    assert script.reviewed_at == reviewed_at
    assert script.review_note == "approved"
    assert session.trials == [trial]
    assert session.commits == 1
    get_trust_state.assert_called_once_with(session, 7)
    assert summary == {
        "script_id": 7,
        "status": "trial",
        "reviewed_at": reviewed_at.isoformat(),
        "review_note": "approved",
        "recent_trials": [{"id": 11}],
    }


@pytest.mark.parametrize("status", [ScriptStatus.VALIDATED, ScriptStatus.ACTIVE])
def test_rollback_to_trial_allows_phase_1_supported_statuses(status: ScriptStatus) -> None:
    service = GovernanceService()
    reviewed_at = datetime(2026, 4, 15, tzinfo=UTC)
    script = CrawlerScript(
        id=8,
        script_path="scripts/supported.py",
        status=status,
        reviewed_at=reviewed_at,
        review_note="keep metadata",
        is_active=True,
    )
    trial = ScriptTrial(
        id=12,
        script_id=8,
        capture_kind="get",
        capture_id=102,
        success=True,
        self_validation_passed=True,
        validation_report_json={"ok": True},
    )
    session = _RollbackSession(script)
    session.trials.append(trial)

    with patch("webarchiver.governance.GovernanceService.get_trust_state") as get_trust_state:
        get_trust_state.return_value = {
            "script_id": 8,
            "status": "trial",
            "reviewed_at": reviewed_at.isoformat(),
            "review_note": "keep metadata",
            "recent_trials": [{"id": 12}],
        }

        summary = service.rollback_to_trial(session, script.id)

    assert script.status is ScriptStatus.TRIAL
    assert script.reviewed_at == reviewed_at
    assert script.review_note == "keep metadata"
    assert session.trials == [trial]
    assert session.commits == 1
    get_trust_state.assert_called_once_with(session, 8)
    assert summary == {
        "script_id": 8,
        "status": "trial",
        "reviewed_at": reviewed_at.isoformat(),
        "review_note": "keep metadata",
        "recent_trials": [{"id": 12}],
    }


@pytest.mark.parametrize("status", [ScriptStatus.DRAFT, ScriptStatus.DISABLED])
def test_rollback_to_trial_rejects_unsupported_statuses(status: ScriptStatus) -> None:
    service = GovernanceService()
    reviewed_at = datetime(2026, 4, 15, tzinfo=UTC)
    script = CrawlerScript(
        id=10,
        script_path="scripts/unsupported.py",
        status=status,
        reviewed_at=reviewed_at,
        review_note="preserve metadata",
        is_active=False,
    )
    trial = ScriptTrial(
        id=16,
        script_id=10,
        capture_kind="get",
        capture_id=203,
        success=True,
        self_validation_passed=True,
        validation_report_json={"ok": True},
    )
    session = _RollbackSession(script)
    session.trials.append(trial)

    with patch("webarchiver.governance.GovernanceService.get_trust_state") as get_trust_state:
        with pytest.raises(ScriptHelperError, match=f"Unsupported rollback status: {status.value}"):
            service.rollback_to_trial(session, script.id)

    assert script.status is status
    assert script.reviewed_at == reviewed_at
    assert script.review_note == "preserve metadata"
    assert session.trials == [trial]
    assert session.commits == 0
    get_trust_state.assert_not_called()



def test_rollback_to_trial_is_idempotent_for_trial_script() -> None:
    service = GovernanceService()
    reviewed_at = datetime(2026, 4, 15, tzinfo=UTC)
    script = CrawlerScript(
        id=9,
        script_path="scripts/already-trial.py",
        status=ScriptStatus.TRIAL,
        reviewed_at=reviewed_at,
        review_note="keep metadata",
        is_active=True,
    )
    trial = ScriptTrial(
        id=15,
        script_id=9,
        capture_kind="get",
        capture_id=202,
        success=True,
        self_validation_passed=True,
        validation_report_json={"ok": True},
    )
    session = _RollbackSession(script)
    session.trials.append(trial)

    with patch("webarchiver.governance.GovernanceService.get_trust_state") as get_trust_state:
        get_trust_state.return_value = {
            "script_id": 9,
            "status": "trial",
            "reviewed_at": reviewed_at.isoformat(),
            "review_note": "keep metadata",
            "recent_trials": [{"id": 15}],
        }

        summary = service.rollback_to_trial(session, script.id)

    session.refresh(script)
    assert script.status is ScriptStatus.TRIAL
    assert script.reviewed_at == reviewed_at
    assert script.review_note == "keep metadata"
    assert session.trials == [trial]
    assert session.commits == 0
    get_trust_state.assert_called_once_with(session, 9)
    assert summary == {
        "script_id": 9,
        "status": "trial",
        "reviewed_at": reviewed_at.isoformat(),
        "review_note": "keep metadata",
        "recent_trials": [{"id": 15}],
    }
