"""Real PostgreSQL proofs for shared pools and independently cancelled package calls."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace

from pydantic import SecretStr
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from aichiver.packages.contracts import PackageCallCancelled
from aichiver.packages.factory import build_host_resources, production_environment_factory
from aichiver.packages.layout import PackageLayout
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot


_FRONTEND = """
import json
from os import getpid
from pathlib import Path
from site_package_sdk import current, db


def write(*, name, marker, seconds):
    backend = db.scalar("SELECT pg_backend_pid()")
    db.execute("INSERT INTO parallel_rpc_probe (name) VALUES (:name)", {"name": name})
    path = Path(marker)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({
        "pid": getpid(), "backend": backend, "scratch": str(current.scratch()),
    }))
    temporary.replace(path)
    db.scalar("SELECT pg_sleep(:seconds)", {"seconds": seconds})
    return backend
"""

_ROUTER = """
import json
from os import getpid
from pathlib import Path
from site_package_sdk import current
from site_package_sdk.aio import db

PROCESS_URL_CONCURRENCY = 2

async def process_url(*, name, marker, seconds):
    await db.execute("INSERT INTO parallel_rpc_probe (name) VALUES (:name)", {"name": name})
    async with db.transaction():
        backend = await db.scalar("SELECT pg_backend_pid()")
        await db.execute("INSERT INTO parallel_rpc_probe (name) VALUES (:name)", {"name": name + ":pending"})
        path = Path(marker)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({
            "pid": getpid(), "backend": backend, "scratch": str(current.scratch()),
        }))
        temporary.replace(path)
        await db.scalar("SELECT pg_sleep(:seconds)", {"seconds": seconds})
    return backend

def select(url, function_name, kwargs):
    return process_url(**kwargs)
"""


def _wait_for(predicate, *, timeout=5):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        result = predicate()
        if result:
            return result
        sleep(0.01)
    pytest.fail("parallel RPC did not reach the expected state before its deadline")


@pytest.mark.parametrize("same_cell", [False, True])
def test_cancel_postgres_rpc_preserves_prior_stage_and_returns_shared_pool(
    postgres_database_engine, tmp_path: Path, same_cell,
) -> None:
    # The fixture's NullPool is a control connection; both calls use this one pool.
    engine = sa.create_engine(postgres_database_engine.url, pool_size=2, max_overflow=0)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE parallel_rpc_probe (name text PRIMARY KEY)"))
    source = tmp_path / "source"
    source.mkdir()
    (source / "router.py").write_text(_ROUTER if same_cell else "def select(url, function_name, kwargs): return True\n")
    (source / "frontend.py").write_text(_FRONTEND)
    resources = build_host_resources(
        session_factory=sessions,
        layout=PackageLayout(tmp_path / "state", source),
        settings=SimpleNamespace(
            local_artifact_root=tmp_path / "artifacts",
            local_artifact_packfile_max_bytes=4096,
            default_request_timeout_seconds=5.0,
            site_ai_authoring_proxy_pool_json=SecretStr('{"routes":[]}'),
        ),
    )
    runtime = PackageRuntime(
        lambda package: RuntimeSnapshot(package, source, "parallel-rpc-postgres"),
        environment_factory=production_environment_factory(resources),
        pycache=tmp_path / "pycache",
        default_timeout=15,
    )

    def execute(name, seconds, package=0):
        entry, function = ("router", "process_url") if same_cell else ("frontend", "write")
        return runtime.call(0 if same_cell else package, entry, function, {
            "name": name, "seconds": seconds, "marker": str(tmp_path / f"{name}.json"),
        })

    def observation(name):
        marker = tmp_path / f"{name}.json"
        return json.loads(marker.read_text()) if marker.exists() else None

    def sleeping(backend):
        with postgres_database_engine.connect() as connection:
            return connection.scalar(sa.text(
                "SELECT wait_event = 'PgSleep' FROM pg_stat_activity WHERE pid = :pid"
            ), {"pid": backend})

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            cancelled = executor.submit(execute, "cancelled", 8)
            first = _wait_for(lambda: observation("cancelled"))
            _wait_for(lambda: sleeping(first["backend"]))
            run_id = runtime.status_snapshot()["runs"][0]["run_id"]

            completed = executor.submit(execute, "completed", 1, 1)
            second = _wait_for(lambda: observation("completed"))
            _wait_for(lambda: sleeping(second["backend"]))
            assert (first["pid"] == second["pid"]) == same_cell
            assert first["backend"] != second["backend"]
            assert engine.pool.checkedout() == 2
            assert runtime.status_snapshot()["active_count"] == 2

            started = monotonic()
            assert runtime.cancel(run_id)
            assert monotonic() - started < 4
            with pytest.raises(PackageCallCancelled):
                cancelled.result(timeout=2)
            assert completed.result(timeout=5) == second["backend"]

        assert runtime.status_snapshot()["active_count"] == 0
        cells = runtime.status_snapshot()["cells"]
        expected_cells = [(0, "idle")] if same_cell else [(0, "idle"), (1, "idle")]
        assert [(cell["package_id"], cell["state"]) for cell in cells] == expected_cells
        assert engine.pool.checkedout() == 0
        assert engine.pool.checkedin() == 2
        assert not Path(first["scratch"]).exists()
        assert not Path(second["scratch"]).exists()
        with engine.connect() as connection:
            expected = ["cancelled", "completed", "completed:pending"] if same_cell else ["cancelled", "completed"]
            assert connection.scalars(sa.text("SELECT name FROM parallel_rpc_probe ORDER BY name")).all() == expected
            assert connection.scalar(sa.text("SELECT 1")) == 1
        assert engine.pool.checkedout() == 0
        # Cooperative cancellation leaves the Cell available for its next call.
        execute("after", 0)
        assert observation("after")["pid"] == first["pid"]
    finally:
        runtime.close()
        resources.close()
        engine.dispose()
