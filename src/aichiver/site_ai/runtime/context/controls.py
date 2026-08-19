"""Transaction-bound periodic and frontend controls for trusted packages."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.orm import Session

from aichiver.db.models.base import PROJECT_SECOND_NOW_SQL
from aichiver.db.models import CrawlPlan, FrontendRegistration
from aichiver.integer_limits import SIGNED_INT32_MAX, validate_signed_int32
from aichiver.site_ai.extensions.frontend import FrontendRegistrationIdentity
from aichiver.site_ai.extensions.periodic import (
    PeriodicSelection,
    checked_next_schedule_version,
    checked_periodic_next_run,
)
from aichiver.time import (
    decode_project_second,
    encode_project_second,
    validate_project_second,
)

_PERIODIC_MUTATION_LOCK_CLASS = 1_463_897_541


class PeriodicPlanNotFound(LookupError):
    """The package-owned plan identity does not exist."""


class PeriodicPlanConflict(RuntimeError):
    """A plan changed after the helper read its schedule version."""


class FrontendRegistrationConflict(RuntimeError):
    """A frontend registration changed during a helper mutation."""


@dataclass(frozen=True, slots=True)
class PeriodicPlanView:
    """The scheduling fields visible to package code after one helper call."""

    # A newly staged registration has no durable ID until successful
    # settlement. Existing plans always retain their positive database ID.
    plan_id: int | None
    package_id: int
    apex_id: int | None
    name: str
    interval_seconds: int
    enabled: bool
    schedule_version: int
    next_run_at: int


@dataclass(frozen=True, slots=True)
class PeriodicPlanMutation:
    """One plan identity's folded read baseline and final helper state."""

    baseline: PeriodicPlanView | None
    final: PeriodicPlanView | None

    def __post_init__(self) -> None:
        baseline = self.baseline
        final = self.final
        if baseline is None:
            if final is None:
                raise ValueError("a mutation requires a baseline or final plan")
            if final.plan_id is not None or final.schedule_version != 0:
                raise ValueError("a new plan must have no ID and schedule_version 0")
            return
        if baseline.plan_id is None:
            raise ValueError("an existing plan baseline requires a plan ID")
        if final is not None and (
            final.plan_id != baseline.plan_id
            or final.package_id != baseline.package_id
            or final.apex_id != baseline.apex_id
            or final.name != baseline.name
            or final.schedule_version != baseline.schedule_version
        ):
            raise ValueError("a folded mutation cannot change plan identity")
        if final == baseline:
            raise ValueError("an unchanged plan is not a mutation")

    @property
    def identity(self) -> tuple[int, int | None, str]:
        plan = self.baseline or self.final
        if plan is None:  # pragma: no cover - rejected by __post_init__
            raise AssertionError("mutation identity is unavailable")
        return (plan.package_id, plan.apex_id, plan.name)

    @property
    def plan_id(self) -> int | None:
        return None if self.baseline is None else self.baseline.plan_id


@dataclass(frozen=True, slots=True)
class PeriodicMutationOverlay:
    """All typed periodic helper mutations from one periodic invocation."""

    selection: PeriodicSelection
    mutations: tuple[PeriodicPlanMutation, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.selection, PeriodicSelection):
            raise TypeError("selection must be a PeriodicSelection")
        if type(self.mutations) is not tuple or any(
            type(mutation) is not PeriodicPlanMutation for mutation in self.mutations
        ):
            raise TypeError("mutations must be a tuple of PeriodicPlanMutation")
        identities = tuple(mutation.identity for mutation in self.mutations)
        if len(identities) != len(set(identities)):
            raise ValueError("periodic mutations must have unique identities")
        plan_ids = tuple(
            mutation.plan_id
            for mutation in self.mutations
            if mutation.plan_id is not None
        )
        if len(plan_ids) != len(set(plan_ids)):
            raise ValueError("existing periodic mutations must have unique plan IDs")
        current = next(
            (
                mutation
                for mutation in self.mutations
                if mutation.plan_id == self.selection.plan_id
            ),
            None,
        )
        if current is not None and current.baseline != _view_from_selection(
            self.selection
        ):
            raise ValueError("current plan mutation must use the frozen selection")


@dataclass(slots=True)
class _StagedPeriodicPlan:
    baseline: PeriodicPlanView | None
    final: PeriodicPlanView | None


