"""Process-isolated execution for active crawl plans.

``PlanRunner`` deliberately keeps a plan slice in one database transaction,
but a Python thread cannot be reclaimed when user code gets stuck in a
non-cooperative library.  This module is the process boundary used by the
long-running scheduler and the CLI.  The child opens its own SQLAlchemy
session; the parent only observes progress and settles an external failure
when it had to terminate the child.

The progress callback is intentionally small and dependency-free. Gateway
transports, successful runtime table/artifact writes, and the public
``plan_progress`` API call :func:`report_plan_progress` when a plan makes
observable progress. A process that is merely alive does not refresh the
no-progress timer.
"""

from __future__ import annotations

import contextlib
import json
import multiprocessing
import os
import signal
import stat
import tempfile
import threading
import time
import traceback
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping

from sqlalchemy import event, update
from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlPlan
from webarchiver.paths import site_package_dir_in
from webarchiver.script_runtime.plan_progress import bind_plan_progress, report_plan_progress


PACKAGE_EXECUTION_POLL_SECONDS = 0.1
DEFAULT_PACKAGE_PUBLICATION_WAIT_SECONDS = 10.0
_FALLBACK_PUBLICATION_LOCK = threading.RLock()
_SESSION_PUBLICATION_OWNERS_KEY = "webarchiver_package_publication_owners"


@dataclass(frozen=True, slots=True)
class PackagePublicationState:
    """Shared-filesystem gate for one mutable package script id."""

    token: str | None
    publishing: bool


class PackagePublicationTimeout(RuntimeError):
    """A new package-code selection waited too long for publication to finish."""


def _package_runtime_root(package_dir: Path) -> Path:
    package = Path(os.path.abspath(os.fspath(Path(package_dir).expanduser())))
    return package.parent / ".runtime" / "plan-execution"


def _publication_path(package_dir: Path, route_script_id: int) -> Path:
    return _package_runtime_root(package_dir) / "barriers" / f"{int(route_script_id)}.json"


def _publication_lock_path(package_dir: Path, route_script_id: int) -> Path:
    return _package_runtime_root(package_dir) / "locks" / f"{int(route_script_id)}.lock"


