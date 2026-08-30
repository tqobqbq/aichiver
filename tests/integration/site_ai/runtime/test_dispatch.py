from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from site_package_sdk import (
    CaptureRef,
    FrontendActionRequest,
    ProcessUrlRequest,
)
from aichiver.site_ai.extensions.frontier import FrontierSelection
from aichiver.site_ai.extensions.periodic import PeriodicSelection
from aichiver.site_ai.runtime.context.base import (
    DirectContextDependencies,
    RouteIdentity,
)
from aichiver.site_ai.runtime.context.factory import DirectContextFactory
from aichiver.site_ai.runtime.dispatch import dispatch_envelope, dispatch_operation
from aichiver.site_ai.runtime.learning_rpc.proxy import (
    UNAVAILABLE_LEARNING,
)
from aichiver.site_ai.runtime.protocol.codec import encode_operation_envelope
from aichiver.site_ai.runtime.protocol.services import OperationServices
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    FrontendActionOperation,
    OperationEnvelope,
    PeriodicOperation,
    ProcessUrlOperation,
    RenderOperation,
    ValidationOperation,
)
from aichiver.site_ai.runtime.package_registry import (
    LivePackageUnavailable,
    PackageRegistry,
    PackageSnapshot,
)
from aichiver.site_ai.runtime.settlement.errors import (
    FrontendActionOutcomeIndeterminate,
    OperationSelectionConflict,
    ProcessUrlCommitOutcomeUnknown,
)
from aichiver.site_ai.runtime.settlement.models import (
    PeriodicBinding,
    ProcessUrlBinding,
    RenderBinding,
)
from aichiver.site_ai.runtime.validation import PackageReturnContractError

pytestmark = pytest.mark.integration


class _Unused:
    pass


class _Snapshots:
    def __init__(
        self,
        *,
        candidate: PackageSnapshot,
        activation: PackageSnapshot,
        frontend: PackageSnapshot,
    ) -> None:
        self.candidate = candidate
        self.activation = activation
        self.frontend = frontend
        self.candidate_frontend_validator = None

    def validation(self, operation):
        del operation
        return self.candidate

    def activation_prepare(self, operation):
        del operation
        return self.activation

    def validate_candidate_frontend(self, snapshot):
        validator = self.candidate_frontend_validator
        if validator is not None:
            validator(snapshot)

    def frontend_action(self, operation):
        del operation
        return self.frontend


class _Settlement:
    def __init__(self, session: Session, engine, package_id: int) -> None:
        self.session = session
        self.engine = engine
        self.package_id = package_id
        self.process_path = "complete"
        self.periodic_stale = False
        self.process_conflict = False
        self.deferred_fetch_failure_calls = 0

    def load_process_url(self, operation):
        return ProcessUrlBinding(
            package_id=self.package_id,
            request=ProcessUrlRequest(
                url=f"https://example.com/{self.process_path}",
                url_id=operation.selection.url_id,
                apex_domain_id=3,
                apex_hostname="example.com",
            ),
        )

    def settle_process_url(self, operation, result):
        del operation, result
        if self.process_conflict:
            raise OperationSelectionConflict("lost process baseline")
        self.session.execute(sa.text("INSERT INTO effects VALUES ('process-settle')"))

    def record_process_url_failure(self, operation, failure):
        del operation, failure
        with Session(self.engine) as independent:
            independent.execute(
                sa.text("INSERT INTO effects VALUES ('process-failure')")
            )
            independent.commit()

    def record_deferred_fetch_failure(self, operation):
        del operation
        self.deferred_fetch_failure_calls += 1

    def load_render(self, operation):
        del operation
        return RenderBinding(self.package_id, 3, "example.com")

    def settle_activation_prepare(self, operation):
        del operation
        self.session.execute(
            sa.text("INSERT INTO effects VALUES ('activation-settle')")
        )

    def load_periodic(self, operation):
        if self.periodic_stale:
            return None
        return PeriodicBinding(
            package_id=operation.selection.site_ai_package_id,
            apex_domain_id=operation.selection.apex_domain_id,
            apex_hostname=(
                None if operation.selection.apex_domain_id is None else "example.com"
            ),
        )

    def settle_periodic(self, operation):
        del operation
        self.session.execute(sa.text("INSERT INTO effects VALUES ('periodic-settle')"))

    def record_periodic_failure(self, operation, failure):
        del operation, failure
        with Session(self.engine) as independent:
            independent.execute(
                sa.text("INSERT INTO effects VALUES ('periodic-failure')")
            )
            independent.commit()


