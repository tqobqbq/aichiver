from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event
import time

import pytest

from aichiver.packages.cell import CURRENT_CANCELLATION, RunCancellation
from aichiver.packages.contracts import (
    PackageCallCancelled,
    PackageCallFailed,
    PackageCallTimedOut,
    PackageCellCrashed,
    PackageContractError,
    PackageDraining,
    PackageRevisionChanged,
    PackageUnavailable,
)
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot
from site_package_sdk import ProcessUrlResult

from tests.helpers.runtime_environment import environment

_ROUTER = """
from __future__ import annotations

import contextvars
import os
from pathlib import Path
import threading
import time

from site_package_sdk import ProcessUrlResult, expose, packages

host = expose("tests.host")
context = expose("tests.context")
HERE = Path(__file__).parent
STATE = {"count": 0}


class Script:
    def count(self):
        STATE["count"] += 1
        return {"count": STATE["count"], "pid": os.getpid()}

    def echo(self, value):
        return host("echo", value)

    def wait_for(self, value):
        return host("wait", value)

    def ordered(self, index):
        host("ordered", index)
        return os.getpid()

    def rendezvous(self):
        return host("barrier", os.getpid())

    def hop(self, target):
        return host("hop", target)

    def block(self):
        def crash():
            time.sleep(0.1)
            os._exit(19)
        threading.Thread(target=crash, daemon=True).start()
        return host("blocking")

    def sleep(self, seconds):
        time.sleep(seconds)
        return seconds

    def announce_sleep(self, seconds, marker="started"):
        (HERE / marker).touch()
        time.sleep(seconds)
        return seconds

    def spawn_child(self):
        import subprocess
        import sys
        return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]).pid

    def sdk_result(self):
        return ProcessUrlResult.deferred('rate_limited', retry_after_seconds=7)

    def custom_result(self):
        class PrivateValue:
            pass
        return PrivateValue()

    def crash(self):
        os._exit(17)

    def boom(self):
        raise LookupError("boom")

    def revision(self):
        return context("revision")

    def admit(self):
        return packages.can_admit_url("https://example.com/allowed")

    def can_admit_url(self, url):
        return host("allowed", url)

    def linger(self, copied):
        def later():
            time.sleep(0.2)
            try:
                host("echo", "late")
            except RuntimeError as failure:
                STATE["late"] = str(failure)
        target = contextvars.copy_context().run if copied else (lambda function: function())
        threading.Thread(target=target, args=(later,), daemon=True).start()
        return "started"

    def late(self):
        return STATE.get("late")


SCRIPT = Script()


def select(url, function_name, kwargs):
    del url
    function = getattr(SCRIPT, function_name, None)
    if not callable(function) or function_name.startswith("_"):
        raise LookupError(function_name)
    return function(**kwargs)
"""

_LIFECYCLE = """
from pathlib import Path

from site_package_sdk import expose

context = expose("tests.context")
EVENTS = Path(__file__).with_name("lifecycle-events.txt")


def prepare():
    marker = "commit" if context("commit") else "rollback"
    with EVENTS.open("a", encoding="utf-8") as stream:
        stream.write(f"prepare:{marker}\\n")


def trial():
    with EVENTS.open("a", encoding="utf-8") as stream:
        stream.write("trial\\n")
"""


def _package(
    root: Path,
    package_id: int,
    *,
    router: str = _ROUTER,
    lifecycle: str = _LIFECYCLE,
) -> RuntimeSnapshot:
    source = root / f"package-{package_id}"
    source.mkdir()
    (source / "router.py").write_text(router, encoding="utf-8")
    (source / "lifecycle.py").write_text(lifecycle, encoding="utf-8")
    return RuntimeSnapshot(
        package_id=package_id,
        source=source.resolve(),
        revision=f"revision-{package_id}",
    )


def _runtime(snapshots, *, cell_target: int = 16, default_timeout: float = 10.0,
             failure_handler=None, **options) -> PackageRuntime:
    return PackageRuntime(
        snapshots.__getitem__ if isinstance(snapshots, dict) else snapshots,
        environment_factory=environment(**options),
        cell_target=cell_target,
        startup_timeout=10.0,
        shutdown_timeout=2.0,
        default_timeout=default_timeout,
        failure_handler=failure_handler,
    )