def _write_json_atomic(path: Path, payload: Mapping[str, object]) -> None:
    from webarchiver.site_ai.package_durability import sync_directory_durably

    _mkdir_directory_chain_durably(path.parent)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(dict(payload), handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        sync_directory_durably(path.parent)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def _mkdir_directory_chain_durably(directory: Path) -> None:
    """Create and persist the fixed package-runtime directory chain."""

    from webarchiver.site_ai.package_durability import sync_directory_durably

    missing: list[Path] = []
    cursor = Path(directory)
    for _ in range(8):
        try:
            metadata = cursor.lstat()
        except FileNotFoundError:
            metadata = None
        if metadata is not None:
            if not stat.S_ISDIR(metadata.st_mode):
                raise RuntimeError(
                    f"package publication path is not a plain directory: {cursor}"
                )
            break
        missing.append(cursor)
        parent = cursor.parent
        if parent == cursor:
            raise RuntimeError("package publication directory has no durable parent")
        cursor = parent
    else:
        raise RuntimeError("package publication directory chain is unexpectedly deep")
    if not missing:
        return
    directory.mkdir(parents=True, exist_ok=True)
    for created in missing:
        if not stat.S_ISDIR(created.lstat().st_mode):
            raise RuntimeError(
                f"package publication path is not a plain directory: {created}"
            )
        sync_directory_durably(created)
    sync_directory_durably(cursor)


@contextlib.contextmanager
def _package_publication_lock(
    package_dir: Path,
    route_script_id: int,
    *,
    shared: bool = False,
):
    """Serialize package publication state and code-selection readers.

    Production is POSIX.  The process-local fallback keeps unit-test and
    non-POSIX imports functional, but it is not a distributed lock.
    """

    lock_path = _publication_lock_path(package_dir, route_script_id)
    _mkdir_directory_chain_durably(lock_path.parent)
    with lock_path.open("a+b") as handle:
        try:
            import fcntl
        except ImportError:  # pragma: no cover - production is POSIX
            with _FALLBACK_PUBLICATION_LOCK:
                yield
            return
        operation = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(handle.fileno(), operation)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def package_publication_state(
    package_dir: Path,
    route_script_id: int,
) -> PackagePublicationState:
    path = _publication_path(package_dir, route_script_id)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return PackagePublicationState(token=None, publishing=False)
    except (OSError, UnicodeError, json.JSONDecodeError):
        # Atomic writes make this exceptional.  Fail closed instead of
        # starting code while the publication state is unknowable.
        return PackagePublicationState(token=f"invalid:{path}", publishing=True)
    if not isinstance(payload, Mapping) or not isinstance(payload.get("token"), str):
        return PackagePublicationState(token=f"invalid:{path}", publishing=True)
    return PackagePublicationState(
        token=str(payload["token"]),
        publishing=bool(payload.get("publishing", False)),
    )


def register_package_publication_owner(
    db: object,
    route_script_id: int,
    token: str,
) -> None:
    """Allow only the publishing Session to read its uncommitted package."""

    info = getattr(db, "info", None)
    if not isinstance(info, dict):
        return
    owners = info.setdefault(_SESSION_PUBLICATION_OWNERS_KEY, {})
    if isinstance(owners, dict):
        owners[int(route_script_id)] = str(token)


def clear_package_publication_owner(db: object, route_script_id: int, token: str) -> None:
    info = getattr(db, "info", None)
    if not isinstance(info, dict):
        return
    owners = info.get(_SESSION_PUBLICATION_OWNERS_KEY)
    if not isinstance(owners, dict) or owners.get(int(route_script_id)) != str(token):
        return
    owners.pop(int(route_script_id), None)
    if not owners:
        info.pop(_SESSION_PUBLICATION_OWNERS_KEY, None)


def _session_publication_token(db: object | None, route_script_id: int) -> str | None:
    info = getattr(db, "info", None)
    if not isinstance(info, dict):
        return None
    owners = info.get(_SESSION_PUBLICATION_OWNERS_KEY)
    if not isinstance(owners, dict):
        return None
    token = owners.get(int(route_script_id))
    return str(token) if isinstance(token, str) else None


@contextlib.contextmanager
def package_route_read_guard(
    package_dir: Path,
    route_script_id: int,
    *,
    db: object | None = None,
    timeout_seconds: float = DEFAULT_PACKAGE_PUBLICATION_WAIT_SECONDS,
):
    """Linearize a new routing decision against package publication.

    Readers share the file lock with each other. A publisher takes the
    exclusive lock to close the gate, after which new readers wait until the
    root publication transaction has committed or rolled back. The guard ends
    after router/manifest/module selection; an already selected old frame may
    continue naturally.
    """

    timeout = float(timeout_seconds)
    if timeout <= 0:
        raise ValueError("timeout_seconds must be positive")
    deadline = time.monotonic() + timeout
    while True:
        with _package_publication_lock(package_dir, route_script_id, shared=True):
            state = package_publication_state(package_dir, route_script_id)
            owner_token = _session_publication_token(db, route_script_id)
            if not state.publishing or (
                owner_token is not None and owner_token == state.token
            ):
                yield state
                return
        if time.monotonic() >= deadline:
            raise PackagePublicationTimeout(
                f"timed out waiting for package publication for route script {int(route_script_id)}"
            )
        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))


def _package_allows_plan_start(package_dir: Path, route_script_id: int) -> bool:
    """Return whether a new plan supervisor may start selecting package code."""

    with _package_publication_lock(package_dir, route_script_id, shared=True):
        return not package_publication_state(package_dir, route_script_id).publishing


def session_owns_package_publication(db: object, route_script_id: int, token: str | None) -> bool:
    """Return whether ``db`` owns the currently open publication token."""

    return token is not None and _session_publication_token(db, route_script_id) == str(token)


def finish_package_publication(
    package_dir: Path,
    route_script_id: int,
    token: str,
) -> bool:
    """Open the start gate only when ``token`` still owns this publication."""

    with _package_publication_lock(package_dir, route_script_id):
        state = package_publication_state(package_dir, route_script_id)
        if state.token != token:
            return False
        _write_json_atomic(
            _publication_path(package_dir, route_script_id),
            {
                "profile": "package-plan-publication-barrier-v1",
                "route_script_id": int(route_script_id),
                "token": token,
                "publishing": False,
                "finished_at": datetime.now(UTC).isoformat(),
            },
        )
        return True


def begin_package_publication(
    package_dir: Path,
    route_script_id: int,
) -> str:
    """Close the package selection gate for one root publication transaction.

    Already selected Python frames keep their module references and may finish
    naturally. New router/manifest/entrypoint selections wait, while a plan
    supervisor that has not started yet may decline the dispatch and retry
    later. Concurrent publishers fail fast instead of replacing each other's
    ownership token.
    """

    token = uuid.uuid4().hex
    with _package_publication_lock(package_dir, route_script_id):
        state = package_publication_state(package_dir, route_script_id)
        if state.publishing:
            raise RuntimeError(
                f"package publication already in progress for route script {int(route_script_id)}"
            )
        _write_json_atomic(
            _publication_path(package_dir, route_script_id),
            {
                "profile": "package-plan-publication-barrier-v1",
                "route_script_id": int(route_script_id),
                "token": token,
                "publishing": True,
                "owner_pid": os.getpid(),
                "started_at": datetime.now(UTC).isoformat(),
            },
        )
    return token