def _write_package(root: Path) -> None:
    root.mkdir()
    (root / "site.py").write_text(
        "from site_package_sdk import ProcessUrlResult, RenderResult\n"
        "class Handler:\n"
        "    def can_admit_url(self, url): return True\n"
        "    def process_url(self, ctx, request):\n"
        "        ctx.db.execute(\"INSERT INTO effects VALUES ('process')\")\n"
        "        if request.url.endswith('/defer'):\n"
        "            return ProcessUrlResult.deferred('later', retry_after_seconds=10)\n"
        "        if request.url.endswith('/resource-fail'):\n"
        "            (ctx.resources / 'rollback-boundary').write_text('survives', encoding='utf-8')\n"
        "            raise RuntimeError('resource process failed')\n"
        "        if request.url.endswith('/fail'):\n"
        "            raise RuntimeError('process failed')\n"
        "        return ProcessUrlResult.completed()\n"
        "    def render(self, ctx, url, capture):\n"
        "        ctx.db.execute(\"INSERT INTO effects VALUES ('render')\")\n"
        "        return RenderResult(b'rendered', 'text/plain')\n"
        "HANDLER = Handler()\n",
        encoding="utf-8",
    )
    (root / "router.py").write_text(
        "from .site import HANDLER\n" "def route(ctx, url): return HANDLER\n",
        encoding="utf-8",
    )
    (root / "lifecycle.py").write_text(
        "def prepare(ctx):\n"
        "    ctx.db.execute(\"INSERT INTO effects VALUES ('prepare')\")\n"
        "def trial(ctx):\n"
        "    ctx.db.execute(\"INSERT INTO effects VALUES ('trial')\")\n",
        encoding="utf-8",
    )
    (root / "periodic.py").write_text(
        "def refresh(ctx):\n"
        "    ctx.db.execute(\"INSERT INTO effects VALUES ('periodic')\")\n"
        "def fail(ctx):\n"
        "    ctx.db.execute(\"INSERT INTO effects VALUES ('periodic')\")\n"
        "    raise RuntimeError('periodic failed')\n"
        "TASKS = {'refresh': refresh, 'fail': fail}\n",
        encoding="utf-8",
    )
    (root / "frontend.py").write_text(
        "from collections import UserDict\n"
        "from site_package_sdk import FrontendActionResult\n"
        "def handle(ctx, request):\n"
        "    ctx.db.execute(\"INSERT INTO effects VALUES ('frontend')\")\n"
        "    payload = UserDict({'ok': True}) if request.action == 'bad-json' else {'ok': True}\n"
        "    return FrontendActionResult(payload, 201)\n",
        encoding="utf-8",
    )