def _call(
    runtime: PackageRuntime,
    package_id: int,
    function_name: str,
    kwargs: dict[str, object] | None = None,
    *,
    timeout: float | None = None,
) -> object:
    return runtime.call(
        package_id,
        "router",
        function_name,
        kwargs or {},
        url=f"https://package-{package_id}.example/",
        timeout=timeout,
    )


def _wait_for(predicate) -> None:
    deadline = time.monotonic() + 5.0
    while not predicate():
        if time.monotonic() >= deadline:
            pytest.fail("condition did not become true before its deadline")
        time.sleep(0.005)


def _cells(runtime: PackageRuntime) -> list[tuple[int, str, int]]:
    return sorted(
        (cell["package_id"], cell["state"], cell["calls"])
        for cell in runtime.status_snapshot()["cells"]
    )


def _alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def test_calls_of_one_package_reuse_one_resident_cell(tmp_path: Path) -> None:
    runtime = _runtime({1: _package(tmp_path, 1)})
    try:
        first = _call(runtime, 1, "count")
        second = _call(runtime, 1, "count")
        assert (first["count"], second["count"]) == (1, 2)
        assert first["pid"] == second["pid"]
        assert runtime.status_snapshot()["active_count"] == 0
        assert runtime.runs == {}
        assert _cells(runtime) == [(1, "idle", 2)]
    finally:
        runtime.close()


def test_failure_is_reported_after_rollback_before_the_next_queued_call(tmp_path: Path):
    entered, release = Event(), Event()
    snapshots = {
        1: _package(tmp_path, 1, router=_ROUTER.replace(
            'raise LookupError("boom")', 'host("gate")\n        assert False, "ordering contradicted"',
        )),
        2: _package(tmp_path, 2),
    }
    paused, reports, events = set(), [], []
    def resolve(package_id):
        if package_id in paused:
            raise PackageUnavailable("paused after runtime failure")
        return snapshots[package_id]
    def host(package_id, name):
        entered.set()
        assert release.wait(5)
    def report(snapshot, invocation, failure):
        assert events[-1] == "release"
        reports.append((snapshot, invocation, failure))
        paused.add(snapshot.package_id)
    runtime = _runtime(resolve, host=host, record=events.append, failure_handler=report)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(_call, runtime, 1, "boom")
            assert entered.wait(5)
            second = pool.submit(_call, runtime, 1, "count")
            _wait_for(lambda: len(runtime.runs) == 2)
            release.set()
            with pytest.raises(PackageCallFailed, match="ordering contradicted"):
                first.result(timeout=10)
            with pytest.raises(PackageUnavailable, match="paused"):
                second.result(timeout=10)
        assert len(reports) == 1
        assert reports[0][2].error_kind == "AssertionError"
        assert "router.py" in reports[0][2].remote_traceback
        assert _call(runtime, 2, "count")["count"] == 1
        # Validation errors use the existing authoring repair path, not runtime diagnosis.
        (snapshots[2].source / "lifecycle.py").write_text(
            'def prepare(): pass\ndef trial(): assert False, "trial failure"\n'
        )
        with pytest.raises(PackageCallFailed, match="trial failure"):
            runtime.validate(snapshots[2])
        assert len(reports) == 1
    finally:
        release.set()
        runtime.close()


def test_same_package_calls_run_one_at_a_time_in_acceptance_order(tmp_path: Path) -> None:
    events = []

    def host(package_id, name, index):
        events.append(("start", index))
        time.sleep(0.05)
        events.append(("end", index))

    runtime = _runtime({1: _package(tmp_path, 1)}, host=host)
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            calls = []
            for index in range(3):
                calls.append(pool.submit(_call, runtime, 1, "ordered", {"index": index}))
                _wait_for(lambda: len(runtime.runs) == index + 1 or calls[-1].done())
            pids = {future.result(timeout=10) for future in calls}
        assert events == [(stage, index) for index in range(3) for stage in ("start", "end")]
        assert len(pids) == 1
    finally:
        runtime.close()


