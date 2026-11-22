from contextlib import closing

from sqlalchemy import text

from aichiver.packages.runtime import PackageRuntime
from tests.integration.packages.test_failure_receipts import flow as flow


def test_child_transactions_commit_and_rollback_independently(flow):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text('''
import asyncio
from site_package_sdk.aio import db

async def process_url():
    first_open = asyncio.Event()
    second_committed = asyncio.Event()
    pids = []

    async def rollback():
        try:
            async with db.transaction():
                pids.append(await db.scalar("SELECT pg_backend_pid()"))
                await db.execute("INSERT INTO receipt_effects VALUES ('rollback')")
                first_open.set()
                await second_committed.wait()
                raise ValueError("rollback just this transaction")
        except ValueError:
            pass

    async def commit():
        await first_open.wait()
        async with db.transaction():
            pids.append(await db.scalar("SELECT pg_backend_pid()"))
            assert await db.scalar("SELECT count(*) FROM receipt_effects") == 0
            await db.execute("INSERT INTO receipt_effects VALUES ('committed')")
        second_committed.set()

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(rollback())
        tasks.create_task(commit())
    assert len(set(pids)) == 2
    return await db.scalars("SELECT value FROM receipt_effects")

def select(url, function_name, kwargs):
    return process_url()
''')
    with closing(PackageRuntime(lambda _: snapshot, environment_factory=lambda *_: flow.environment)) as runtime:
        assert runtime.call(0, "router", "process_url", {}) == ["committed"]
    with flow.sessions() as db:
        assert db.scalars(text("SELECT value FROM receipt_effects")).all() == ["committed"]


def test_child_committed_stage_survives_parent_failure(flow):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text('''
import asyncio
from site_package_sdk.aio import db

async def child():
    await db.execute("INSERT INTO receipt_effects VALUES ('child progress')")

async def process_url():
    await asyncio.create_task(child())
    async with db.transaction():
        await db.execute("INSERT INTO receipt_effects VALUES ('unfinished parent')")
        raise RuntimeError("parent failed after child commit")

def select(url, function_name, kwargs):
    return process_url()
''')
    import pytest
    from aichiver.packages.contracts import PackageCallFailed

    with closing(PackageRuntime(lambda _: snapshot, environment_factory=lambda *_: flow.environment)) as runtime:
        with pytest.raises(PackageCallFailed, match="parent failed"):
            runtime.call(0, "router", "process_url", {})
    with flow.sessions() as db:
        assert db.scalars(text("SELECT value FROM receipt_effects")).all() == ["child progress"]