def _service_bundle(
    tmp_path: Path,
    engine: Engine,
    *,
    session_type=Session,
):
    package_root = tmp_path / "package"
    _write_package(package_root)
    digest = hashlib.sha256(str(package_root).encode()).hexdigest()
    package_id = 29
    commit = hashlib.sha256(str(package_root).encode()).hexdigest()[:40]
    live = PackageSnapshot(
        package_id=package_id,
        source=package_root,
        revision=digest,
    )
    candidate = PackageSnapshot(
        package_id=package_id,
        source=package_root,
        revision=digest,
        kind="candidate",
        candidate_id=-7,
    )
    activation = PackageSnapshot(
        package_id=package_id,
        source=package_root,
        kind="activation",
        revision=commit,
    )
    frontend = PackageSnapshot(
        package_id=package_id,
        source=package_root,
        kind="frontend_action",
        revision=commit,
    )
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE effects (kind TEXT NOT NULL)"))
    session = session_type(engine)
    settlement = _Settlement(session, engine, package_id)
    contexts = DirectContextFactory(
        DirectContextDependencies(
            session=session,
            http=_Unused(),
            browser=_Unused(),
            archive=_Unused(),
            learning=UNAVAILABLE_LEARNING,
            urls=_Unused(),
            periodic=_Unused(),
            url_blacklist=_Unused(),
            packages=_Unused(),
            store_artifact=lambda *args, **kwargs: None,
            scratch=tmp_path,
            resources_factory=lambda _package_id: tmp_path,
            apex_resolver=lambda apex_id: RouteIdentity(
                package_id=package_id,
                apex_domain_id=apex_id,
                apex_hostname="example.com",
            ),
        )
    )
    services = OperationServices(
        session=session,
        registry=PackageRegistry(lambda selected: live),
        contexts=contexts,
        settlements=settlement,
        snapshots=_Snapshots(
            candidate=candidate,
            activation=activation,
            frontend=frontend,
        ),
    )
    return engine, session, services, settlement, digest, commit, package_id


def _effects(engine) -> list[str]:
    with engine.connect() as connection:
        return list(
            connection.scalars(sa.text("SELECT kind FROM effects ORDER BY ctid"))
        )


def _process_operation() -> ProcessUrlOperation:
    return ProcessUrlOperation(FrontierSelection(7, 100, None, None))


def _periodic_operation(package_id: int, task_name: str) -> PeriodicOperation:
    return PeriodicOperation(
        PeriodicSelection(
            plan_id=11,
            schedule_version=0,
            enabled=True,
            next_run_at=10,
            site_ai_package_id=package_id,
            task_name=task_name,
            interval_seconds=60,
            apex_domain_id=None,
            last_settlement_token=None,
            consecutive_failures=0,
            settlement_token=UUID("12345678-1234-5678-9234-567812345678"),
        )
    )