def test_different_packages_execute_concurrently(tmp_path: Path) -> None:
    barrier = Barrier(2)

    def host(package_id, name, *args):
        assert name == "barrier"
        barrier.wait(timeout=5)
        return package_id

    runtime = _runtime({1: _package(tmp_path, 1), 2: _package(tmp_path, 2)}, host=host)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(_call, runtime, package_id, "rendezvous") for package_id in (1, 2)]
            assert {future.result(timeout=10) for future in futures} == {1, 2}
        assert runtime.status_snapshot()["active_count"] == 0
    finally:
        runtime.close()


def test_sdk_functions_reach_the_registered_host_functions(tmp_path: Path) -> None:
    def host(package_id, name, value):
        assert (package_id, name) == (1, "echo")
        return value

    runtime = _runtime({1: _package(tmp_path, 1)}, host=host)
    try:
        assert _call(runtime, 1, "echo", {"value": [1, "two"]}) == [1, "two"]
    finally:
        runtime.close()


def test_cross_package_cycle_is_reported(tmp_path: Path) -> None:
    def host(package_id, name, target):
        return _call(runtime, int(target), "hop", {"target": package_id})

    runtime = _runtime({1: _package(tmp_path, 1), 2: _package(tmp_path, 2)}, host=host)
    try:
        with pytest.raises(PackageCallFailed, match="cycle"):
            _call(runtime, 1, "hop", {"target": 2})
        assert runtime.status_snapshot()["active_count"] == 0
    finally:
        runtime.close()


def test_drain_finishes_queued_calls_then_retires_the_cell(tmp_path: Path) -> None:
    release, entered = Event(), Event()

    def host(package_id, name, value):
        entered.set()
        assert release.wait(timeout=5)
        return value

    runtime = _runtime({1: _package(tmp_path, 1)}, host=host)
    drained, leave_drain = Event(), Event()

    def drain():
        with runtime.drain(1):
            drained.set()
            assert leave_drain.wait(timeout=5)

    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(_call, runtime, 1, "wait_for", {"value": 1})
            assert entered.wait(timeout=5)
            second = pool.submit(_call, runtime, 1, "wait_for", {"value": 2})
            _wait_for(lambda: len(runtime.runs) == 2)
            draining = pool.submit(drain)
            _wait_for(lambda: runtime.status_snapshot()["blocked_package_ids"] == [1])
            with pytest.raises(PackageDraining):
                _call(runtime, 1, "count")
            assert not drained.is_set()
            release.set()
            assert drained.wait(timeout=5)
            assert (first.result(timeout=1), second.result(timeout=1)) == (1, 2)
            assert runtime.status_snapshot()["cells"] == []
            leave_drain.set()
            draining.result(timeout=5)
        assert _call(runtime, 1, "count")["count"] == 1
    finally:
        release.set()
        leave_drain.set()
        runtime.close()


def test_cancelling_the_running_call_replaces_its_cell_for_the_queue(tmp_path: Path) -> None:
    snapshot = _package(tmp_path, 1)
    runtime = _runtime({1: snapshot})
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(_call, runtime, 1, "announce_sleep", {"seconds": 10, "marker": "first"})
            _wait_for(lambda: (snapshot.source / "first").exists())
            queued = pool.submit(_call, runtime, 1, "count")
            _wait_for(lambda: len(runtime.runs) == 2)
            running = next(run for run in runtime.runs.values() if run.state == "running")
            assert runtime.cancel(running.run_id) is True
            with pytest.raises(PackageCallCancelled):
                first.result(timeout=5)
            assert queued.result(timeout=10)["count"] == 1
            assert runtime.cancel(running.run_id) is False
        assert runtime.status_snapshot()["active_count"] == 0
    finally:
        runtime.close()


