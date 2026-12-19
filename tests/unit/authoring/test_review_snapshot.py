"""Exercise the real snapshot contexts without Btrfs, PostgreSQL or elevated privileges."""
from functools import partial
from pathlib import Path
from subprocess import TimeoutExpired
from types import SimpleNamespace

import pytest

from aichiver.authoring import review_snapshot as snapshots


@pytest.fixture
def branch(tmp_path, monkeypatch):
    root = tmp_path / "branch"
    data = root / "postgres"
    data.mkdir(parents=True)
    version = data / "PG_VERSION"
    version.write_text("17")
    (tmp_path / "pg_ctl").touch()
    pid = data / "postmaster.pid"
    events, failures = [], []

    def create(settings, destination):
        assert destination == root
        events.append("create")
        return {"capture": events.count("create")}

    def delete(destination):
        assert destination == root and not pid.exists()
        events.append("delete")

    def pg_ctl(*command, timeout=None):
        assert Path(command[0]) == tmp_path / "pg_ctl"
        events.append(command[-1])
        if command[-1] == "stop":
            pid.unlink()
            return
        assert command[-1] == "start" and timeout > int(command[command.index("-t") + 1])
        pid.touch()
        log = Path(command[command.index("-l") + 1])
        log.write_text(f"recovery attempt {events.count('start')}")
        if failures:
            raise failures.pop(0)

    monkeypatch.setattr(snapshots, "create_snapshot", create)
    monkeypatch.setattr(snapshots, "delete_snapshot", delete)
    monkeypatch.setattr(snapshots, "_run", pg_ctl)
    monkeypatch.setattr(snapshots, "os", SimpleNamespace(geteuid=lambda: 1, chown=lambda *_: None))
    monkeypatch.setattr(
        snapshots, "Path", lambda path: tmp_path if path == "/usr/lib/postgresql/17/bin" else Path(path),
    )
    settings = SimpleNamespace(database_url="postgresql://localhost/test")
    return SimpleNamespace(
        open=partial(snapshots.writable_snapshot, settings, destination=root),
        root=root, version=version, events=events, failures=failures,
    )


@pytest.mark.parametrize(("retain", "failure"), [
    (False, RuntimeError("first startup failed")),
    (True, TimeoutExpired("pg_ctl", 315)),
])
def test_recovery_failure_recreates_before_the_only_trial(branch, retain, failure):
    branch.failures.append(failure)
    with branch.open(retain=retain) as (root, url, metadata):
        assert root == branch.root and "/test?" in url
        assert metadata == {"capture": 2, "startup_retry": True}
        branch.events.append("trial")
    assert branch.events == [
        "create", "start", "stop", "delete", "create", "start", "trial", "stop",
    ] + ([] if retain else ["delete"])


def test_second_startup_failure_escapes_with_its_own_diagnostics(branch):
    second = RuntimeError("second startup failed")
    branch.failures.extend([RuntimeError("first startup failed"), second])
    with pytest.raises(snapshots.SnapshotStartupError, match="recovery attempt 2") as raised:
        with branch.open():
            pytest.fail("unavailable snapshot reached trial")
    assert raised.value.__cause__ is second
    assert branch.events == ["create", "start", "stop", "delete"] * 2


def test_start_failure_before_log_or_pid_retries_once(branch, monkeypatch):
    def fail_before_launch(*command, timeout):
        assert command[-1] == "start"
        branch.events.append("start")
        raise RuntimeError("pg_ctl could not launch postgres")

    monkeypatch.setattr(snapshots, "_run", fail_before_launch)
    with pytest.raises(snapshots.SnapshotStartupError, match="pg_ctl could not launch postgres"):
        with branch.open():
            pytest.fail("unavailable snapshot reached trial")
    assert branch.events == ["create", "start", "delete"] * 2


def test_retry_creation_conflict_does_not_delete_another_branch(branch, monkeypatch):
    create = snapshots.create_snapshot

    def create_once(settings, destination):
        if "create" in branch.events:
            branch.events.append("conflict")
            raise FileExistsError(destination)
        return create(settings, destination)

    monkeypatch.setattr(snapshots, "create_snapshot", create_once)
    branch.failures.append(RuntimeError("first startup failed"))
    with pytest.raises(FileExistsError):
        with branch.open():
            pytest.fail("another branch reached trial")
    assert branch.events == ["create", "start", "stop", "delete", "conflict"]


def test_configuration_failure_does_not_retry(branch):
    branch.version.write_text("invalid")
    with pytest.raises(RuntimeError, match="Invalid snapshot PostgreSQL version"):
        with branch.open():
            pytest.fail("invalid branch reached trial")
    assert branch.events == ["create", "delete"]


def test_even_a_startup_error_raised_after_yield_cannot_repeat_trial(branch):
    failure = snapshots.SnapshotStartupError("raised by candidate")
    with pytest.raises(snapshots.SnapshotStartupError) as raised:
        with branch.open() as (_, _, metadata):
            assert metadata == {"capture": 1}
            branch.events.append("trial")
            raise failure
    assert raised.value is failure
    assert branch.events == ["create", "start", "trial", "stop", "delete"]


def test_worker_classifies_the_failure_independently_of_the_validation_report(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from aichiver.authoring import submission_validation as worker
    from aichiver.packages.contracts import PackageContractError, ValidationReport

    config = tmp_path / "config.json"
    worker._write(config, {
        "cgroup": str(tmp_path), "candidate_commit_oid": "c" * 40, "package_id": 1,
        "apexes": {}, "snapshot_path": str(tmp_path / "branch"),
    })
    monkeypatch.setattr(worker, "signal", Mock())
    monkeypatch.setattr("aichiver.config.get_settings", Mock())
    for failure, kind in [(OSError("snapshot unavailable"), "host"), (PackageContractError("bad call"), "script")]:
        failure.validation_report = ValidationReport(.1, {}, phase="structure")
        monkeypatch.setattr("aichiver.authoring.testing.sandbox", Mock(side_effect=failure))
        worker._write(tmp_path / "status.json", {"snapshot_id": "test"})
        worker._worker(config)
        status = worker._read(tmp_path / "status.json")
        assert status["failure_kind"] == kind
        assert status["trial"]["phase"] == "structure"