def test_process_url_commits_completed_and_rolls_back_deferred(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, settlement, *_ = _service_bundle(
        tmp_path, postgres_engine
    )
    try:
        result = dispatch_operation(OperationEnvelope(_process_operation()), services)
        assert result["payload"] == {
            "outcome": "completed",
            "page_reward": None,
        }
        assert _effects(engine) == ["process", "process-settle"]

        with engine.begin() as connection:
            connection.execute(sa.text("DELETE FROM effects"))
        settlement.process_path = "defer"
        result = dispatch_operation(OperationEnvelope(_process_operation()), services)
        assert result["payload"]["outcome"] == "deferred"
        assert settlement.deferred_fetch_failure_calls == 1
        assert _effects(engine) == []
    finally:
        session.close()
        engine.dispose()


def test_live_package_state_race_is_not_recorded_as_package_failure(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, _, _, _, package_id = _service_bundle(
        tmp_path, postgres_engine
    )

    def unavailable(_package_id: int):
        raise LivePackageUnavailable("package entered updating")

    services.registry = PackageRegistry(unavailable)
    try:
        with pytest.raises(OperationSelectionConflict, match="stopped admitting"):
            dispatch_operation(OperationEnvelope(_process_operation()), services)
        assert _effects(engine) == []

        periodic = dispatch_operation(
            OperationEnvelope(_periodic_operation(package_id, "refresh")),
            services,
        )
        assert periodic["payload"] == {"outcome": "stale"}
        assert _effects(engine) == []
    finally:
        session.close()
        engine.dispose()


def test_wire_dispatch_uses_one_operation_local_services_factory(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, _, *_ = _service_bundle(tmp_path, postgres_engine)
    closed: list[bool] = []
    services.close_resources = lambda: closed.append(True)
    envelope = OperationEnvelope(_process_operation(), trace_id="trace-7")
    seen: list[OperationEnvelope] = []

    def factory(decoded: OperationEnvelope) -> OperationServices:
        seen.append(decoded)
        return services

    try:
        result = dispatch_envelope(
            encode_operation_envelope(envelope),
            services_factory=factory,
        )
        assert result["payload"] == {
            "outcome": "completed",
            "page_reward": None,
        }
        assert seen == [envelope]
        assert closed == [True]
        assert _effects(engine) == ["process", "process-settle"]
    finally:
        session.close()
        engine.dispose()


def test_process_failure_rolls_back_then_uses_independent_failure_transaction(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, settlement, *_ = _service_bundle(
        tmp_path, postgres_engine
    )
    settlement.process_path = "fail"
    try:
        with pytest.raises(RuntimeError, match="process failed"):
            dispatch_operation(OperationEnvelope(_process_operation()), services)
        assert _effects(engine) == ["process-failure"]
    finally:
        session.close()
        engine.dispose()


def test_process_rollback_does_not_rollback_package_resource_files(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, settlement, *_ = _service_bundle(
        tmp_path, postgres_engine
    )
    settlement.process_path = "resource-fail"
    try:
        with pytest.raises(RuntimeError, match="resource process failed"):
            dispatch_operation(OperationEnvelope(_process_operation()), services)
        assert _effects(engine) == ["process-failure"]
        assert (tmp_path / "rollback-boundary").read_text(encoding="utf-8") == (
            "survives"
        )
    finally:
        session.close()
        engine.dispose()


def test_process_settlement_conflict_rolls_back_package_effects(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, settlement, *_ = _service_bundle(
        tmp_path, postgres_engine
    )
    settlement.process_conflict = True
    try:
        with pytest.raises(OperationSelectionConflict):
            dispatch_operation(OperationEnvelope(_process_operation()), services)
        assert _effects(engine) == []
    finally:
        session.close()
        engine.dispose()


def test_validation_allows_lifecycle_sql_in_one_rollback_only_pass(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, _, digest, *_ = _service_bundle(
        tmp_path, postgres_engine
    )
    lifecycle_sql: list[str] = []

    def capture_lifecycle_sql(
        connection,
        cursor,
        statement,
        parameters,
        context,
        executemany,
    ) -> None:
        del connection, cursor, parameters, context, executemany
        if "VALUES ('prepare')" in statement:
            lifecycle_sql.append("prepare")
        elif "VALUES ('trial')" in statement:
            lifecycle_sql.append("trial")

    sa.event.listen(engine, "before_cursor_execute", capture_lifecycle_sql)
    try:
        rendered = dispatch_operation(
            OperationEnvelope(
                RenderOperation(
                    "https://example.com/page",
                    CaptureRef("get", 1),
                )
            ),
            services,
        )
        assert rendered["payload"]["body_base64"] == "cmVuZGVyZWQ="
        assert _effects(engine) == []

        validated = dispatch_operation(
            OperationEnvelope(ValidationOperation("job", -7, digest)),
            services,
        )
        assert validated["payload"] == {"outcome": "rolled_back"}
        # Validation intentionally executes lifecycle writes once and rolls them
        # back. It has no replay or whole-package zero-write acceptance pass.
        assert lifecycle_sql == ["prepare", "trial"]
        assert _effects(engine) == []
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture_lifecycle_sql)
        session.close()
        engine.dispose()


def test_validation_checks_candidate_frontend_between_prepare_and_trial(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, _, digest, *_ = _service_bundle(
        tmp_path, postgres_engine
    )
    inserted: list[str] = []
    observed_at_validation: list[list[str]] = []

    def capture_effect(
        connection,
        cursor,
        statement,
        parameters,
        context,
        executemany,
    ) -> None:
        del connection, cursor, parameters, context, executemany
        for effect in ("prepare", "trial"):
            if f"VALUES ('{effect}')" in statement:
                inserted.append(effect)

    snapshots = services.snapshots
    snapshots.candidate_frontend_validator = lambda snapshot: (  # type: ignore[attr-defined]
        observed_at_validation.append(
            list(session.scalars(sa.text("SELECT kind FROM effects ORDER BY ctid")))
        )
    )
    sa.event.listen(engine, "before_cursor_execute", capture_effect)
    try:
        result = dispatch_operation(
            OperationEnvelope(ValidationOperation("job", -7, digest)),
            services,
        )
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture_effect)
        session.close()
        engine.dispose()

    assert result["payload"] == {"outcome": "rolled_back"}
    assert observed_at_validation == [["prepare"]]
    assert inserted == ["prepare", "trial"]


def test_candidate_frontend_failure_prevents_trial(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, _, digest, *_ = _service_bundle(
        tmp_path, postgres_engine
    )
    inserted: list[str] = []

    def capture_effect(
        connection,
        cursor,
        statement,
        parameters,
        context,
        executemany,
    ) -> None:
        del connection, cursor, parameters, context, executemany
        for effect in ("prepare", "trial"):
            if f"VALUES ('{effect}')" in statement:
                inserted.append(effect)

    def reject_frontend(snapshot) -> None:
        del snapshot
        raise ValueError("bad candidate frontend")

    services.snapshots.candidate_frontend_validator = reject_frontend  # type: ignore[attr-defined]
    sa.event.listen(engine, "before_cursor_execute", capture_effect)
    try:
        with pytest.raises(ValueError, match="bad candidate frontend"):
            dispatch_operation(
                OperationEnvelope(ValidationOperation("job", -7, digest)),
                services,
            )
        assert inserted == ["prepare"]
        assert _effects(engine) == []
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture_effect)
        session.close()
        engine.dispose()


def test_activation_and_periodic_commit_with_their_terminal_cas(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, _, digest, commit, package_id = _service_bundle(
        tmp_path, postgres_engine
    )
    try:
        activated = dispatch_operation(
            OperationEnvelope(
                ActivationPrepareOperation(
                    job_id="job",
                    package_id=package_id,
                    expected_claim_owner="worker-1",
                    expected_claim_epoch=3,
                    expected_current_package_id=0,
                    candidate_commit_oid=commit,
                    expected_current_commit_oid="b" * 40,
                    frontend_registered_name=None,
                    frontend_static_root=None,
                )
            ),
            services,
        )
        assert activated["payload"] == {"outcome": "committed"}
        assert _effects(engine) == ["prepare", "activation-settle"]

        with engine.begin() as connection:
            connection.execute(sa.text("DELETE FROM effects"))
        periodic = dispatch_operation(
            OperationEnvelope(_periodic_operation(package_id, "refresh")),
            services,
        )
        assert periodic["payload"] == {"outcome": "committed"}
        assert _effects(engine) == ["periodic", "periodic-settle"]
    finally:
        session.close()
        engine.dispose()


def test_periodic_failure_discards_task_effects_and_settles_failure(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, _, _, _, package_id = _service_bundle(
        tmp_path, postgres_engine
    )
    try:
        with pytest.raises(RuntimeError, match="periodic failed"):
            dispatch_operation(
                OperationEnvelope(_periodic_operation(package_id, "fail")),
                services,
            )
        assert _effects(engine) == ["periodic-failure"]
    finally:
        session.close()
        engine.dispose()


def _frontend_operation(
    *,
    source_revision: str,
    package_id: int,
    action: str,
) -> FrontendActionOperation:
    return FrontendActionOperation(
        package_id=package_id,
        package_revision="c" * 43,
        source_revision=source_revision,
        registered_name="console",
        static_root="frontend",
        request=FrontendActionRequest(action, {}),
    )


def test_frontend_action_validates_final_json_before_commit(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, _, _digest, commit, package_id = _service_bundle(
        tmp_path, postgres_engine
    )
    try:
        result = dispatch_operation(
            OperationEnvelope(
                _frontend_operation(
                    source_revision=commit,
                    package_id=package_id,
                    action="run",
                )
            ),
            services,
        )
        assert result["payload"] == {"payload": {"ok": True}, "status_code": 201}
        assert _effects(engine) == ["frontend"]

        with engine.begin() as connection:
            connection.execute(sa.text("DELETE FROM effects"))
        with pytest.raises(PackageReturnContractError, match="strict JSON"):
            dispatch_operation(
                OperationEnvelope(
                    _frontend_operation(
                        source_revision=commit,
                        package_id=package_id,
                        action="bad-json",
                    )
                ),
                services,
            )
        assert _effects(engine) == []
    finally:
        session.close()
        engine.dispose()


class _CommitThenDisconnectSession(Session):
    def commit(self) -> None:
        super().commit()
        raise OSError("commit acknowledgement lost")


class _RejectedCommitSession(Session):
    def commit(self) -> None:
        raise sa.exc.IntegrityError(
            "COMMIT",
            {},
            RuntimeError("deferred constraint rejected COMMIT"),
            connection_invalidated=False,
        )


def test_frontend_commit_ack_loss_is_indeterminate_and_not_retried(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, _, _digest, commit, package_id = _service_bundle(
        tmp_path,
        postgres_engine,
        session_type=_CommitThenDisconnectSession,
    )
    try:
        with pytest.raises(FrontendActionOutcomeIndeterminate):
            dispatch_operation(
                OperationEnvelope(
                    _frontend_operation(
                        source_revision=commit,
                        package_id=package_id,
                        action="run",
                    )
                ),
                services,
            )
        assert _effects(engine) == ["frontend"]
    finally:
        session.close()
        engine.dispose()


def test_process_commit_ack_loss_returns_no_provisional_result(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, *_ = _service_bundle(
        tmp_path,
        postgres_engine,
        session_type=_CommitThenDisconnectSession,
    )
    try:
        with pytest.raises(ProcessUrlCommitOutcomeUnknown):
            dispatch_operation(OperationEnvelope(_process_operation()), services)
        assert _effects(engine) == ["process", "process-settle"]
    finally:
        session.close()
        engine.dispose()


def test_rejected_process_commit_rolls_back_and_records_failure(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, *_ = _service_bundle(
        tmp_path,
        postgres_engine,
        session_type=_RejectedCommitSession,
    )
    try:
        with pytest.raises(sa.exc.IntegrityError):
            dispatch_operation(OperationEnvelope(_process_operation()), services)
        assert _effects(engine) == ["process-failure"]
    finally:
        session.close()
        engine.dispose()


def test_rejected_periodic_commit_rolls_back_and_records_failure(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, _, _, _, package_id = _service_bundle(
        tmp_path,
        postgres_engine,
        session_type=_RejectedCommitSession,
    )
    try:
        with pytest.raises(sa.exc.IntegrityError):
            dispatch_operation(
                OperationEnvelope(_periodic_operation(package_id, "refresh")),
                services,
            )
        assert _effects(engine) == ["periodic-failure"]
    finally:
        session.close()
        engine.dispose()


def test_rejected_frontend_commit_is_not_indeterminate(
    tmp_path: Path,
    postgres_engine: Engine,
) -> None:
    engine, session, services, _, _digest, commit, package_id = _service_bundle(
        tmp_path,
        postgres_engine,
        session_type=_RejectedCommitSession,
    )
    try:
        with pytest.raises(sa.exc.IntegrityError):
            dispatch_operation(
                OperationEnvelope(
                    _frontend_operation(
                        source_revision=commit,
                        package_id=package_id,
                        action="run",
                    )
                ),
                services,
            )
        assert _effects(engine) == []
    finally:
        session.close()
        engine.dispose()