def release_package_publication_after_transaction(
    db: object,
    package_dir: Path,
    route_script_id: int,
    token: str,
) -> None:
    """Keep the gate closed through the surrounding root commit/rollback."""

    if not isinstance(db, Session) or not db.in_transaction():
        finish_package_publication(package_dir, route_script_id, token)
        clear_package_publication_owner(db, route_script_id, token)
        return
    released = False

    def after_transaction_end(_session, transaction) -> None:
        nonlocal released
        if released or getattr(transaction, "parent", None) is not None:
            return
        released = True
        try:
            finish_package_publication(package_dir, route_script_id, token)
        finally:
            clear_package_publication_owner(db, route_script_id, token)

    event.listen(db, "after_transaction_end", after_transaction_end)


@dataclass(frozen=True, slots=True)
class PlanProcessLimits:
    """Wall-clock and cooperative-progress limits for one plan slice."""

    timeout_seconds: float
    no_progress_timeout_seconds: float | None
    terminate_grace_seconds: float
    startup_timeout_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.no_progress_timeout_seconds is not None and self.no_progress_timeout_seconds <= 0:
            raise ValueError("no_progress_timeout_seconds must be positive or None")
        if self.terminate_grace_seconds < 0:
            raise ValueError("terminate_grace_seconds must be non-negative")
        if self.startup_timeout_seconds <= 0:
            raise ValueError("startup_timeout_seconds must be positive")


@dataclass(frozen=True, slots=True)
class PlanProcessSnapshot:
    plan_id: int
    route_script_id: int
    entrypoint: str
    status: str
    next_run_at: datetime
    consecutive_failures: int


@dataclass(slots=True)
class PlanProcessReport:
    """Serializable evidence returned by :class:`PlanProcessExecutor`."""

    outcome: Any
    timed_out: bool = False
    timeout_kind: str | None = None
    cancelled: bool = False
    cancel_kind: str | None = None
    progress_events: int = 0
    child_pid: int | None = None

    @property
    def status(self) -> str:
        return str(getattr(self.outcome, "status", "failed"))


def _setting(settings: object, name: str, default: Any) -> Any:
    return getattr(settings, name, default)


def _bounded(value: float, *, minimum: float, maximum: float, name: str) -> float:
    value = float(value)
    if value < minimum or value > maximum:
        raise ValueError(f"{name} must be between {minimum:g} and {maximum:g} seconds")
    return value


def limits_from_settings(
    settings: object,
    *,
    timeout_seconds: float | None = None,
    no_progress_timeout_seconds: float | None = None,
) -> PlanProcessLimits:
    """Resolve operator/manifest overrides under platform bounds.

    The values are rejected, rather than silently expanded, when outside the
    platform range.  This makes an LLM-authored timeout auditable and avoids a
    typo accidentally disabling the watchdog.
    """

    minimum = float(_setting(settings, "plan_process_timeout_min_seconds", 1.0))
    maximum = float(_setting(settings, "plan_process_timeout_max_seconds", 86400.0))
    if minimum <= 0 or maximum < minimum:
        raise ValueError("invalid plan process timeout bounds")
    timeout = (
        float(_setting(settings, "plan_process_timeout_seconds", 900.0))
        if timeout_seconds is None
        else float(timeout_seconds)
    )
    timeout = _bounded(timeout, minimum=minimum, maximum=maximum, name="timeout_seconds")

    no_progress = (
        _setting(settings, "plan_process_no_progress_timeout_seconds", 120.0)
        if no_progress_timeout_seconds is None
        else no_progress_timeout_seconds
    )
    if no_progress is not None:
        no_progress_min = float(_setting(settings, "plan_process_no_progress_min_seconds", 1.0))
        no_progress_max = float(
            _setting(settings, "plan_process_no_progress_max_seconds", maximum)
        )
        no_progress = _bounded(
            float(no_progress),
            minimum=no_progress_min,
            maximum=no_progress_max,
            name="no_progress_timeout_seconds",
        )
    grace = float(_setting(settings, "plan_process_terminate_grace_seconds", 2.0))
    if grace < 0:
        raise ValueError("plan_process_terminate_grace_seconds must be non-negative")
    startup = float(
        _setting(settings, "plan_process_startup_timeout_seconds", 30.0)
    )
    startup = _bounded(
        startup,
        minimum=0.01,
        maximum=300.0,
        name="plan_process_startup_timeout_seconds",
    )
    return PlanProcessLimits(
        timeout_seconds=timeout,
        no_progress_timeout_seconds=no_progress,
        terminate_grace_seconds=grace,
        startup_timeout_seconds=startup,
    )


