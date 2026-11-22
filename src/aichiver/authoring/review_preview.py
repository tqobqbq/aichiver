"""One retained validation snapshot per candidate, with on-demand frontend workers."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from threading import Event, RLock, Thread
import time
import traceback
from uuid import uuid4

from aichiver.authoring.state import STATE_AWAITING_REVIEW, STATE_VALIDATING, WorkflowConflict
from aichiver.authoring.review_snapshot import cleanup_empty_quotas, delete_snapshot, preview_path, snapshot_usage
from aichiver.db.apex_identity import apex_hostnames
from aichiver.db.models import AuthoringWorkflow
from aichiver.infra.process.resources import AuthoringProcessResources, cleanup_deadline
from aichiver.infra.durable_fs import atomic_replace_bytes, remove_tree
from aichiver.packages.contracts import (
    HostProcessingError, PackageCallCancelled, PackageCallFailed, PackageCallTimedOut,
    ValidationError, ValidationReport,
)

_LOG = logging.getLogger(__name__)


def preview_base(job_id: int, commit: str) -> str:
    return f"/api/site-ai/jobs/{job_id}/candidate/preview/{commit}/"


def _write(path: Path, value: dict) -> None:
    atomic_replace_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode(), mode=0o600)


def _read(path: Path) -> dict:
    return json.loads(path.read_text())


def _report(value: dict) -> ValidationReport:
    error = value.get("error")
    return ValidationReport(value["seconds"], value["sdk_calls"], phase=value["phase"],
        stages=value["stages"], validation_scope=value["validation_scope"], snapshot_id=value.get("snapshot_id"),
        error=None if error is None else ValidationError(error["type"], error["message"], error["traceback"]))


@dataclass
class _Preview:
    job_id: int
    commit: str
    epoch: int
    root: Path
    snapshot_path: Path
    touched: float
    process: subprocess.Popen | None = None
    resources: AuthoringProcessResources | None = None
    temporary_root: Path | None = None
    measured: float = 0

    @property
    def retained(self) -> bool:
        return (self.root / "validation.json").exists() and self.snapshot_path.exists()


class CandidatePreviewManager:
    """Validation owns data; opening/pausing review owns only processes."""

    def __init__(self, *, root: Path, settings, sessions, idle_seconds: float = 1800):
        self.root, self.settings, self.sessions = root, settings, sessions
        self.idle_seconds = idle_seconds
        self._entries: dict[int, _Preview] = {}
        self._lock = RLock()
        self._closed = Event()
        self._recover()
        self._janitor = Thread(target=self._maintain, name="candidate-preview-cleanup", daemon=True)
        self._janitor.start()

    def status(self, job_id: int, commit: str, *, epoch: int | None = None, touch: bool = True) -> dict:
        with self._lock:
            entry = self._entries.get(job_id)
            if entry is None or entry.commit != commit or (epoch is not None and entry.epoch != epoch):
                return {"state": "not_started", "candidate_commit_oid": commit}
            if touch:
                entry.touched = time.monotonic()
            value = _read(entry.root / "status.json")
            if entry.process is not None and entry.process.poll() is not None:
                value = _read(entry.root / "status.json")
                if value["state"] in {"validating", "opening", "ready"}:
                    value.update(state="failed", failure_kind="host", error=f"Review worker exited ({entry.process.returncode}).")
                    value.pop("upstream", None)
                    _write(entry.root / "status.json", value)
                self._settle(entry)
                if not entry.retained:
                    delete_snapshot(entry.snapshot_path)
            if value.get("snapshot") and entry.retained and time.monotonic() - entry.measured >= 30:
                try:
                    value["snapshot"].update(snapshot_usage(entry.snapshot_path))
                    value["snapshot"].pop("measurement_error", None)
                except (RuntimeError, OSError) as error:
                    value["snapshot"]["measurement_error"] = str(error)
                entry.measured = time.monotonic()
                # The worker owns status while opening. Avoid overwriting its ready transition.
                if entry.process is None or value["state"] == "ready":
                    _write(entry.root / "status.json", value)
            return {key: item for key, item in value.items() if key != "upstream"}

    def validate(self, job, snapshot, *, deadline_monotonic=None, cancellation=None) -> ValidationReport:
        """The workflow's final submission check; its exact result becomes review data."""
        with self._lock:
            if self._closed.is_set() or (cancellation is not None and cancellation.is_set()):
                raise PackageCallCancelled("Candidate validation cancelled before start")
            if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
                raise PackageCallTimedOut("Candidate validation deadline expired before start")
            previous = self._entries.get(job.job_id)
            if previous is not None and previous.commit == job.candidate_commit_oid and previous.retained:
                # A crash after durable validation but before mark_awaiting_review
                # may give this same submission a new workflow claim. Reuse its result.
                previous.epoch = job.claim_epoch
                config = _read(previous.root / "config.json")
                config["epoch"] = job.claim_epoch
                _write(previous.root / "config.json", config)
                self._pause(previous, "completed submission validation reused")
                value = _read(previous.root / "status.json")
                value["review_epoch"] = job.claim_epoch
                _write(previous.root / "status.json", value)
                return _report(value["trial"])
            with self.sessions() as db:
                identities = ([job.apex_domain_id] if job.apex_domain_id is not None else []) + [
                    item["apex_domain_id"] for item in job.apex_bindings or ()]
                apexes = apex_hostnames(db, identities)
            try:
                entry = self._new(job_id=job.job_id, commit=snapshot.revision, epoch=job.claim_epoch,
                    package_id=job.target_package_id, apexes=apexes, origin="submission")
                self._launch(entry, "validate", deadline_monotonic=deadline_monotonic)
            except Exception as failure:
                raise HostProcessingError(f"Could not initialize candidate snapshot: {failure}") from failure
        while True:
            failure = None
            if self._closed.is_set() or (cancellation is not None and cancellation.is_set()):
                failure = PackageCallCancelled("Candidate validation cancelled")
            elif deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
                failure = PackageCallTimedOut("Candidate validation exceeded its deadline")
            if failure is not None:
                with self._lock:
                    self._pause(entry, str(failure))
                    value = _read(entry.root / "status.json")
                    value.update(state="failed", failure_kind="cancelled" if isinstance(failure, PackageCallCancelled)
                                 else "timeout", error=str(failure))
                    _write(entry.root / "status.json", value)
                raise failure
            value = self.status(job.job_id, job.candidate_commit_oid, epoch=job.claim_epoch)
            if value["state"] == "validated":
                with self._lock:
                    # Wait for the worker to close all resources before returning success.
                    if entry.process is None:
                        return _report(value["trial"])
            elif value["state"] == "failed":
                with self._lock:
                    self._pause(entry, "validation failed")
                kind = value.get("failure_kind", "host")
                error = value.get("error", "Candidate validation failed")
                if kind == "script":
                    failure = PackageCallFailed("ValidationError", error)
                elif kind == "timeout":
                    failure = PackageCallTimedOut(error)
                elif kind == "cancelled":
                    failure = PackageCallCancelled(error)
                else:
                    failure = HostProcessingError(error)
                if value.get("trial") and value["trial"].get("error"):
                    failure.validation_report = _report(value["trial"])
                raise failure
            self._closed.wait(.1)

    def start(self, *, job_id: int, commit: str, epoch: int, package_id: int,
              apexes: dict[int, str], revalidate: bool = False) -> dict:
        with self._lock:
            entry = self._entries.get(job_id)
            if not revalidate:
                if entry is None or (entry.commit, entry.epoch) != (commit, epoch):
                    raise WorkflowConflict("This validation has no retained data; explicitly revalidate the candidate")
                value = self.status(job_id, commit, epoch=epoch)
                if entry.process is not None:
                    return value
                if entry.retained:
                    self._launch(entry, "open")
                    return self.status(job_id, commit, epoch=epoch)
                raise WorkflowConflict("This validation has no retained data; explicitly revalidate the candidate")
            entry = self._new(job_id=job_id, commit=commit, epoch=epoch, package_id=package_id,
                apexes=apexes, origin="revalidation")
            self._launch(entry, "validate_open")
            return self.status(job_id, commit, epoch=epoch)

    def _new(self, *, job_id, commit, epoch, package_id, apexes, origin) -> _Preview:
        if self._closed.is_set():
            raise WorkflowConflict("preview service is stopping")
        if not self.settings.site_ai_snapshot_root:
            raise HostProcessingError("Writable snapshot storage is not configured; full database copies are disabled")
        old = self._entries.get(job_id)
        if old is not None:
            self._discard(old, "replaced by a new validation")
        root = self.root / f"{job_id}-{commit}-{uuid4().hex}"
        root.mkdir(parents=True, mode=0o700)
        branch = preview_path(self.settings)
        config = {"job_id": job_id, "epoch": epoch, "package_id": package_id,
                  "candidate_commit_oid": commit, "base_path": preview_base(job_id, commit),
                  "apexes": apexes, "snapshot_path": str(branch)}
        _write(root / "config.json", config)
        _write(root / "status.json", {"state": "validating", "candidate_commit_oid": commit,
            "review_epoch": epoch, "snapshot_id": branch.name, "validation_origin": origin,
            "started_at": datetime.now(UTC).isoformat()})
        entry = _Preview(job_id, commit, epoch, root, branch, time.monotonic())
        self._entries[job_id] = entry
        return entry

    def _launch(self, entry: _Preview, mode: str, *, deadline_monotonic=None) -> None:
        if self._closed.is_set():
            raise WorkflowConflict("preview service is stopping")
        config = _read(entry.root / "config.json")
        value = _read(entry.root / "status.json")
        try:
            entry.resources = AuthoringProcessResources.create(
                self.settings.site_ai_authoring_cgroup_root, package_id=config["package_id"])
            entry.temporary_root = Path(tempfile.mkdtemp(prefix="aichiver-review-"))
            entry.temporary_root.chmod(0o711)
            config.update(mode=mode, deadline_monotonic=deadline_monotonic, cgroup=str(entry.resources.path),
                          temporary_root=str(entry.temporary_root))
            _write(entry.root / "config.json", config)
            value.update(state="opening" if mode == "open" else "validating")
            for key in ("error", "reason", "upstream", "failure_kind"):
                value.pop(key, None)
            _write(entry.root / "status.json", value)
            environment = {**os.environ,
                "AICHIVER_DATABASE_URL": self.settings.database_url,
                "AICHIVER_LOCAL_ARTIFACT_ROOT": self.settings.local_artifact_root,
                "AICHIVER_SITE_AI_PACKAGE_STORE_ROOT": self.settings.site_ai_package_store_root,
                "AICHIVER_SITE_AI_SNAPSHOT_ROOT": self.settings.site_ai_snapshot_root,
                "AICHIVER_SITE_AI_SNAPSHOT_MAX_EXCLUSIVE_BYTES": str(self.settings.site_ai_snapshot_max_exclusive_bytes),
                "AICHIVER_SCRIPTS_ROOT": self.settings.scripts_root, "TMPDIR": str(entry.temporary_root)}
            with (entry.root / "worker.log").open("ab") as log:
                entry.process = subprocess.Popen([sys.executable, "-m", __name__, str(entry.root / "config.json")],
                    env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        except BaseException as failure:
            self._settle(entry)
            value.update(state="failed", failure_kind="host", error=f"Could not start review worker: {failure}",
                         failure_traceback=traceback.format_exc())
            _write(entry.root / "status.json", value)
            raise

    def upstream(self, job_id: int, commit: str, *, epoch: int) -> str:
        with self._lock:
            if self.status(job_id, commit, epoch=epoch)["state"] != "ready":
                raise WorkflowConflict("candidate preview is not ready")
            return _read(self._entries[job_id].root / "status.json")["upstream"]

    def stop(self, job_id: int, commit: str) -> dict:
        with self._lock:
            entry = self._entries.get(job_id)
            if entry is not None and entry.commit == commit:
                self._pause(entry, "paused by operator; validation data retained")
            return self.status(job_id, commit, touch=False)

    def _settle(self, entry: _Preview) -> None:
        if entry.resources is not None:
            entry.resources.settle(deadline=cleanup_deadline())
        if entry.process is not None:
            entry.process.wait(timeout=5)
        if entry.temporary_root is not None:
            remove_tree(entry.temporary_root)
        entry.process = None
        entry.resources = None
        entry.temporary_root = None

    def _stop_worker(self, entry: _Preview) -> None:
        if entry.process is not None and entry.process.poll() is None:
            entry.process.terminate()
            try:
                entry.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        self._settle(entry)

    def _pause(self, entry: _Preview, reason: str) -> None:
        self._stop_worker(entry)
        value = _read(entry.root / "status.json")
        if entry.retained:
            completed = _read(entry.root / "validation.json")
            value.update(trial=completed["trial"], snapshot=value.get("snapshot", completed["snapshot"]),
                         validated_at=completed["validated_at"])
            value.update(state="validated", reason=reason)
        else:
            delete_snapshot(entry.snapshot_path)
            if value["state"] not in {"failed", "discarded"}:
                value.update(state="failed", failure_kind="cancelled", error=reason)
        value.pop("upstream", None)
        _write(entry.root / "status.json", value)

    def _discard(self, entry: _Preview, reason: str) -> None:
        self._stop_worker(entry)
        delete_snapshot(entry.snapshot_path)
        value = _read(entry.root / "status.json")
        value.update(state="discarded", reason=reason)
        value.pop("upstream", None)
        _write(entry.root / "status.json", value)

    @staticmethod
    def _current(db, entry: _Preview) -> bool:
        row = db.get(AuthoringWorkflow, entry.job_id)
        return row is not None and row.candidate_commit_oid == entry.commit and (
            (row.state == STATE_AWAITING_REVIEW and row.claim_epoch == entry.epoch)
            or row.state == STATE_VALIDATING)

    def _sweep(self) -> None:
        with self._lock, self.sessions() as db:
            for entry in list(self._entries.values()):
                if not self._current(db, entry):
                    self._discard(entry, "candidate changed or review finished")
                    del self._entries[entry.job_id]
                else:
                    value = self.status(entry.job_id, entry.commit, touch=False)
                    if entry.process is not None and value["state"] == "ready" and (
                            time.monotonic() - entry.touched >= self.idle_seconds):
                        self._pause(entry, "idle timeout; validation data retained")
        if self.settings.site_ai_snapshot_root:
            cleanup_empty_quotas(Path(self.settings.site_ai_snapshot_root).parent)

    def _maintain(self) -> None:
        while not self._closed.wait(30):
            try:
                self._sweep()
            except Exception:
                _LOG.exception("Candidate preview cleanup failed")

    def _recover(self) -> None:
        """Reclaim abandoned processes, but preserve completed current validation data."""
        if not self.settings.site_ai_snapshot_root:
            return
        parent = Path(self.settings.site_ai_snapshot_root).resolve().parent / "previews"
        with self.sessions() as db:
            for config_path in sorted(self.root.glob("*/config.json")):
                status_path = config_path.parent / "status.json"
                if status_path.exists() and _read(status_path)["state"] == "discarded":
                    continue
                config = _read(config_path)
                branch = Path(config["snapshot_path"])
                if branch.parent != parent or not branch.name.startswith("review-"):
                    raise RuntimeError("Persisted review snapshot is outside its storage root")
                entry = _Preview(config["job_id"], config["candidate_commit_oid"], config["epoch"],
                                 config_path.parent, branch, time.monotonic())
                if config.get("cgroup"):
                    group = Path(config["cgroup"])
                    if group.parent != Path(self.settings.site_ai_authoring_cgroup_root):
                        raise RuntimeError("Persisted review cgroup is outside its delegated root")
                    entry.resources = AuthoringProcessResources(group)
                if config.get("temporary_root"):
                    temporary = Path(config["temporary_root"])
                    if temporary.parent != Path(tempfile.gettempdir()) or not temporary.name.startswith("aichiver-review-"):
                        raise RuntimeError("Persisted review temporary directory is outside its root")
                    entry.temporary_root = temporary
                if entry.retained and self._current(db, entry):
                    self._pause(entry, "server restarted; validation data retained")
                    self._entries[entry.job_id] = entry
                else:
                    self._discard(entry, "no completed current validation to recover")

    def close(self) -> None:
        self._closed.set()
        self._janitor.join()
        with self._lock:
            for entry in self._entries.values():
                self._pause(entry, "server stopped; validation data retained")


def _worker(config_path: Path) -> None:
    config = _read(config_path)
    (Path(config["cgroup"]) / "cgroup.procs").write_text(str(os.getpid()))
    root = config_path.parent
    status = _read(root / "status.json")

    def stopped(_signal, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stopped)
    signal.signal(signal.SIGINT, stopped)
    try:
        from aichiver.authoring.testing import sandbox
        from aichiver.config import get_settings
        import httpx

        arguments = dict(candidate_commit_oid=config["candidate_commit_oid"], package_id=config["package_id"],
            apexes={int(key): value for key, value in config["apexes"].items()}, seed_settings=get_settings(),
            snapshot_path=Path(config["snapshot_path"]), retain_snapshot=True)
        if config["mode"] != "open":
            with sandbox(**arguments, trial=True, deadline_monotonic=config.get("deadline_monotonic")) as test:
                status.update(trial={**test.initialization_report.as_dict(), "snapshot_id": status["snapshot_id"]},
                              snapshot=test.storage_snapshot)
            # Only a fully committed and closed validation can be resumed after a crash.
            status["snapshot"].update(snapshot_usage(Path(config["snapshot_path"]), sync=True))
            status.update(state="validated", validated_at=datetime.now(UTC).isoformat())
            _write(root / "validation.json", status)
            _write(root / "status.json", status)
        if config["mode"] == "validate":
            return
        status.update(state="opening")
        _write(root / "status.json", status)
        with sandbox(**arguments, resume=True) as test:
            with test.frontend(base_path=config["base_path"], host="127.0.0.1") as address:
                with httpx.Client(trust_env=False, follow_redirects=True) as client:
                    response = client.get(address)
                    if not 200 <= response.status_code < 300:
                        raise RuntimeError(f"Candidate frontend returned HTTP {response.status_code}")
                status.update(state="ready", frontend_url=config["base_path"], upstream=str(response.url))
                _write(root / "status.json", status)
                Event().wait()
    except Exception as failure:
        report = getattr(failure, "validation_report", None)
        kind = "timeout" if isinstance(failure, PackageCallTimedOut) else (
            "cancelled" if isinstance(failure, PackageCallCancelled) else (
                "script" if report is not None and not isinstance(failure, HostProcessingError) else "host"))
        status.update(state="failed", failure_kind=kind, error=f"{type(failure).__name__}: {failure}",
                      failure_traceback=traceback.format_exc())
        if report is not None:
            status["trial"] = {**report.as_dict(), "snapshot_id": status["snapshot_id"]}
        _write(root / "status.json", status)
        _LOG.exception("Candidate validation/review failed")


if __name__ == "__main__":
    _worker(Path(sys.argv[1]))
