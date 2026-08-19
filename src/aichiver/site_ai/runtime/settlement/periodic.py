"""Periodic plan binding, deterministic overlay CAS, and failure settlement."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, CrawlPlan, SiteAiPackage
from aichiver.site_ai.extensions.periodic import (
    PeriodicFinalSchedule,
    PeriodicPlanSnapshot,
    PeriodicSettlement,
    PeriodicSettlementKind,
    build_failure_periodic_settlement,
    build_success_periodic_settlement,
    checked_next_schedule_version,
    selection_is_current_and_due,
)
from aichiver.site_ai.runtime.context.controls import (
    PeriodicMutationOverlay,
    PeriodicPlanMutation,
    acquire_periodic_mutation_lock,
)
from aichiver.site_ai.runtime.protocol.operations import PeriodicOperation
from aichiver.site_ai.runtime.settlement.errors import (
    OperationSelectionConflict,
    OperationSettlementError,
)
from aichiver.site_ai.runtime.settlement.models import PeriodicBinding
from aichiver.site_ai.runtime.settlement.transactions import (
    independent_session,
    read_database_project_second,
    require_one_row,
    require_session,
)
from aichiver.time import encode_project_second, validate_project_second


def load_periodic(
    session: Session,
    operation: PeriodicOperation,
) -> PeriodicBinding | None:
    if type(operation) is not PeriodicOperation:
        raise TypeError("operation must be PeriodicOperation")
    row = _periodic_snapshot(session, operation.selection.plan_id)
    now = read_database_project_second(session)
    if row is None or not selection_is_current_and_due(
        operation.selection,
        row,
        database_now=now,
    ):
        return None
    package_active = session.scalar(
        select(SiteAiPackage.is_active).where(
            SiteAiPackage.id == row.site_ai_package_id
        )
    )
    if package_active is not True:
        return None
    hostname: str | None = None
    if row.apex_domain_id is not None:
        apex = session.execute(
            select(
                ApexDomain.apex_hostname,
                ApexDomain.status,
            ).where(ApexDomain.id == row.apex_domain_id)
        ).one_or_none()
        if apex is None or apex.status != ApexDomainStatus.ACTIVE:
            return None
        hostname = str(apex.apex_hostname)
    return PeriodicBinding(
        package_id=row.site_ai_package_id,
        apex_domain_id=row.apex_domain_id,
        apex_hostname=hostname,
    )


def settle_periodic(
    session: Session,
    overlay_provider: Callable[[], PeriodicMutationOverlay | None] | None,
    operation: PeriodicOperation,
) -> None:
    if type(operation) is not PeriodicOperation:
        raise TypeError("operation must be PeriodicOperation")
    overlay = None if overlay_provider is None else overlay_provider()
    if overlay is None:
        overlay = PeriodicMutationOverlay(operation.selection, ())
    elif (
        type(overlay) is not PeriodicMutationOverlay
        or overlay.selection != operation.selection
    ):
        raise OperationSettlementError(
            "periodic helper overlay does not match the frozen selection"
        )
    current_mutation = next(
        (
            mutation
            for mutation in overlay.mutations
            if mutation.plan_id == operation.selection.plan_id
        ),
        None,
    )
    final = None if current_mutation is None else current_mutation.final
    finished_at = read_database_project_second(session)
    settlement = build_success_periodic_settlement(
        operation.selection,
        finished_at=finished_at,
        final_schedule=(
            None
            if current_mutation is None or final is None
            else PeriodicFinalSchedule(
                enabled=final.enabled,
                interval_seconds=final.interval_seconds,
                next_run_at=final.next_run_at,
            )
        ),
        delete_current_plan=current_mutation is not None and final is None,
    )
    apply_periodic_mutation_overlay(
        session,
        settlement,
        overlay,
        finished_at=finished_at,
    )


def record_periodic_failure(
    session_factory: Callable[[], Session],
    operation: PeriodicOperation,
    failure: BaseException,
) -> None:
    if type(operation) is not PeriodicOperation:
        raise TypeError("operation must be PeriodicOperation")
    with independent_session(session_factory) as session:
        settlement = build_failure_periodic_settlement(
            operation.selection,
            finished_at=read_database_project_second(session),
            last_error=f"{type(failure).__name__}: {failure}",
        )
        apply_periodic_settlement(session, settlement)
        session.commit()


def apply_periodic_settlement(
    session: Session,
    settlement: PeriodicSettlement,
) -> None:
    """Apply one exact plan-selection CAS without committing the session."""

    require_session(session)
    if type(settlement) is not PeriodicSettlement:
        raise TypeError("settlement must be PeriodicSettlement")
    session.flush()
    selection = settlement.selection
    baseline: dict[str, object] = {
        "plan_id": selection.plan_id,
        "schedule_version": selection.schedule_version,
        "enabled": selection.enabled,
        "next_run_at": selection.next_run_at,
        "site_ai_package_id": selection.site_ai_package_id,
        "task_name": selection.task_name,
        "interval_seconds": selection.interval_seconds,
        "apex_domain_id": selection.apex_domain_id,
        "last_settlement_token": selection.last_settlement_token,
        "consecutive_failures": selection.consecutive_failures,
    }
    predicate = (
        " WHERE id = :plan_id"
        " AND schedule_version = :schedule_version"
        " AND enabled = :enabled"
        " AND next_run_at = :next_run_at"
        " AND site_ai_package_id = :site_ai_package_id"
        " AND task_name = :task_name"
        " AND interval_seconds = :interval_seconds"
        " AND apex_domain_id IS NOT DISTINCT FROM :apex_domain_id"
        " AND last_settlement_token IS NOT DISTINCT FROM :last_settlement_token"
        " AND consecutive_failures = :consecutive_failures"
    )
    if settlement.delete_current_plan:
        result = session.execute(text("DELETE FROM crawl_plans" + predicate), baseline)
        require_one_row(result, "periodic")
        return

    values = {
        **baseline,
        "new_schedule_version": settlement.new_schedule_version,
        "new_enabled": settlement.enabled,
        "new_interval_seconds": settlement.interval_seconds,
        "last_run_at": settlement.last_run_at,
        "new_next_run_at": settlement.next_run_at,
        "new_consecutive_failures": settlement.consecutive_failures,
        "last_error": settlement.last_error,
        "new_settlement_token": selection.settlement_token,
    }
    result = session.execute(
        text(
            "UPDATE crawl_plans SET"
            " schedule_version = :new_schedule_version,"
            " enabled = :new_enabled,"
            " interval_seconds = :new_interval_seconds,"
            " last_run_at = :last_run_at,"
            " next_run_at = :new_next_run_at,"
            " consecutive_failures = :new_consecutive_failures,"
            " last_error = :last_error,"
            " last_settlement_token = :new_settlement_token,"
            " updated_at = public.aichiver_project_second(clock_timestamp())"
            + predicate
        ),
        values,
    )
    require_one_row(result, "periodic")


def apply_periodic_mutation_overlay(
    session: Session,
    settlement: PeriodicSettlement,
    overlay: PeriodicMutationOverlay,
    *,
    finished_at: int,
) -> None:
    """Apply a periodic success and all helper mutations atomically.

    Locks, existing-row CAS writes, and new identities are ordered by their
    ownership keys so concurrent cross-mutating operations cannot deadlock.
    The caller owns the root commit or rollback.
    """

    require_session(session)
    if type(settlement) is not PeriodicSettlement:
        raise TypeError("settlement must be a PeriodicSettlement")
    if settlement.kind is not PeriodicSettlementKind.SUCCESS:
        raise ValueError("a periodic helper overlay requires success settlement")
    if type(overlay) is not PeriodicMutationOverlay:
        raise TypeError("overlay must be a PeriodicMutationOverlay")
    if overlay.selection != settlement.selection:
        raise ValueError("overlay and settlement selections must match")
    timestamp = validate_project_second(finished_at)

    session.flush()
    package_ids = {settlement.selection.site_ai_package_id}
    package_ids.update(mutation.identity[0] for mutation in overlay.mutations)
    for package_id in sorted(package_ids):
        acquire_periodic_mutation_lock(session, package_id)

    existing: dict[int, PeriodicPlanMutation] = {}
    for mutation in overlay.mutations:
        if mutation.plan_id is not None:
            existing[mutation.plan_id] = mutation
    current_plan_id = settlement.selection.plan_id
    for plan_id in sorted({current_plan_id, *existing}):
        if plan_id == current_plan_id:
            apply_periodic_settlement(session, settlement)
            continue
        _apply_existing_periodic_mutation(
            session,
            existing[plan_id],
            updated_at=timestamp,
        )

    new_mutations = (
        mutation for mutation in overlay.mutations if mutation.baseline is None
    )
    for mutation in sorted(new_mutations, key=_new_periodic_mutation_sort_key):
        _insert_new_periodic_mutation(session, mutation, created_at=timestamp)


def require_periodic_binding(
    value: object,
    operation: PeriodicOperation,
) -> PeriodicBinding | None:
    if value is None:
        return None
    if type(value) is not PeriodicBinding:
        raise TypeError("load_periodic must return PeriodicBinding or None")
    selection = operation.selection
    if value.package_id != selection.site_ai_package_id:
        raise OperationSelectionConflict(
            "reloaded periodic plan does not match the selected package"
        )
    if value.apex_domain_id != selection.apex_domain_id:
        raise OperationSelectionConflict(
            "reloaded periodic plan does not match the selected apex"
        )
    return value


def _periodic_snapshot(
    session: Session,
    plan_id: int,
) -> PeriodicPlanSnapshot | None:
    row = session.execute(
        select(
            CrawlPlan.id,
            CrawlPlan.schedule_version,
            CrawlPlan.enabled,
            CrawlPlan.next_run_at,
            CrawlPlan.site_ai_package_id,
            CrawlPlan.task_name,
            CrawlPlan.interval_seconds,
            CrawlPlan.apex_domain_id,
            CrawlPlan.last_settlement_token,
            CrawlPlan.consecutive_failures,
        ).where(CrawlPlan.id == plan_id)
    ).one_or_none()
    if row is None:
        return None
    return PeriodicPlanSnapshot(
        plan_id=int(row.id),
        schedule_version=int(row.schedule_version),
        enabled=bool(row.enabled),
        next_run_at=encode_project_second(row.next_run_at),
        site_ai_package_id=int(row.site_ai_package_id),
        task_name=str(row.task_name),
        interval_seconds=int(row.interval_seconds),
        apex_domain_id=(
            None if row.apex_domain_id is None else int(row.apex_domain_id)
        ),
        last_settlement_token=row.last_settlement_token,
        consecutive_failures=int(row.consecutive_failures),
    )


def _apply_existing_periodic_mutation(
    session: Session,
    mutation: PeriodicPlanMutation,
    *,
    updated_at: int,
) -> None:
    baseline = mutation.baseline
    if baseline is None or baseline.plan_id is None:
        raise ValueError("existing periodic mutation requires a baseline plan")
    parameters: dict[str, object] = {
        "plan_id": baseline.plan_id,
        "site_ai_package_id": baseline.package_id,
        "schedule_version": baseline.schedule_version,
    }
    if mutation.final is None:
        result = session.execute(
            text(
                "DELETE FROM crawl_plans"
                " WHERE id = :plan_id"
                " AND site_ai_package_id = :site_ai_package_id"
                " AND schedule_version = :schedule_version"
            ),
            parameters,
        )
        require_one_row(result, "periodic helper")
        return

    final = mutation.final
    parameters.update(
        {
            "new_schedule_version": checked_next_schedule_version(
                baseline.schedule_version
            ),
            "enabled": final.enabled,
            "interval_seconds": final.interval_seconds,
            "next_run_at": final.next_run_at,
            "updated_at": updated_at,
        }
    )
    result = session.execute(
        text(
            "UPDATE crawl_plans SET"
            " schedule_version = :new_schedule_version,"
            " enabled = :enabled,"
            " interval_seconds = :interval_seconds,"
            " next_run_at = :next_run_at,"
            " updated_at = :updated_at"
            " WHERE id = :plan_id"
            " AND site_ai_package_id = :site_ai_package_id"
            " AND schedule_version = :schedule_version"
        ),
        parameters,
    )
    require_one_row(result, "periodic helper")


def _insert_new_periodic_mutation(
    session: Session,
    mutation: PeriodicPlanMutation,
    *,
    created_at: int,
) -> None:
    final = mutation.final
    if mutation.baseline is not None or final is None:
        raise ValueError("new periodic mutation requires a final plan")
    result = session.execute(
        text(
            "INSERT INTO crawl_plans ("
            " site_ai_package_id, apex_domain_id, task_name, interval_seconds,"
            " enabled, schedule_version, last_settlement_token,"
            " consecutive_failures, last_run_at, next_run_at, last_error,"
            " created_at, updated_at"
            ") VALUES ("
            " :site_ai_package_id, :apex_domain_id, :task_name,"
            " :interval_seconds, :enabled, 0, NULL, 0, NULL, :next_run_at,"
            " NULL, :created_at, :created_at"
            ") ON CONFLICT DO NOTHING"
        ),
        {
            "site_ai_package_id": final.package_id,
            "apex_domain_id": final.apex_id,
            "task_name": final.name,
            "interval_seconds": final.interval_seconds,
            "enabled": final.enabled,
            "next_run_at": final.next_run_at,
            "created_at": created_at,
        },
    )
    require_one_row(result, "periodic helper insert")


def _new_periodic_mutation_sort_key(
    mutation: PeriodicPlanMutation,
) -> tuple[int, bool, int, str]:
    package_id, apex_id, task_name = mutation.identity
    return (
        package_id,
        apex_id is not None,
        0 if apex_id is None else apex_id,
        task_name,
    )


__all__ = [
    "apply_periodic_mutation_overlay",
    "apply_periodic_settlement",
    "load_periodic",
    "record_periodic_failure",
    "require_periodic_binding",
    "settle_periodic",
]