def test_cancelling_a_queued_call_removes_it_without_running(tmp_path: Path) -> None:
    snapshot = _package(tmp_path, 1)
    runtime = _runtime({1: snapshot})
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(_call, runtime, 1, "announce_sleep", {"seconds": 0.5, "marker": "first"})
            _wait_for(lambda: (snapshot.source / "first").exists())
            second = pool.submit(_call, runtime, 1, "announce_sleep", {"seconds": 0, "marker": "second"})
            _wait_for(lambda: len(runtime.runs) == 2)
            queued = next(run for run in runtime.runs.values() if run.state == "queued")
            assert runtime.cancel(queued.run_id) is True
            with pytest.raises(PackageCallCancelled):
                second.result(timeout=5)
            assert first.result(timeout=5) == 0.5
        assert not (snapshot.source / "second").exists()
        assert _cells(runtime) == [(1, "idle", 1)]
    finally:
        runtime.close()


def test_the_deadline_includes_time_waiting_in_the_queue(tmp_path: Path) -> None:
    snapshot = _package(tmp_path, 1)
    runtime = _runtime({1: snapshot})
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(_call, runtime, 1, "announce_sleep", {"seconds": 1, "marker": "first"})
            _wait_for(lambda: (snapshot.source / "first").exists())
            with pytest.raises(PackageCallTimedOut):
                _call(runtime, 1, "announce_sleep", {"seconds": 0, "marker": "late"}, timeout=0.3)
            assert first.result(timeout=5) == 1
        assert not (snapshot.source / "late").exists()
    finally:
        runtime.close()


def test_timeout_cleans_the_call_and_the_next_call_gets_a_new_cell(tmp_path: Path) -> None:
    runtime = _runtime({1: _package(tmp_path, 1)})
    try:
        with pytest.raises(PackageCallTimedOut):
            _call(runtime, 1, "sleep", {"seconds": 10}, timeout=0.3)
        assert runtime.status_snapshot()["active_count"] == 0
        assert _call(runtime, 1, "count")["count"] == 1
    finally:
        runtime.close()


def test_retiring_a_cell_reaps_its_descendants(tmp_path: Path) -> None:
    runtime = _runtime({1: _package(tmp_path, 1)})
    try:
        child_pid = _call(runtime, 1, "spawn_child")
        assert _alive(child_pid)
        with runtime.drain(1):
            pass
        _wait_for(lambda: not _alive(child_pid))
    finally:
        runtime.close()


def test_sdk_values_cross_the_wire(tmp_path: Path) -> None:
    runtime = _runtime({1: _package(tmp_path, 1)})
    try:
        assert _call(runtime, 1, "sdk_result") == ProcessUrlResult.deferred("rate_limited", retry_after_seconds=7)
    finally:
        runtime.close()


def test_package_failures_keep_the_resident_cell(tmp_path: Path) -> None:
    runtime = _runtime({1: _package(tmp_path, 1)})
    try:
        first = _call(runtime, 1, "count")
        with pytest.raises(PackageCallFailed, match="boom"):
            _call(runtime, 1, "boom")
        after = _call(runtime, 1, "count")
        assert (after["count"], after["pid"]) == (2, first["pid"])
    finally:
        runtime.close()


def test_missing_router_select_fails_during_startup(tmp_path: Path) -> None:
    runtime = _runtime({1: _package(tmp_path, 1, router="def route(url): return None")})
    try:
        with pytest.raises(PackageContractError, match="select"):
            _call(runtime, 1, "count")
        assert runtime.status_snapshot()["active_count"] == 0
        assert runtime.status_snapshot()["cells"] == []
    finally:
        runtime.close()


def test_lifecycle_validation_and_prepare_use_one_shot_cells(tmp_path: Path) -> None:
    snapshot = _package(tmp_path, 1)
    events = []
    runtime = _runtime({}, record=events.append)
    try:
        runtime.validate(snapshot)
        runtime.prepare(snapshot)
        assert (snapshot.source / "lifecycle-events.txt").read_text().splitlines() == [
            "prepare:rollback", "trial", "prepare:commit",
        ]
        assert events == ["open", "result", "release", "open", "result", "commit", "release"]
        assert runtime.status_snapshot()["cells"] == []
        assert runtime.runs == {}
    finally:
        runtime.close()