def _manifest_limit_overrides(
    settings: object,
    snapshot: PlanProcessSnapshot,
) -> tuple[float | None, float | None]:
    """Read optional watchdog values from the approved package manifest."""

    scripts_root = _setting(settings, "scripts_root", None)
    if not scripts_root:
        return None, None
    manifest_path = site_package_dir_in(Path(str(scripts_root)), snapshot.route_script_id) / "manifest.json"
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None, None
    declarations = payload.get("plans") if isinstance(payload, Mapping) else None
    if not isinstance(declarations, list):
        return None, None
    for declaration in declarations:
        if not isinstance(declaration, Mapping) or declaration.get("entry") != snapshot.entrypoint:
            continue
        max_run = declaration.get("max_run_seconds")
        no_progress = declaration.get("no_progress_seconds")
        return (
            None if max_run is None else float(max_run),
            None if no_progress is None else float(no_progress),
        )
    return None, None


def _snapshot_plan(session_factory, plan_id: int) -> PlanProcessSnapshot | None:
    db = session_factory()
    try:
        row = db.query(CrawlPlan).populate_existing().filter(CrawlPlan.id == int(plan_id)).one_or_none()
        if row is None:
            return None
        return PlanProcessSnapshot(
            plan_id=int(row.id),
            route_script_id=int(row.route_script_id),
            entrypoint=str(row.entrypoint),
            status=str(row.status),
            next_run_at=row.next_run_at,
            consecutive_failures=int(row.consecutive_failures or 0),
        )
    finally:
        db.close()


def _snapshot_is_due(snapshot: PlanProcessSnapshot, *, now: datetime | None = None) -> bool:
    current = now or datetime.now(UTC)
    current = current.replace(tzinfo=UTC) if current.tzinfo is None else current.astimezone(UTC)
    next_run_at = snapshot.next_run_at
    if next_run_at.tzinfo is None:
        next_run_at = next_run_at.replace(tzinfo=UTC)
    else:
        next_run_at = next_run_at.astimezone(UTC)
    return snapshot.status == "active" and next_run_at <= current


def _outcome_from_snapshot(snapshot: PlanProcessSnapshot, *, status: str, error: str | None = None):
    from webarchiver.application.crawl_plans import PlanOutcome

    return PlanOutcome(
        plan_id=snapshot.plan_id,
        route_script_id=snapshot.route_script_id,
        entrypoint=snapshot.entrypoint,
        status=status,
        error=error,
    )


def _mark_external_failure(
    session_factory,
    snapshot: PlanProcessSnapshot,
    *,
    reason: str,
    settings: object,
    settle: bool = True,
):
    """CAS-settle a child timeout/crash as a normal plan failure.

    A successful child settlement changes ``next_run_at`` (and normally
    ``status``), so this update affects zero rows in the race and leaves the
    newer result intact.
    """

    db = session_factory()
    try:
        row = db.query(CrawlPlan).populate_existing().filter(CrawlPlan.id == snapshot.plan_id).one_or_none()
        if row is None:
            return _outcome_from_snapshot(snapshot, status="cancelled", error="crawl plan was deleted")
        if not settle:
            # A forced diagnostic run of a paused/degraded/done plan must not
            # mutate its operator-controlled lifecycle state when the child is
            # killed.  Return evidence to the caller only.
            return _outcome_from_snapshot(
                snapshot,
                status="diagnostic_failed",
                error=str(reason)[:500],
            )
        next_failures = int(row.consecutive_failures or 0) + 1
        retry_seconds = row.interval_seconds or _setting(settings, "plan_failure_retry_seconds", 3600.0)
        degraded_after = int(_setting(settings, "plan_degraded_after", 5))
        error = str(reason)[:500]
        values: dict[str, object] = {
            "last_run_at": datetime.now(UTC),
            "consecutive_failures": next_failures,
            "last_error": error,
            "next_run_at": datetime.now(UTC) + timedelta(seconds=float(retry_seconds)),
        }
        status = "failed"
        if next_failures >= degraded_after:
            values["status"] = "degraded"
            status = "degraded"
        result = db.execute(
            update(CrawlPlan)
            .where(
                CrawlPlan.id == snapshot.plan_id,
                CrawlPlan.route_script_id == snapshot.route_script_id,
                CrawlPlan.entrypoint == snapshot.entrypoint,
                CrawlPlan.status == snapshot.status,
                CrawlPlan.next_run_at == snapshot.next_run_at,
            )
            .values(**values)
        )
        if result.rowcount != 1:
            db.rollback()
            return _outcome_from_snapshot(
                snapshot,
                status="cancelled",
                error="crawl plan changed while its process was running",
            )
        db.commit()
        refreshed = db.query(CrawlPlan).populate_existing().filter(CrawlPlan.id == snapshot.plan_id).one()
        return _outcome_from_snapshot(refreshed_snapshot(refreshed), status=status, error=error)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _settle_external_failure(
    session_factory,
    snapshot: PlanProcessSnapshot,
    *,
    reason: str,
    settings: object,
    settle: bool,
):
    """Settle a parent-observed child failure using the plan-row CAS."""

    return _mark_external_failure(
        session_factory,
        snapshot,
        reason=reason,
        settings=settings,
        settle=settle,
    )


