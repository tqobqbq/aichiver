from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock

import pytest

from aichiver.packages.contracts import PackageCallCancelled, PackageCallFailed, PackageCellCrashed
from tests.unit.packages.test_runtime import _package, _runtime, _wait_for


ROUTER = '''
import asyncio
import os
from site_package_sdk import expose

PROCESS_URL_CONCURRENCY = 2
host = expose("tests.host")

async def process_url(name, mode="wait"):
    await host.aio("started", name, os.getpid())
    if mode == "spin":
        while True:
            pass
    if mode == "wait":
        await asyncio.sleep(60)
    if mode == "children":
        async with asyncio.TaskGroup() as group:
            for index in range(2):
                group.create_task(host.aio("child", index))
    return os.getpid()

def select(url, function_name, kwargs):
    return globals()[function_name](**kwargs)
'''


def call(runtime, name, mode="wait"):
    return runtime.call(1, "router", "process_url", {"name": name, "mode": mode}, url=f"https://example.org/{name}")


def test_limit_queue_cancellation_and_cooperative_stop_preserve_other_tasks(tmp_path):
    started = {}
    runtime = _runtime({1: _package(tmp_path, 1, router=ROUTER)},
                       host=lambda package, event, name, pid: started.setdefault(name, pid))
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            first = pool.submit(call, runtime, "first")
            second = pool.submit(call, runtime, "second")
            _wait_for(lambda: len(started) == 2)
            third = pool.submit(call, runtime, "third", "done")
            _wait_for(lambda: len(runtime.runs) == 3)
            queued = next(run for run in runtime.runs.values() if run.state == "queued")
            assert runtime.cancel(queued.run_id)
            with pytest.raises(PackageCallCancelled):
                third.result(timeout=5)
            assert "third" not in started
            active = next(run for run in runtime.runs.values() if run.url.endswith("/first"))
            assert runtime.cancel(active.run_id)
            with pytest.raises(PackageCallCancelled):
                first.result(timeout=5)
            assert not second.done()
            assert call(runtime, "fourth", "done") == started["second"] == started["first"]
            runtime.cancel(next(iter(runtime.runs)))
            with pytest.raises(PackageCallCancelled):
                second.result(timeout=5)
    finally:
        runtime.close()


def test_unresponsive_cancellation_retires_shared_cell_but_keeps_queue(tmp_path):
    started = {}
    runtime = _runtime({1: _package(tmp_path, 1, router=ROUTER)},
                       host=lambda package, event, name, pid: started.setdefault(name, pid))
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            peer = pool.submit(call, runtime, "peer")
            _wait_for(lambda: "peer" in started)
            stuck = pool.submit(call, runtime, "stuck", "spin")
            _wait_for(lambda: "stuck" in started)
            queued = pool.submit(call, runtime, "queued", "done")
            _wait_for(lambda: len(runtime.runs) == 3)
            runtime.cancel(next(run.run_id for run in runtime.runs.values() if run.url.endswith("/stuck")))
            for result in (stuck, peer):
                with pytest.raises(PackageCallCancelled):
                    result.result(timeout=5)
            assert queued.result(timeout=5) != started["stuck"]
    finally:
        runtime.close()


@pytest.mark.parametrize("mode", ["crash", "cancel"])
def test_process_exit_and_parent_cancellation_release_waiting_child_lanes(tmp_path, mode):
    ready = Event()
    pids, events = [], []
    snapshot = _package(tmp_path, 1, router='''
import asyncio
import os
from site_package_sdk import expose

async def select(url, function_name, kwargs):
    if kwargs["mode"] == "done":
        return os.getpid()
    child_ready = asyncio.Event()

    async def child():
        await expose("tests.host").aio("child")
        child_ready.set()
        await asyncio.sleep(60)

    asyncio.create_task(child())
    await child_ready.wait()
    await expose("tests.host").aio("ready", os.getpid())
    if kwargs["mode"] == "crash":
        os._exit(17)
    await asyncio.sleep(60)
''')

    def host(_package, name, *args):
        if name == "ready":
            pids.append(args[0])
            ready.set()

    runtime = _runtime({1: snapshot}, host=host, record=events.append)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(call, runtime, "running", mode)
            assert ready.wait(5)
            if mode == "cancel":
                runtime.cancel(next(iter(runtime.runs)))
            expected = PackageCellCrashed if mode == "crash" else PackageCallCancelled
            with pytest.raises(expected):
                result.result(timeout=5)
        assert events.count("open") == events.count("release") == 2
        assert "commit" not in events
        assert runtime.runs == {}
        next_pid = call(runtime, "next", "done")
        assert (next_pid == pids[0]) == (mode == "cancel")
    finally:
        runtime.close()