def test_source_precondition_rejects_stale_calls_before_start(tmp_path: Path) -> None:
    snapshot = _package(tmp_path, 1)
    runtime = _runtime({1: snapshot})
    try:
        with pytest.raises(PackageRevisionChanged):
            runtime.call(1, "router", "count", {}, url="https://example.com/", expected_revision="old")
        assert runtime.status_snapshot()["active_count"] == 0
        assert runtime.call(1, "router", "count", {}, url="https://example.com/", expected_revision=snapshot.revision)["count"] == 1
    finally:
        runtime.close()


def test_a_new_revision_replaces_the_cell(tmp_path: Path) -> None:
    old = _package(tmp_path, 1)
    current = [old]
    runtime = _runtime(lambda _package_id: current[0])
    try:
        first = _call(runtime, 1, "count")
        current[0] = replace(old, revision="next-revision")
        second = _call(runtime, 1, "count")
        assert second["count"] == 1
        assert second["pid"] != first["pid"]
        assert [cell["revision"] for cell in runtime.status_snapshot()["cells"]] == ["next-revision"]
    finally:
        runtime.close()


def test_idle_cells_beyond_the_soft_target_are_retired_least_recently_used_first(tmp_path: Path) -> None:
    snapshots = {package: _package(tmp_path, package) for package in (1, 2)}
    runtime = _runtime(snapshots, cell_target=1)
    try:
        first = _call(runtime, 1, "count")
        _call(runtime, 2, "count")
        assert _cells(runtime) == [(2, "idle", 1)]
        again = _call(runtime, 1, "count")
        assert again["count"] == 1
        assert again["pid"] != first["pid"]
        assert _cells(runtime) == [(1, "idle", 1)]
    finally:
        runtime.close()


def test_busy_cells_are_never_retired_so_the_target_is_soft(tmp_path: Path) -> None:
    snapshots = {package: _package(tmp_path, package) for package in (1, 2)}
    runtime = _runtime(snapshots, cell_target=1)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(_call, runtime, 1, "announce_sleep", {"seconds": 0.3})
            _wait_for(lambda: (snapshots[1].source / "started").exists())
            second = pool.submit(_call, runtime, 2, "announce_sleep", {"seconds": 0.6})
            _wait_for(lambda: (snapshots[2].source / "started").exists())
            assert _cells(runtime) == [(1, "busy", 1), (2, "busy", 1)]
            assert first.result(timeout=5) == 0.3
            # Over the target and idle: package 1's Cell is retired right away.
            assert _cells(runtime) == [(2, "busy", 1)]
            assert second.result(timeout=5) == 0.6
        assert _cells(runtime) == [(2, "idle", 1)]
    finally:
        runtime.close()


def test_admission_entry_decides_a_batch_with_the_package_router(tmp_path: Path) -> None:
    runtime = _runtime(
        {1: _package(tmp_path, 1)},
        host=lambda package_id, name, url: url.endswith("/yes"),
    )
    try:
        assert runtime.call(
            1, "admission", "can_admit_url",
            {"urls": ["https://example.com/yes", "https://example.com/no"]},
        ) == [True, False]
    finally:
        runtime.close()


@pytest.mark.parametrize(
    ("copied", "message"),
    [(True, "finished package call"), (False, "active package call")],
)
def test_work_left_over_from_a_finished_call_cannot_reach_the_host(
    tmp_path: Path, copied: bool, message: str,
) -> None:
    served = []
    runtime = _runtime(
        {1: _package(tmp_path, 1)}, host=lambda *args: served.append(args),
    )
    try:
        assert _call(runtime, 1, "linger", {"copied": copied}) == "started"
        time.sleep(0.5)
        assert message in _call(runtime, 1, "late")
        assert served == []
    finally:
        runtime.close()


def test_close_cancels_running_and_queued_calls(tmp_path: Path) -> None:
    snapshot = _package(tmp_path, 1)
    runtime = _runtime({1: snapshot})
    with ThreadPoolExecutor(max_workers=2) as pool:
        active = pool.submit(_call, runtime, 1, "announce_sleep", {"seconds": 10})
        _wait_for(lambda: (snapshot.source / "started").exists())
        queued = pool.submit(_call, runtime, 1, "count")
        _wait_for(lambda: len(runtime.runs) == 2)
        runtime.close()
        for future in (active, queued):
            with pytest.raises(PackageCallCancelled):
                future.result(timeout=5)
    assert runtime.status_snapshot()["active_count"] == 0
    assert runtime.status_snapshot()["cells"] == []