def refreshed_snapshot(row: CrawlPlan) -> PlanProcessSnapshot:
    return PlanProcessSnapshot(
        plan_id=int(row.id),
        route_script_id=int(row.route_script_id),
        entrypoint=str(row.entrypoint),
        status=str(row.status),
        next_run_at=row.next_run_at,
        consecutive_failures=int(row.consecutive_failures or 0),
    )


def _send_event(connection, payload: Mapping[str, object]) -> None:
    try:
        connection.send(dict(payload))
    except (BrokenPipeError, EOFError, OSError):
        return


class _ChildProgress:
    def __init__(self, connection) -> None:
        self.connection = connection
        self.count = 0
        self._last_sent = 0.0

    def __call__(self, kind: str) -> None:
        # Avoid filling a pipe when a script loops over a very large result;
        # the parent only needs a recent, meaningful progress edge.
        now = time.monotonic()
        if now - self._last_sent < 0.05:
            return
        self._last_sent = now
        self.count += 1
        _send_event(self.connection, {"kind": "progress", "progress_kind": str(kind)[:120]})


def _plan_child_main(
    plan_id: int,
    *,
    database_url: str,
    scripts_root: str | None,
    force: bool,
    require_due: bool = False,
    connection,
) -> None:
    """Child entrypoint; imports DB/application state only after env setup."""

    if os.name == "posix":
        try:
            os.setsid()
        except OSError:
            # The parent checks the process group before using killpg and will
            # fall back to a direct signal when setsid is unavailable.
            pass
    os.environ["WEBARCHIVER_DATABASE_URL"] = str(database_url)
    if scripts_root:
        os.environ["WEBARCHIVER_SCRIPTS_ROOT"] = str(scripts_root)
    reporter = _ChildProgress(connection)
    try:
        from webarchiver.application.crawl_plans import PlanRunner
        from webarchiver.db.session import build_session_factory

        # Each plan child creates its own limiter client; counters remain in
        # PostgreSQL and are shared with every other platform process.
        engine, session_factory = build_session_factory(str(database_url))
        db = session_factory()
        try:
            from webarchiver.application.runtime_settings import apply_runtime_overrides

            apply_runtime_overrides(db, activate_restart_required=True)
            _send_event(connection, {"kind": "started", "pid": os.getpid()})
            with bind_plan_progress(reporter):
                runner_kwargs: dict[str, object] = {}
                if scripts_root:
                    root = Path(scripts_root).expanduser().resolve(strict=False)
                    runner_kwargs["package_dir_for"] = lambda script_id: site_package_dir_in(
                        root,
                        int(script_id),
                    )
                    runner_kwargs["script_root_provider"] = lambda: root
                outcome = PlanRunner(**runner_kwargs).run_plan_id(
                    db,
                    int(plan_id),
                    force=force,
                    require_due=require_due,
                )
        finally:
            db.close()
            engine.dispose()
        _send_event(connection, {"kind": "result", "outcome": asdict(outcome)})
    except BaseException as exc:
        _send_event(
            connection,
            {
                "kind": "error",
                "error_type": type(exc).__name__,
                "error": str(exc)[:500],
                "traceback": traceback.format_exc(limit=8)[-4000:],
            },
        )
        # Keep the exit status non-zero so the parent can distinguish an
        # interrupted/failed child even if the pipe event was truncated.
        raise
    finally:
        with contextlib.suppress(Exception):
            connection.close()