def test_child_coroutines_use_concurrent_host_lanes(tmp_path):
    entered, release = Event(), Event()
    lock = Lock()
    seen = []

    def host(package, event, *args):
        if event == "child":
            with lock:
                seen.append(args[0])
                if len(seen) == 2:
                    entered.set()
            assert release.wait(5)

    runtime = _runtime({1: _package(tmp_path, 1, router=ROUTER)}, host=host)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(call, runtime, "root", "children")
            assert entered.wait(5), "child RPC requests were serialized"
            release.set()
            result.result(timeout=5)
        assert sorted(seen) == [0, 1]
    finally:
        release.set()
        runtime.close()


def test_lifecycle_rejects_child_sdk_work_without_committing(tmp_path):
    snapshot = _package(tmp_path, 1, router=ROUTER, lifecycle='''
import asyncio
from site_package_sdk import expose
async def prepare():
    await asyncio.create_task(expose("tests.host").aio("child", 1))
def trial(): pass
''')
    runtime = _runtime({1: snapshot}, host=lambda *args: pytest.fail("child SDK ran"))
    try:
        with pytest.raises(Exception, match="sequentially"):
            runtime.validate(snapshot)
    finally:
        runtime.close()


def test_return_waits_for_unfinished_child_cleanup_before_reusing_cell(tmp_path):
    cleaned = []
    snapshot = _package(tmp_path, 1, router='''
import asyncio
from site_package_sdk import expose

async def child():
    try:
        await asyncio.sleep(60)
    finally:
        await expose("tests.host").aio("cleaned")

async def select(url, function_name, kwargs):
    asyncio.create_task(child())
    await asyncio.sleep(0)
    return "done"
''')
    runtime = _runtime({1: snapshot}, host=lambda *args: cleaned.append(args))
    try:
        assert call(runtime, "first") == "done"
        assert len(cleaned) == 1
        assert call(runtime, "second") == "done"
        assert len(cleaned) == 2
    finally:
        runtime.close()


def test_unserializable_result_reports_failure_without_waiting_for_timeout(tmp_path):
    snapshot = _package(tmp_path, 1, router='''
def select(url, function_name, kwargs):
    return lambda: None
''')
    runtime = _runtime({1: snapshot})
    try:
        with pytest.raises(PackageCallFailed, match="pickle"):
            call(runtime, "result")
    finally:
        runtime.close()


def test_same_package_admission_callback_keeps_sdk_work_in_its_original_task(tmp_path):
    snapshot = _package(tmp_path, 1, router='''
import asyncio
from site_package_sdk.aio import packages
from site_package_sdk import expose

async def select(url, function_name, kwargs):
    if function_name == "can_admit_url":
        return await asyncio.create_task(expose("tests.host").aio("admit"))
    return await packages.can_admit_url(url)
''')
    runtime = _runtime({1: snapshot}, host=lambda *args: pytest.fail("admission forked its transaction"))
    try:
        with pytest.raises(PackageCallFailed, match="sequentially"):
            call(runtime, "admission")
    finally:
        runtime.close()


def test_cancelling_admission_callback_preserves_other_running_invocations(tmp_path):
    started = {}
    snapshot = _package(tmp_path, 1, router='''
import asyncio
import os
from site_package_sdk.aio import packages
from site_package_sdk import expose

PROCESS_URL_CONCURRENCY = 2

async def select(url, function_name, kwargs):
    if function_name == "can_admit_url":
        await expose("tests.host").aio("admitting", os.getpid())
        await asyncio.sleep(60)
        return True
    if kwargs["name"] == "admission":
        return await packages.can_admit_url(url)
    return os.getpid()
''')
    runtime = _runtime({1: snapshot}, host=lambda package, name, pid: started.setdefault(name, pid))
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            admission = pool.submit(call, runtime, "admission")
            _wait_for(lambda: "admitting" in started)
            runtime.cancel(next(iter(runtime.runs)))
            with pytest.raises(PackageCallCancelled):
                admission.result(timeout=5)
        assert call(runtime, "next") == started["admitting"]
    finally:
        runtime.close()