def test_unexpected_host_interrupt_propagates_and_retires_the_cell(tmp_path: Path) -> None:
    def host(*args):
        raise KeyboardInterrupt("operator interrupted host callback")

    runtime = _runtime({1: _package(tmp_path, 1)}, host=host)
    try:
        with pytest.raises(KeyboardInterrupt):
            _call(runtime, 1, "echo", {"value": 1})
        assert runtime.status_snapshot()["active_count"] == 0
        assert _call(runtime, 1, "count")["count"] == 1
    finally:
        runtime.close()


def test_child_crash_is_cleaned_before_the_next_call(tmp_path: Path) -> None:
    runtime = _runtime({1: _package(tmp_path, 1)})
    try:
        with pytest.raises(PackageCellCrashed):
            _call(runtime, 1, "crash")
        assert runtime.status_snapshot()["active_count"] == 0
        assert _call(runtime, 1, "count")["count"] == 1
    finally:
        runtime.close()


def test_expired_validation_deadline_does_not_import_candidate(tmp_path: Path) -> None:
    snapshot = _package(tmp_path, 1, router="from pathlib import Path\nPath(__file__).with_name('imported').touch()\ndef select(url, name, kwargs): return None\n")
    runtime = _runtime({})
    try:
        with pytest.raises(PackageCallTimedOut):
            runtime.validate(snapshot, deadline_monotonic=time.monotonic() - 1)
        assert not (snapshot.source / "imported").exists()
    finally:
        runtime.close()


def test_validation_cancellation_stops_the_process(tmp_path: Path) -> None:
    snapshot = _package(tmp_path, 1, lifecycle=(
        "import time\nfrom pathlib import Path\n"
        "def prepare():\n    Path(__file__).with_name('started').touch()\n    time.sleep(10)\n"
        "def trial(): pass\n"
    ))
    cancellation = Event()
    runtime = _runtime({})
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(runtime.validate, snapshot, cancellation=cancellation)
            _wait_for(lambda: (snapshot.source / "started").exists())
            cancellation.set()
            with pytest.raises(PackageCallCancelled):
                result.result(timeout=5)
        assert runtime.runs == {}
    finally:
        runtime.close()


def test_cancel_during_import_prevents_script_execution(tmp_path: Path) -> None:
    snapshot = _package(tmp_path, 1, router=(
        "from pathlib import Path\nimport time\nPath(__file__).with_name('starting').touch()\ntime.sleep(10)\ndef select(url, name, kwargs): return None\n"
    ))
    runtime = _runtime({1: snapshot})
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            active = pool.submit(_call, runtime, 1, "count")
            _wait_for(lambda: (snapshot.source / "starting").exists())
            runtime.cancel(next(iter(runtime.runs)))
            with pytest.raises(PackageCallCancelled):
                active.result(timeout=5)
        assert runtime.status_snapshot()["active_count"] == 0
        assert runtime.status_snapshot()["cells"] == []
    finally:
        runtime.close()


def test_failed_import_does_not_strand_queued_calls(tmp_path: Path) -> None:
    snapshot = _package(tmp_path, 1, router="raise RuntimeError('import refused')\n")
    runtime = _runtime({1: snapshot})
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(_call, runtime, 1, "count") for _ in range(2)]
            for call in calls:
                with pytest.raises(PackageCallFailed, match="import refused"):
                    call.result(timeout=10)
        assert runtime.runs == {}
        (snapshot.source / "router.py").write_text(_ROUTER)
        assert _call(runtime, 1, "count")["count"] == 1
    finally:
        runtime.close()


def test_resources_stay_in_host_and_same_package_admission_can_use_rpc(tmp_path: Path) -> None:
    events = []
    runtime = _runtime(
        {1: _package(tmp_path, 1)},
        host=lambda package_id, name, url: url.startswith("https:"),
        record=events.append,
    )
    try:
        assert _call(runtime, 1, "admit") is True
        assert events == ["open", "result", "commit", "release"]
    finally:
        runtime.close()


