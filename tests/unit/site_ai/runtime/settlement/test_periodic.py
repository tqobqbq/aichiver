from __future__ import annotations

from types import SimpleNamespace

from uuid import UUID

import pytest

from sqlalchemy.orm import Session

from aichiver.site_ai.extensions.frontier import (
    FrontierSelection,
    ProcessingSettlementKind,
    build_terminal_processing_settlement,
)

from aichiver.site_ai.extensions.periodic import (
    PeriodicFinalSchedule,
    PeriodicSelection,
    build_success_periodic_settlement,
)

from aichiver.site_ai.runtime.context.controls import (
    PeriodicMutationOverlay,
    PeriodicPlanMutation,
    PeriodicPlanView,
)

from aichiver.site_ai.runtime.settlement import OperationSelectionConflict

from aichiver.site_ai.runtime.settlement.periodic import (
    apply_periodic_mutation_overlay,
    apply_periodic_settlement,
)

from aichiver.site_ai.runtime.settlement.process_url import apply_processing_settlement


class _Result:
    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class _RecordingSession(Session):
    def __init__(self, *, rowcount: int | tuple[int, ...] = 1) -> None:
        super().__init__()
        self.rowcounts = list(rowcount) if isinstance(rowcount, tuple) else [rowcount]
        self.flushed = False
        self.statements: list[tuple[str, dict[str, object]]] = []

    def flush(self, objects=None) -> None:
        del objects
        self.flushed = True

    def execute(self, statement, params=None, **kwargs):
        del kwargs
        self.statements.append((str(statement), dict(params or {})))
        rowcount = (
            self.rowcounts.pop(0) if len(self.rowcounts) > 1 else self.rowcounts[0]
        )
        return _Result(rowcount)

    def get_bind(self, mapper=None, *, clause=None, bind=None, **kwargs):
        del mapper, clause, bind, kwargs
        return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))


def test_periodic_settlement_matches_complete_frozen_selection() -> None:
    selection = PeriodicSelection(
        plan_id=5,
        schedule_version=3,
        enabled=True,
        next_run_at=100,
        site_ai_package_id=7,
        task_name="refresh",
        interval_seconds=60,
        apex_domain_id=None,
        last_settlement_token=None,
        consecutive_failures=2,
        settlement_token=UUID("abcdefab-cdef-4abc-9234-abcdefabcdef"),
    )
    settlement = build_success_periodic_settlement(
        selection,
        finished_at=110,
    )
    session = _RecordingSession()
    apply_periodic_settlement(session, settlement)
    sql, parameters = session.statements[0]
    assert session.flushed
    assert "schedule_version = :schedule_version" in sql
    assert "apex_domain_id IS NOT DISTINCT FROM :apex_domain_id" in sql
    assert "last_settlement_token IS NOT DISTINCT FROM" in sql
    assert parameters["new_schedule_version"] == 4
    assert parameters["new_settlement_token"] == selection.settlement_token


def _periodic_selection(
    *,
    plan_id: int = 5,
    schedule_version: int = 3,
    task_name: str = "current",
    interval_seconds: int = 60,
    next_run_at: int = 100,
    package_id: int = 7,
    token: str = "abcdefab-cdef-4abc-9234-abcdefabcdef",
) -> PeriodicSelection:
    return PeriodicSelection(
        plan_id=plan_id,
        schedule_version=schedule_version,
        enabled=True,
        next_run_at=next_run_at,
        site_ai_package_id=package_id,
        task_name=task_name,
        interval_seconds=interval_seconds,
        apex_domain_id=None,
        last_settlement_token=None,
        consecutive_failures=0,
        settlement_token=UUID(token),
    )


def _plan_view(
    plan_id: int | None,
    *,
    package_id: int = 7,
    apex_id: int | None = None,
    name: str,
    interval_seconds: int = 60,
    enabled: bool = True,
    schedule_version: int = 0,
    next_run_at: int = 100,
) -> PeriodicPlanView:
    return PeriodicPlanView(
        plan_id=plan_id,
        package_id=package_id,
        apex_id=apex_id,
        name=name,
        interval_seconds=interval_seconds,
        enabled=enabled,
        schedule_version=schedule_version,
        next_run_at=next_run_at,
    )


def test_periodic_overlay_applies_rows_in_deterministic_order() -> None:
    selection = _periodic_selection()
    current = _plan_view(
        5,
        name="current",
        schedule_version=3,
    )
    current_final = _plan_view(
        5,
        name="current",
        interval_seconds=120,
        enabled=False,
        schedule_version=3,
        next_run_at=240,
    )
    later = _plan_view(9, name="later", schedule_version=4)
    earlier = _plan_view(2, name="earlier", schedule_version=1)
    new_apex = _plan_view(None, apex_id=3, name="alpha", interval_seconds=30)
    new_package = _plan_view(None, name="zeta", interval_seconds=45)
    overlay = PeriodicMutationOverlay(
        selection,
        (
            PeriodicPlanMutation(later, None),
            PeriodicPlanMutation(None, new_apex),
            PeriodicPlanMutation(current, current_final),
            PeriodicPlanMutation(
                earlier,
                _plan_view(
                    2,
                    name="earlier",
                    enabled=False,
                    schedule_version=1,
                ),
            ),
            PeriodicPlanMutation(None, new_package),
        ),
    )
    settlement = build_success_periodic_settlement(
        selection,
        finished_at=110,
        final_schedule=PeriodicFinalSchedule(False, 120, 240),
    )
    session = _RecordingSession()

    apply_periodic_mutation_overlay(
        session,
        settlement,
        overlay,
        finished_at=110,
    )

    existing_plan_ids = [
        parameters["plan_id"]
        for _sql, parameters in session.statements
        if "plan_id" in parameters
    ]
    assert existing_plan_ids == [2, 5, 9]
    inserted_identities = [
        (parameters["apex_domain_id"], parameters["task_name"])
        for sql, parameters in session.statements
        if sql.startswith("INSERT INTO crawl_plans")
    ]
    assert inserted_identities == [(None, "zeta"), (3, "alpha")]


def test_periodic_overlay_cas_conflict_stops_the_sorted_write_phase() -> None:
    selection = _periodic_selection()
    first = _plan_view(2, name="first", schedule_version=1)
    last = _plan_view(9, name="last", schedule_version=1)
    overlay = PeriodicMutationOverlay(
        selection,
        (
            PeriodicPlanMutation(last, None),
            PeriodicPlanMutation(first, None),
        ),
    )
    settlement = build_success_periodic_settlement(selection, finished_at=110)
    session = _RecordingSession(rowcount=(1, 0, 1))

    with pytest.raises(OperationSelectionConflict):
        apply_periodic_mutation_overlay(
            session,
            settlement,
            overlay,
            finished_at=110,
        )

    attempted_plan_ids = [
        parameters["plan_id"]
        for _sql, parameters in session.statements
        if "plan_id" in parameters
    ]
    assert attempted_plan_ids == [2, 5]


def test_zero_row_cas_is_a_selection_conflict() -> None:
    settlement = build_terminal_processing_settlement(
        FrontierSelection(7, 100, None, None),
        outcome=ProcessingSettlementKind.SKIPPED,
        database_now=100,
    )
    with pytest.raises(OperationSelectionConflict):
        apply_processing_settlement(_RecordingSession(rowcount=0), settlement)
