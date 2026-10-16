"""Focused runtime verification of package-controlled site quotas."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from aichiver.capture.politeness.policy import DirectRateLimits
from aichiver.capture.politeness.postgres import PostgresApexThrottle
from aichiver.db.models import ApexRateLimitPolicy
from aichiver.packages.factory import build_host_resources, production_environment_factory
from aichiver.packages.layout import PackageLayout
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot

from tests.integration.conftest import (
    postgres_database_name, postgres_engine, postgres_database_engine,
)


def test_committed_policy_controls_all_instances_without_resetting_usage(postgres_database_engine):
    engine = postgres_database_engine
    a = PostgresApexThrottle(engine=engine, windows=((60, 20),))
    b = PostgresApexThrottle(engine=engine, windows=((60, 20),))
    assert a.reserve("example.com", cost=10) is None
    with Session(engine) as session:
        control = DirectRateLimits(session, a.windows)
        assert control.get("www.example.com")["windows"][0]["used_cost"] == 10
        control.set("example.com", ((60, 40),))
        assert b.reserve("example.com", cost=10) is None  # old committed policy still applies
        assert b.reserve("example.com", cost=10) is not None
        assert control.get("example.com")["windows"][0]["used_cost"] == 20  # fresh quota read
        session.rollback()
    assert b.reserve("example.com", cost=10) is not None
    with Session(engine) as session:
        DirectRateLimits(session, a.windows).set("example.com", ((60, 40),))
        session.commit()
    assert b.reserve("example.com", cost=10) is None
    with Session(engine) as session:
        control = DirectRateLimits(session, a.windows)
        assert control.set("example.com", ((60, 40),))["windows"][0]["used_cost"] == 30
        session.commit()
    assert a.reserve("example.com", cost=10) is None
    assert b.reserve("example.com", cost=1) is not None
    assert b.reserve("other.example", cost=10) is None
    with Session(engine) as session:
        control = DirectRateLimits(session, a.windows)
        assert control.set("example.com", None)["source"] == "default"
        session.commit()
    assert a.reserve("example.com", cost=1) is not None


def test_sdk_lifecycle_policy_is_rolled_back_in_validation_and_committed_on_prepare(postgres_database_engine, tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "router.py").write_text("from site_package_sdk import http\n"
        "def select(url, function_name, kwargs):\n"
        "    return http.get_rate_limit('example.com')\n")
    (source / "lifecycle.py").write_text("from site_package_sdk import http\n"
        "def prepare():\n"
        "    http.set_rate_limit('example.com', ((60, 40),))\n"
        "def trial():\n"
        "    state = http.get_rate_limit('example.com')\n"
        "    assert state['source'] == 'override' and state['windows'][0]['capacity'] == 40\n")
    engine = postgres_database_engine
    snapshot = RuntimeSnapshot(1, source, "quota-test")
    resources = build_host_resources(session_factory=sessionmaker(engine), layout=PackageLayout(tmp_path / "state", source),
        settings=SimpleNamespace(local_artifact_root=tmp_path / "artifacts", local_artifact_packfile_max_bytes=4096,
                                 default_request_timeout_seconds=5.0, site_ai_authoring_proxy_pool_json=SecretStr('{"routes":[]}')))
    throttle = PostgresApexThrottle(engine=engine, windows=((60, 20),))
    runtime = PackageRuntime(lambda _: snapshot, environment_factory=production_environment_factory(resources, throttle=throttle),
                             pycache=tmp_path / "pycache")
    try:
        runtime.validate(snapshot)
        with engine.connect() as connection:
            assert connection.scalar(select(ApexRateLimitPolicy.apex_hostname)) is None
        runtime.prepare(snapshot)
        policy = runtime.call(1, "router", "read_policy", {}, url="https://example.com/")
        assert policy["source"] == "override" and policy["windows"][0]["capacity"] == 40
        assert all(throttle.reserve("example.com", cost=10) is None for _ in range(4))
        runtime.prepare(snapshot)
        assert throttle.reserve("example.com", cost=1) is not None
    finally:
        runtime.close()
        resources.close()