def test_child_crash_interrupts_a_host_rpc_before_the_call_deadline(tmp_path: Path) -> None:
    interrupted, entered = Event(), Event()

    def host(*args):
        entered.set()
        assert interrupted.wait(timeout=5), "host operation was not interrupted after Cell death"
        return "too late"

    runtime = _runtime(
        {1: _package(tmp_path, 1)}, host=host, cancel=interrupted.set, default_timeout=20,
    )
    try:
        started = time.monotonic()
        with pytest.raises(PackageCellCrashed, match="during a call"):
            _call(runtime, 1, "block")
        assert entered.is_set()
        assert time.monotonic() - started < 5
    finally:
        runtime.close()


def test_cancellation_retries_if_the_first_driver_interrupt_precedes_the_query(tmp_path: Path) -> None:
    entered, interrupted = Event(), Event()
    attempts = []

    def cancel():
        attempts.append(True)
        if len(attempts) >= 2:
            interrupted.set()

    def host(*args):
        entered.set()
        assert interrupted.wait(timeout=5), "cancellation was not retried"

    runtime = _runtime({1: _package(tmp_path, 1)}, host=host, cancel=cancel, default_timeout=20)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(_call, runtime, 1, "echo", {"value": 1})
            assert entered.wait(timeout=5)
            runtime.cancel(next(iter(runtime.runs)))
            with pytest.raises(PackageCallCancelled):
                result.result(timeout=5)
        assert len(attempts) >= 2
    finally:
        runtime.close()


def test_commit_and_cancellation_have_one_winner():
    committed = RunCancellation()
    with committed.commit_scope():
        pass
    committed.stop(PackageCallCancelled("too late"))
    assert not committed.is_set()
    committed.raise_if_cancelled()

    stopped = RunCancellation()
    stopped.stop(PackageCallCancelled("stop before commit"))
    assert stopped.is_set()
    with pytest.raises(PackageCallCancelled, match="before commit"):
        with stopped.commit_scope():
            pytest.fail("cancelled operation entered commit")


def test_ancestor_cancellation_is_checked_at_call_and_commit_without_a_watcher():
    ancestor = RunCancellation()
    parent = RunCancellation(ancestor)
    child = RunCancellation(parent)
    assert not child.is_set()
    ancestor.stop(PackageCallCancelled("stop the whole call tree"))
    assert child.is_set()
    with pytest.raises(PackageCallCancelled):
        child.raise_if_cancelled()
    with pytest.raises(PackageCallCancelled):
        with child.commit_scope():
            pytest.fail("a cancelled descendant entered commit")


def test_source_resolution_observes_parent_cancellation_before_starting_a_cell(tmp_path: Path):
    snapshot = _package(tmp_path, 1)
    cancellation = Event()
    resolutions = []

    def resolve(package):
        resolutions.append(package)
        cancellation.set()
        return snapshot

    runtime = _runtime(resolve)
    token = CURRENT_CANCELLATION.set(cancellation)
    try:
        for _ in range(2):
            with pytest.raises(PackageCallCancelled):
                _call(runtime, 1, "count")
        assert resolutions == [1]
        assert runtime.status_snapshot()["active_count"] == 0
        assert runtime.status_snapshot()["cells"] == []
    finally:
        CURRENT_CANCELLATION.reset(token)
        runtime.close()


def test_blocked_source_resolution_does_not_block_cancellation_of_an_active_call(tmp_path: Path) -> None:
    snapshots = {package: _package(tmp_path, package) for package in (1, 2)}
    resolving, release = Event(), Event()

    def resolve(package):
        if package == 2:
            resolving.set()
            assert release.wait(timeout=10)
        return snapshots[package]

    runtime = _runtime(resolve)
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            active = pool.submit(_call, runtime, 1, "announce_sleep", {"seconds": 10})
            _wait_for(lambda: (snapshots[1].source / "started").exists())
            run_id = next(iter(runtime.runs))
            unresolved = pool.submit(_call, runtime, 2, "count")
            try:
                assert resolving.wait(timeout=5)
                stopped = pool.submit(runtime.cancel, run_id)
                assert stopped.result(timeout=2) is True
                with pytest.raises(PackageCallCancelled):
                    active.result(timeout=2)
                assert not unresolved.done()
            finally:
                release.set()
            assert unresolved.result(timeout=5)["count"] == 1
    finally:
        release.set()
        runtime.close()