class DirectPeriodicControl:
    """Implement ``ctx.periodic`` inside an operation's root transaction.

    During a periodic invocation every helper mutation is folded in memory and
    reads observe that final state. Settlement later applies the complete
    invocation overlay in one deterministic, CAS-protected write phase.
    Outside a periodic invocation (notably lifecycle prepare), commands retain
    their immediate transaction-bound behavior.
    """

    def __init__(
        self,
        session: Session,
        package_id: int,
        *,
        periodic_selection: PeriodicSelection | None = None,
    ) -> None:
        if not isinstance(session, Session):
            raise TypeError("direct periodic control requires a SQLAlchemy Session")
        self._session = session
        self._package_id = validate_signed_int32(package_id, label="package_id")
        if periodic_selection is not None and not isinstance(
            periodic_selection, PeriodicSelection
        ):
            raise TypeError("periodic_selection must be a PeriodicSelection or None")
        self._periodic_selection = periodic_selection
        self._staged: dict[tuple[int | None, str], _StagedPeriodicPlan] = {}
        if (
            periodic_selection is not None
            and periodic_selection.site_ai_package_id == self._package_id
        ):
            baseline = _view_from_selection(periodic_selection)
            self._staged[(baseline.apex_id, baseline.name)] = _StagedPeriodicPlan(
                baseline=baseline,
                final=baseline,
            )
        self._mutation_lock_acquired = False

    @property
    def staged_mutations(self) -> tuple[PeriodicPlanMutation, ...]:
        """Return this package control's deterministic net mutation snapshot."""

        if self._periodic_selection is None:
            return ()
        mutations = tuple(
            PeriodicPlanMutation(state.baseline, state.final)
            for state in self._staged.values()
            if state.baseline != state.final
        )
        return tuple(sorted(mutations, key=_mutation_sort_key))

    def register(
        self,
        name: str,
        interval_seconds: int,
        *,
        apex_id: int | None = None,
    ) -> PeriodicPlanView:
        task_name = _task_name(name)
        interval = _interval_seconds(interval_seconds)
        apex = _optional_id(apex_id, label="apex_id")
        if self._periodic_selection is not None:
            return self._stage_register(task_name, apex, interval)

        self._serialize_mutations()
        current = self._read(task_name, apex)
        if current is None:
            now = _database_now(self._session)
            return self._insert(
                task_name,
                apex,
                interval_seconds=interval,
                database_now=now,
            )
        if current.interval_seconds == interval:
            return current
        return self._update(current, interval_seconds=interval)

    def unregister(self, name: str, *, apex_id: int | None = None) -> None:
        task_name = _task_name(name)
        apex = _optional_id(apex_id, label="apex_id")
        if self._periodic_selection is not None:
            self._stage_unregister(task_name, apex)
            return

        self._serialize_mutations()
        current = self._read(task_name, apex)
        if current is None:
            return
        result = self._session.execute(
            delete(CrawlPlan).where(
                CrawlPlan.id == current.plan_id,
                CrawlPlan.site_ai_package_id == self._package_id,
                CrawlPlan.schedule_version == current.schedule_version,
            )
        )
        if result.rowcount != 1:
            raise PeriodicPlanConflict("crawl plan changed during unregister")

    def enable(
        self,
        name: str,
        *,
        apex_id: int | None = None,
        run_now: bool = True,
    ) -> PeriodicPlanView:
        if type(run_now) is not bool:
            raise TypeError("run_now must be a boolean")
        task_name = _task_name(name)
        apex = _optional_id(apex_id, label="apex_id")
        if self._periodic_selection is not None:
            return self._stage_enable(task_name, apex, run_now=run_now)

        self._serialize_mutations()
        current = self._require(task_name, apex)
        now = _database_now(self._session)
        next_run = (
            now
            if run_now
            else checked_periodic_next_run(
                finished_at=now,
                interval_seconds=current.interval_seconds,
            )
        )
        if current.enabled and current.next_run_at == next_run:
            return current
        return self._update(
            current,
            enabled=True,
            next_run_at=next_run,
            database_now=now,
        )

    def disable(
        self,
        name: str,
        *,
        apex_id: int | None = None,
    ) -> PeriodicPlanView:
        task_name = _task_name(name)
        apex = _optional_id(apex_id, label="apex_id")
        if self._periodic_selection is not None:
            return self._stage_disable(task_name, apex)

        self._serialize_mutations()
        current = self._require(task_name, apex)
        if not current.enabled:
            return current
        return self._update(current, enabled=False)

    def _serialize_mutations(self) -> None:
        """Serialize typed multi-plan changes for this package transaction."""

        if self._mutation_lock_acquired:
            return
        acquire_periodic_mutation_lock(self._session, self._package_id)
        self._mutation_lock_acquired = True

    def _stage_register(
        self,
        task_name: str,
        apex_id: int | None,
        interval_seconds: int,
    ) -> PeriodicPlanView:
        state = self._staged_plan(task_name, apex_id)
        current = state.final
        if current is not None and current.interval_seconds == interval_seconds:
            return current
        self._check_staged_update_version(state)
        if current is None:
            now = _database_now(self._session)
            baseline = state.baseline
            current = PeriodicPlanView(
                plan_id=None if baseline is None else baseline.plan_id,
                package_id=self._package_id,
                apex_id=apex_id,
                name=task_name,
                interval_seconds=interval_seconds,
                enabled=True,
                schedule_version=(0 if baseline is None else baseline.schedule_version),
                next_run_at=checked_periodic_next_run(
                    finished_at=now,
                    interval_seconds=interval_seconds,
                ),
            )
        else:
            current = _copy_view(current, interval_seconds=interval_seconds)
        state.final = current
        return current

    def _stage_unregister(self, task_name: str, apex_id: int | None) -> None:
        self._staged_plan(task_name, apex_id).final = None

    def _stage_enable(
        self,
        task_name: str,
        apex_id: int | None,
        *,
        run_now: bool,
    ) -> PeriodicPlanView:
        state = self._staged_plan(task_name, apex_id)
        current = self._require_staged(state, task_name)
        now = _database_now(self._session)
        next_run = (
            now
            if run_now
            else checked_periodic_next_run(
                finished_at=now,
                interval_seconds=current.interval_seconds,
            )
        )
        if current.enabled and current.next_run_at == next_run:
            return current
        self._check_staged_update_version(state)
        current = _copy_view(current, enabled=True, next_run_at=next_run)
        state.final = current
        return current

    def _stage_disable(
        self,
        task_name: str,
        apex_id: int | None,
    ) -> PeriodicPlanView:
        state = self._staged_plan(task_name, apex_id)
        current = self._require_staged(state, task_name)
        if not current.enabled:
            return current
        self._check_staged_update_version(state)
        current = _copy_view(current, enabled=False)
        state.final = current
        return current

    def _staged_plan(
        self,
        task_name: str,
        apex_id: int | None,
    ) -> _StagedPeriodicPlan:
        key = (apex_id, task_name)
        state = self._staged.get(key)
        if state is not None:
            return state
        baseline = self._read_overlay(task_name, apex_id)
        state = _StagedPeriodicPlan(baseline=baseline, final=baseline)
        self._staged[key] = state
        return state

    @staticmethod
    def _check_staged_update_version(state: _StagedPeriodicPlan) -> None:
        if state.baseline is not None:
            checked_next_schedule_version(state.baseline.schedule_version)

    @staticmethod
    def _require_staged(
        state: _StagedPeriodicPlan,
        task_name: str,
    ) -> PeriodicPlanView:
        current = state.final
        if current is None:
            raise PeriodicPlanNotFound(f"crawl plan is not registered: {task_name!r}")
        return current

    def _read_overlay(
        self,
        task_name: str,
        apex_id: int | None,
    ) -> PeriodicPlanView | None:
        statement = select(*_PLAN_COLUMNS).where(
            CrawlPlan.site_ai_package_id == self._package_id,
            CrawlPlan.task_name == task_name,
            _apex_predicate(apex_id),
        )
        row = self._session.execute(statement).mappings().one_or_none()
        return None if row is None else _view_from_mapping(row)

    def _read(self, task_name: str, apex_id: int | None) -> PeriodicPlanView | None:
        self._session.flush()
        statement = select(*_PLAN_COLUMNS).where(
            CrawlPlan.site_ai_package_id == self._package_id,
            CrawlPlan.task_name == task_name,
            _apex_predicate(apex_id),
        )
        row = self._session.execute(statement).mappings().one_or_none()
        return None if row is None else _view_from_mapping(row)

    def _require(self, task_name: str, apex_id: int | None) -> PeriodicPlanView:
        current = self._read(task_name, apex_id)
        if current is None:
            raise PeriodicPlanNotFound(f"crawl plan is not registered: {task_name!r}")
        return current

    def _insert(
        self,
        task_name: str,
        apex_id: int | None,
        *,
        interval_seconds: int,
        database_now: int,
    ) -> PeriodicPlanView:
        next_run = checked_periodic_next_run(
            finished_at=database_now,
            interval_seconds=interval_seconds,
        )
        timestamp = decode_project_second(database_now)
        row = (
            self._session.execute(
                insert(CrawlPlan)
                .values(
                    site_ai_package_id=self._package_id,
                    apex_domain_id=apex_id,
                    task_name=task_name,
                    interval_seconds=interval_seconds,
                    enabled=True,
                    schedule_version=0,
                    last_settlement_token=None,
                    consecutive_failures=0,
                    last_run_at=None,
                    next_run_at=decode_project_second(next_run),
                    last_error=None,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
                .returning(*_PLAN_COLUMNS)
            )
            .mappings()
            .one()
        )
        return _view_from_mapping(row)

    def _update(
        self,
        current: PeriodicPlanView,
        *,
        interval_seconds: int | None = None,
        enabled: bool | None = None,
        next_run_at: int | None = None,
        database_now: int | None = None,
    ) -> PeriodicPlanView:
        new_version = checked_next_schedule_version(current.schedule_version)
        now = _database_now(self._session) if database_now is None else database_now
        values: dict[str, object] = {
            "schedule_version": new_version,
            "updated_at": decode_project_second(now),
        }
        if interval_seconds is not None:
            values["interval_seconds"] = interval_seconds
        if enabled is not None:
            values["enabled"] = enabled
        if next_run_at is not None:
            values["next_run_at"] = decode_project_second(next_run_at)
        row = (
            self._session.execute(
                update(CrawlPlan)
                .where(
                    CrawlPlan.id == current.plan_id,
                    CrawlPlan.site_ai_package_id == self._package_id,
                    CrawlPlan.schedule_version == current.schedule_version,
                )
                .values(**values)
                .returning(*_PLAN_COLUMNS)
                .execution_options(synchronize_session=False)
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise PeriodicPlanConflict("crawl plan schedule version changed")
        return _view_from_mapping(row)


class DirectFrontendRegistration:
    """Implement the lifecycle-prepare-only ``ctx.frontend`` helper."""

    def __init__(self, session: Session, package_id: int) -> None:
        if not isinstance(session, Session):
            raise TypeError("frontend registration requires a SQLAlchemy Session")
        self._session = session
        self._package_id = validate_signed_int32(package_id, label="package_id")

    def register(self, *, name: str, static_root: str) -> FrontendRegistrationIdentity:
        identity = FrontendRegistrationIdentity(name=name, static_root=static_root)
        self._session.flush()
        current = self._session.execute(
            select(
                FrontendRegistration.registered_name,
                FrontendRegistration.static_root,
            ).where(FrontendRegistration.package_id == self._package_id)
        ).one_or_none()
        if current is not None and (
            current.registered_name,
            current.static_root,
        ) == (identity.name, identity.static_root):
            return identity

        now = decode_project_second(_database_now(self._session))
        if current is None:
            self._session.execute(
                insert(FrontendRegistration).values(
                    package_id=self._package_id,
                    registered_name=identity.name,
                    static_root=identity.static_root,
                    created_at=now,
                    updated_at=now,
                )
            )
            return identity

        result = self._session.execute(
            update(FrontendRegistration)
            .where(
                FrontendRegistration.package_id == self._package_id,
                FrontendRegistration.registered_name == current.registered_name,
                FrontendRegistration.static_root == current.static_root,
            )
            .values(
                registered_name=identity.name,
                static_root=identity.static_root,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise FrontendRegistrationConflict(
                "frontend registration changed during update"
            )
        return identity

    def unregister(self) -> None:
        self._session.flush()
        current = self._session.execute(
            select(
                FrontendRegistration.registered_name,
                FrontendRegistration.static_root,
            ).where(FrontendRegistration.package_id == self._package_id)
        ).one_or_none()
        if current is None:
            return
        result = self._session.execute(
            delete(FrontendRegistration).where(
                FrontendRegistration.package_id == self._package_id,
                FrontendRegistration.registered_name == current.registered_name,
                FrontendRegistration.static_root == current.static_root,
            )
        )
        if result.rowcount != 1:
            raise FrontendRegistrationConflict(
                "frontend registration changed during unregister"
            )


_PLAN_COLUMNS = (
    CrawlPlan.id,
    CrawlPlan.site_ai_package_id,
    CrawlPlan.apex_domain_id,
    CrawlPlan.task_name,
    CrawlPlan.interval_seconds,
    CrawlPlan.enabled,
    CrawlPlan.schedule_version,
    CrawlPlan.next_run_at,
)


def _database_now(session: Session) -> int:
    value = session.scalar(text(f"SELECT {PROJECT_SECOND_NOW_SQL}"))
    return validate_project_second(value)


def acquire_periodic_mutation_lock(session: Session, package_id: int) -> None:
    """Take the short transaction lock used by typed periodic mutations."""

    if session.get_bind().dialect.name != "postgresql":
        return
    session.execute(
        text("SELECT pg_advisory_xact_lock(:class_id, :package_id)"),
        {
            "class_id": _PERIODIC_MUTATION_LOCK_CLASS,
            "package_id": package_id,
        },
    )


def _view_from_selection(selection: PeriodicSelection) -> PeriodicPlanView:
    return PeriodicPlanView(
        plan_id=selection.plan_id,
        package_id=selection.site_ai_package_id,
        apex_id=selection.apex_domain_id,
        name=selection.task_name,
        interval_seconds=selection.interval_seconds,
        enabled=selection.enabled,
        schedule_version=selection.schedule_version,
        next_run_at=selection.next_run_at,
    )


def _view_from_mapping(row: object) -> PeriodicPlanView:
    return PeriodicPlanView(
        plan_id=int(row["id"]),  # type: ignore[index]
        package_id=int(row["site_ai_package_id"]),  # type: ignore[index]
        apex_id=(
            None
            if row["apex_domain_id"] is None  # type: ignore[index]
            else int(row["apex_domain_id"])  # type: ignore[index]
        ),
        name=str(row["task_name"]),  # type: ignore[index]
        interval_seconds=int(row["interval_seconds"]),  # type: ignore[index]
        enabled=bool(row["enabled"]),  # type: ignore[index]
        schedule_version=int(row["schedule_version"]),  # type: ignore[index]
        next_run_at=encode_project_second(row["next_run_at"]),  # type: ignore[index]
    )


def _copy_view(
    current: PeriodicPlanView,
    *,
    interval_seconds: int | None = None,
    enabled: bool | None = None,
    next_run_at: int | None = None,
) -> PeriodicPlanView:
    return PeriodicPlanView(
        plan_id=current.plan_id,
        package_id=current.package_id,
        apex_id=current.apex_id,
        name=current.name,
        interval_seconds=(
            current.interval_seconds if interval_seconds is None else interval_seconds
        ),
        enabled=current.enabled if enabled is None else enabled,
        schedule_version=current.schedule_version,
        next_run_at=current.next_run_at if next_run_at is None else next_run_at,
    )


def _mutation_sort_key(
    mutation: PeriodicPlanMutation,
) -> tuple[bool, int, int, bool, int, str]:
    package_id, apex_id, task_name = mutation.identity
    return (
        mutation.plan_id is None,
        0 if mutation.plan_id is None else mutation.plan_id,
        package_id,
        apex_id is not None,
        0 if apex_id is None else apex_id,
        task_name,
    )


def _apex_predicate(apex_id: int | None) -> object:
    return (
        CrawlPlan.apex_domain_id.is_(None)
        if apex_id is None
        else CrawlPlan.apex_domain_id == apex_id
    )


def _optional_id(value: object, *, label: str) -> int | None:
    if value is None:
        return None
    return validate_signed_int32(value, label=label)


def _interval_seconds(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("interval_seconds must be an integer")
    if not 1 <= value <= SIGNED_INT32_MAX:
        raise ValueError(f"interval_seconds must be in 1..{SIGNED_INT32_MAX}")
    return value


def _task_name(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("periodic task name must be text")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError("periodic task name must be valid UTF-8") from exc
    if not 1 <= size <= 200:
        raise ValueError("periodic task name must contain 1..200 UTF-8 bytes")
    return value


__all__ = [
    "DirectFrontendRegistration",
    "DirectPeriodicControl",
    "FrontendRegistrationConflict",
    "PeriodicMutationOverlay",
    "PeriodicPlanConflict",
    "PeriodicPlanMutation",
    "PeriodicPlanNotFound",
    "PeriodicPlanView",
]