def _signal_process_group(process, sig: int, *, pgid: int | None = None) -> int | None:
    """Signal only a child-created session; never the scheduler's group.

    Return the independently owned process-group id when a group signal was
    used.  The caller keeps that id across the termination grace period because
    the group leader may exit before one of its descendants.
    """

    pid = int(process.pid or 0)
    if pid <= 0:
        return None
    if os.name != "posix":  # pragma: no cover - production is POSIX
        try:
            if sig == signal.SIGTERM:
                process.terminate()
            else:
                kill = getattr(process, "kill", None)
                (kill if callable(kill) else process.terminate)()
        except (OSError, ProcessLookupError):
            pass
        return None
    target_pgid = pgid
    try:
        if target_pgid is None:
            current_pgid = os.getpgid(pid)
            target_pgid = current_pgid if current_pgid == pid else None
    except (OSError, ProcessLookupError):
        target_pgid = None
    try:
        if target_pgid is not None:
            os.killpg(target_pgid, sig)
        else:
            os.kill(pid, sig)
    except (OSError, ProcessLookupError):
        return target_pgid
    return target_pgid


def _process_group_exists(pgid: int) -> bool:
    """Return whether a POSIX process group still has at least one member."""

    try:
        os.killpg(int(pgid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # The group exists even if a changed credential prevents signalling it.
        return True
    except OSError:
        # Fail closed: an unexpected probe error must not suppress SIGKILL.
        return True
    return True


def terminate_process_group(process, *, grace_seconds: float) -> bool:
    """SIGTERM, grace, SIGKILL, reap, and report confirmed termination."""

    if process.is_alive():
        pgid = _signal_process_group(process, signal.SIGTERM)
        deadline = time.monotonic() + max(0.0, float(grace_seconds))
        while time.monotonic() < deadline:
            wait_for = min(0.05, max(0.0, deadline - time.monotonic()))
            if process.is_alive():
                process.join(timeout=wait_for)
            else:
                # join() returns immediately after the leader is reaped, but a
                # TERM-ignoring descendant may still own the saved group.
                time.sleep(wait_for)
            if pgid is not None:
                if not _process_group_exists(pgid):
                    break
            elif not process.is_alive():
                break
        if pgid is not None:
            if _process_group_exists(pgid):
                # The leader may already have exited. Signal the saved group id
                # so a TERM-ignoring descendant cannot outlive the plan slice.
                _signal_process_group(process, signal.SIGKILL, pgid=pgid)
        elif process.is_alive():
            if os.name == "posix":
                _signal_process_group(process, signal.SIGKILL)
            else:  # pragma: no cover - production is POSIX
                with contextlib.suppress(Exception):
                    kill = getattr(process, "kill", None)
                    (kill if callable(kill) else process.terminate)()
    # join() is the waitpid/reap operation for multiprocessing.Process.
    process.join(timeout=max(1.0, float(grace_seconds) + 1.0))
    if process.is_alive():
        # A direct terminate is a final fallback for platforms where process
        # groups are unavailable.  It is followed by one last reap attempt.
        with contextlib.suppress(Exception):
            process.terminate()
        process.join(timeout=1.0)
    return not process.is_alive()


class _RunningPlanProcess:
    """Thread-safe watchdog handle for one local plan subprocess."""

    def __init__(self, *, process, grace_seconds: float) -> None:
        self.process = process
        self.grace_seconds = float(grace_seconds)
        self._lock = threading.RLock()

    def terminate(self) -> bool:
        with self._lock:
            if self.process.pid is not None:
                return terminate_process_group(self.process, grace_seconds=self.grace_seconds)
            return True


class PlanProcessExecutor:
    """Run one active plan in a killable subprocess.

    The object intentionally implements the small ``PlanRunner`` surface used
    by ``CrawlPool`` and the single-threaded CLI loop.  ``run_next_due``
    selects an id in the caller's session, releases its read transaction, and
    then delegates to :meth:`execute`.  Scheduler dispatches pass
    ``require_due=True``; explicit plan-id invocations leave it false so an
    operator can run a future plan immediately.
    """

    def __init__(
        self,
        *,
        session_factory=None,
        settings_provider: Callable[[], object] | None = None,
        context: str = "spawn",
        timeout_seconds: float | None = None,
        no_progress_timeout_seconds: float | None = None,
    ) -> None:
        if session_factory is None:
            from webarchiver.db.session import SessionLocal

            session_factory = SessionLocal
        if settings_provider is None:
            from webarchiver.settings import get_settings

            settings_provider = get_settings
        self._session_factory = session_factory
        self._settings_provider = settings_provider
        self._context_name = context
        self._default_timeout_seconds = timeout_seconds
        self._default_no_progress_timeout_seconds = no_progress_timeout_seconds

    def _limits(
        self,
        settings: object,
        snapshot: PlanProcessSnapshot,
        *,
        timeout_seconds=None,
        no_progress_timeout_seconds=None,
    ) -> PlanProcessLimits:
        manifest_timeout, manifest_no_progress = _manifest_limit_overrides(settings, snapshot)
        requested_timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else self._default_timeout_seconds
            if self._default_timeout_seconds is not None
            else manifest_timeout
        )
        requested_no_progress = (
            no_progress_timeout_seconds
            if no_progress_timeout_seconds is not None
            else self._default_no_progress_timeout_seconds
            if self._default_no_progress_timeout_seconds is not None
            else manifest_no_progress
        )
        return limits_from_settings(
            settings,
            timeout_seconds=requested_timeout,
            no_progress_timeout_seconds=requested_no_progress,
        )

    def execute(
        self,
        plan_id: int,
        *,
        force: bool = False,
        require_due: bool = False,
        timeout_seconds: float | None = None,
        no_progress_timeout_seconds: float | None = None,
    ) -> PlanProcessReport:
        settings = self._settings_provider()
        snapshot = _snapshot_plan(self._session_factory, int(plan_id))
        if snapshot is None:
            from webarchiver.application.crawl_plans import PlanOutcome

            return PlanProcessReport(PlanOutcome(int(plan_id), 0, "", "cancelled", "crawl plan not found"))
        if require_due and not _snapshot_is_due(snapshot):
            return PlanProcessReport(
                _outcome_from_snapshot(
                    snapshot,
                    status="cancelled",
                    error="crawl plan is no longer due",
                ),
                cancelled=True,
                cancel_kind="not_due",
            )
        if snapshot.status != "active" and not force:
            return PlanProcessReport(
                _outcome_from_snapshot(
                    snapshot,
                    status="cancelled",
                    error=f"crawl plan is {snapshot.status!r} before process start",
                )
            )
        limits = self._limits(
            settings,
            snapshot,
            timeout_seconds=timeout_seconds,
            no_progress_timeout_seconds=no_progress_timeout_seconds,
        )

        database_url = str(_setting(settings, "database_url", ""))
        if not database_url:
            raise ValueError("plan process executor requires settings.database_url")
        scripts_root = _setting(settings, "scripts_root", None)
        if scripts_root:
            package_dir = site_package_dir_in(
                Path(str(scripts_root)).expanduser().resolve(strict=False),
                snapshot.route_script_id,
            )
            if not _package_allows_plan_start(package_dir, snapshot.route_script_id):
                return PlanProcessReport(
                    outcome=_outcome_from_snapshot(
                        snapshot,
                        status="cancelled",
                        error="package publication is in progress before plan start",
                    ),
                    cancelled=True,
                    cancel_kind="package_publication",
                )
        parent_conn, child_conn = multiprocessing.get_context(self._context_name).Pipe(duplex=False)
        process = multiprocessing.get_context(self._context_name).Process(
            target=_plan_child_main,
            args=(int(plan_id),),
            kwargs={
                "database_url": database_url,
                "scripts_root": str(scripts_root) if scripts_root else None,
                "force": bool(force),
                "require_due": bool(require_due),
                "connection": child_conn,
            },
            daemon=False,
        )
        handle = _RunningPlanProcess(
            process=process,
            grace_seconds=limits.terminate_grace_seconds,
        )
        spawned_at = time.monotonic()
        execution_started_at: float | None = None
        last_progress_at: float | None = None
        progress_events = 0
        result_payload: Mapping[str, object] | None = None
        error_payload: Mapping[str, object] | None = None
        timeout_kind: str | None = None

        def consume_event(payload: object) -> None:
            nonlocal execution_started_at, last_progress_at
            nonlocal progress_events, result_payload, error_payload
            if not isinstance(payload, Mapping):
                return
            kind = payload.get("kind")
            if kind in {"started", "progress", "result", "error"}:
                now = time.monotonic()
                if execution_started_at is None:
                    execution_started_at = now
                    last_progress_at = now
            if kind == "progress":
                progress_events += 1
                last_progress_at = time.monotonic()
            elif kind == "result" and isinstance(payload.get("outcome"), Mapping):
                result_payload = payload["outcome"]
            elif kind == "error":
                error_payload = payload

        try:
            process.start()
            child_conn.close()
            while True:
                now = time.monotonic()
                if execution_started_at is None:
                    remaining = limits.startup_timeout_seconds - (now - spawned_at)
                    if remaining <= 0:
                        timeout_kind = "startup_timeout"
                        break
                    poll_for = min(PACKAGE_EXECUTION_POLL_SECONDS, remaining)
                else:
                    elapsed = now - execution_started_at
                    if elapsed >= limits.timeout_seconds:
                        timeout_kind = "wall_clock_timeout"
                        break
                    assert last_progress_at is not None
                    no_progress_remaining = (
                        limits.no_progress_timeout_seconds - (now - last_progress_at)
                        if limits.no_progress_timeout_seconds is not None
                        else PACKAGE_EXECUTION_POLL_SECONDS
                    )
                    if no_progress_remaining <= 0:
                        timeout_kind = "no_progress_timeout"
                        break
                    poll_for = min(
                        PACKAGE_EXECUTION_POLL_SECONDS,
                        max(0.0, limits.timeout_seconds - elapsed),
                        max(0.0, no_progress_remaining),
                    )
                if parent_conn.poll(poll_for):
                    try:
                        payload = parent_conn.recv()
                    except (EOFError, OSError):
                        payload = None
                    consume_event(payload)
                if not process.is_alive():
                    # Drain events sent just before process exit.
                    while parent_conn.poll(0):
                        try:
                            payload = parent_conn.recv()
                        except (EOFError, OSError):
                            break
                        consume_event(payload)
                    process.join(timeout=1.0)
                    break
            if timeout_kind is not None:
                handle.terminate()
                timeout_seconds = (
                    limits.startup_timeout_seconds
                    if timeout_kind == "startup_timeout"
                    else limits.timeout_seconds
                    if timeout_kind == "wall_clock_timeout"
                    else limits.no_progress_timeout_seconds
                )
                reason = f"plan {timeout_kind} after {float(timeout_seconds):g}s"
                outcome = _settle_external_failure(
                    self._session_factory,
                    snapshot,
                    reason=reason,
                    settings=settings,
                    settle=(snapshot.status == "active"),
                )
                return PlanProcessReport(
                    outcome=outcome,
                    timed_out=True,
                    timeout_kind=timeout_kind,
                    progress_events=progress_events,
                    child_pid=process.pid,
                )
            if result_payload is not None:
                from webarchiver.application.crawl_plans import PlanOutcome

                outcome = PlanOutcome(**dict(result_payload))
                cancelled = outcome.status == "cancelled"
                error_text = str(outcome.error or "")
                if cancelled and require_due and "no longer due" in error_text:
                    cancel_kind = "not_due"
                else:
                    cancel_kind = None
                return PlanProcessReport(
                    outcome=outcome,
                    cancelled=cancelled,
                    cancel_kind=cancel_kind,
                    progress_events=progress_events,
                    child_pid=process.pid,
                )
            detail = "child exited without a plan outcome"
            if error_payload:
                detail = f"{error_payload.get('error_type', 'ChildError')}: {error_payload.get('error', '')}"[:500]
            outcome = _settle_external_failure(
                self._session_factory,
                snapshot,
                reason=detail,
                settings=settings,
                settle=(snapshot.status == "active"),
            )
            return PlanProcessReport(
                outcome=outcome,
                cancelled=outcome.status == "cancelled",
                progress_events=progress_events,
                child_pid=process.pid,
            )
        finally:
            with contextlib.suppress(Exception):
                parent_conn.close()
            with contextlib.suppress(Exception):
                child_conn.close()
            handle.terminate()

    def run_plan_id(
        self,
        db,
        plan_id: int,
        *,
        force: bool = False,
        require_due: bool = False,
        timeout_seconds: float | None = None,
        no_progress_timeout_seconds: float | None = None,
    ):
        # The caller's session is generally a short-lived selector session.
        # End any implicit SELECT transaction before the child attempts writes
        # (important for SQLite's rollback journal mode).
        with contextlib.suppress(Exception):
            db.rollback()
        return self.execute(
            int(plan_id),
            force=force,
            require_due=require_due,
            timeout_seconds=timeout_seconds,
            no_progress_timeout_seconds=no_progress_timeout_seconds,
        ).outcome

    def run_next_due(self, db, *, now=None, exclude_ids=frozenset()):
        from webarchiver.application.crawl_plans import due_plans

        plans = due_plans(db, now=now, limit=1, exclude_ids=exclude_ids)
        if not plans:
            with contextlib.suppress(Exception):
                db.rollback()
            return None
        plan_id = int(plans[0].id)
        with contextlib.suppress(Exception):
            db.rollback()
        return self.execute(plan_id, require_due=True).outcome


__all__ = [
    "PackagePublicationState",
    "PackagePublicationTimeout",
    "PlanProcessExecutor",
    "PlanProcessLimits",
    "PlanProcessReport",
    "PlanProcessSnapshot",
    "begin_package_publication",
    "bind_plan_progress",
    "clear_package_publication_owner",
    "finish_package_publication",
    "limits_from_settings",
    "package_publication_state",
    "package_route_read_guard",
    "register_package_publication_owner",
    "release_package_publication_after_transaction",
    "report_plan_progress",
    "session_owns_package_publication",
    "terminate_process_group",
]