def test_a_call_accepted_before_a_publication_drain_keeps_its_resolved_source(tmp_path: Path) -> None:
    old = _package(tmp_path, 1)
    current = [old]
    resolving, release = Event(), Event()

    def resolve(package):
        snapshot = current[0]
        if snapshot is old and not resolving.is_set():
            resolving.set()
            assert release.wait(timeout=10)
        return snapshot

    runtime = _runtime(resolve)
    published = Event()

    def publish():
        with runtime.drain(1):
            current[0] = replace(old, revision="published-revision")
            published.set()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(_call, runtime, 1, "revision")
            assert resolving.wait(timeout=5)
            publication = pool.submit(publish)
            _wait_for(lambda: runtime.status_snapshot()["blocked_package_ids"] == [1])
            assert not published.is_set()
            release.set()
            assert pending.result(timeout=5) == old.revision
            publication.result(timeout=5)
        assert _call(runtime, 1, "revision") == "published-revision"
    finally:
        release.set()
        runtime.close()


def test_cancelling_a_parent_call_stops_its_nested_call_without_stopping_unrelated_work(tmp_path: Path) -> None:
    snapshots = {package: _package(tmp_path, package) for package in (1, 2, 3)}
    unrelated_started, release_unrelated = Event(), Event()

    def host(package_id, name, *args):
        if package_id == 1:
            assert name == "hop"
            return _call(runtime, int(args[0]), "announce_sleep", {"seconds": 10, "marker": "nested"})
        assert package_id == 3 and name == "echo"
        unrelated_started.set()
        assert release_unrelated.wait(timeout=10)
        return args[0]

    runtime = _runtime(snapshots, host=host, default_timeout=20)
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            unrelated = pool.submit(_call, runtime, 3, "echo", {"value": "unaffected"})
            parent = pool.submit(_call, runtime, 1, "hop", {"target": 2})
            try:
                assert unrelated_started.wait(timeout=5)
                _wait_for(lambda: (snapshots[2].source / "nested").exists())
                assert runtime.status_snapshot()["active_count"] == 3
                parent_id = next(run_id for run_id, run in runtime.runs.items() if run.package_id == 1)
                assert pool.submit(runtime.cancel, parent_id).result(timeout=5) is True
                with pytest.raises(PackageCallCancelled):
                    parent.result(timeout=5)
                assert {run.package_id for run in runtime.runs.values()} == {3}
                assert not unrelated.done()
            finally:
                release_unrelated.set()
            assert unrelated.result(timeout=5) == "unaffected"
        assert runtime.status_snapshot()["active_count"] == 0
    finally:
        release_unrelated.set()
        runtime.close()


def test_cancelling_validation_also_stops_its_nested_live_call(tmp_path: Path) -> None:
    candidate = _package(
        tmp_path, 1,
        lifecycle=(
            "from site_package_sdk import expose\nhost = expose('tests.host')\n"
            "def prepare(): host('nested', 2)\ndef trial(): pass\n"
        ),
    )
    live = _package(tmp_path, 2)
    cancellation = Event()

    def host(package_id, name, target):
        assert package_id == 1 and name == "nested" and target == 2
        return _call(runtime, 2, "announce_sleep", {"seconds": 10}, timeout=20)

    runtime = _runtime({2: live}, host=host)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(runtime.validate, candidate, cancellation=cancellation)
            try:
                _wait_for(lambda: (live.source / "started").exists())
                assert runtime.status_snapshot()["active_count"] == 2
            finally:
                cancellation.set()
            with pytest.raises(PackageCallCancelled):
                pending.result(timeout=5)
        assert runtime.status_snapshot()["active_count"] == 0
    finally:
        cancellation.set()
        runtime.close()
