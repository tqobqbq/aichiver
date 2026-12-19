from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text

from aichiver.api.deps import db_session
from aichiver.api.domains import router
from aichiver.application.domains.discovery import search_apexes
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.authoring.generation.target_catalog import TargetCatalog
from aichiver.db.models import ApexDomain, AuthoringWorkflow, SiteAiPackage
from scripts import site_ai_authoring_evidence_tool as tool


@pytest.fixture
def sessions(postgres_session_factory):
    with postgres_session_factory() as db:
        db.add_all([SiteAiPackage(id=0), SiteAiPackage(current_commit_oid="a" * 40)])
        db.flush()
        db.add_all([
            ApexDomain(id=1, apex_hostname="main.test", site_ai_package_id=0),
            ApexDomain(id=2, apex_hostname="media.test", site_ai_package_id=0),
            ApexDomain(id=3, apex_hostname="published.test", site_ai_package_id=1),
            ApexDomain(id=4, apex_hostname="blocked.test", site_ai_package_id=0),
        ])
        db.commit()
    return postgres_session_factory


def start(db, apex_id):
    store = AuthoringJobRepository(db)
    job = store.begin_apex_workflow(apex_id)
    token, _ = store.take_claim(job.job_id)
    store.start_generation(token)
    return token


def test_concurrent_opposite_dependencies_cannot_both_commit(sessions):
    with sessions() as db:
        tokens = [start(db, apex) for apex in (1, 2)]
        db.commit()
    ready = Barrier(2)

    def register(args):
        token, target = args
        ready.wait(timeout=5)
        with sessions() as db:
            try:
                AuthoringJobRepository(db).wait_for_apex(token, target)
                db.commit()
                return "waiting"
            except ValueError as failure:
                assert "cycle" in str(failure)
                return "cycle"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(register, zip(tokens, (2, 1))))
    assert sorted(results) == ["cycle", "waiting"]
    with sessions() as db:
        jobs = db.scalars(select(AuthoringWorkflow)).all()
        assert sorted(row.state for row in jobs) == ["generating", "waiting_dependency"]
        waiting = next(row for row in jobs if row.state == "waiting_dependency")
        other = next(row for row in jobs if row.state == "generating")
        AuthoringJobRepository(db).finish(other.id, state="failed", reason="cycle rejected")
        db.commit()
    with sessions() as db:
        assert AuthoringJobRepository(db).wake_dependencies() == 1
        db.commit()
        assert db.get(AuthoringWorkflow, waiting.id).wait_for_apex_id is None


def test_transitive_cycle_is_rejected_and_failed_root_wakes_chain(sessions):
    with sessions() as db:
        tokens = [start(db, apex) for apex in (1, 2, 3)]
        db.commit()
    with sessions() as db:
        store = AuthoringJobRepository(db)
        store.wait_for_apex(tokens[0], 2)
        store.wait_for_apex(tokens[1], 3)
        db.commit()
    with sessions() as db:
        with pytest.raises(ValueError, match="cycle"):
            AuthoringJobRepository(db).wait_for_apex(tokens[2], 1)
        db.rollback()
    with sessions() as db:
        store = AuthoringJobRepository(db)
        store.finish(tokens[2].job_id, state="failed")
        db.commit()
        assert store.wake_dependencies() == 1
        assert store.get_job(tokens[0].job_id).state == "waiting_dependency"
        store.finish(tokens[1].job_id, state="cancelled")
        db.commit()
        assert store.wake_dependencies() == 1
        db.commit()


def test_wait_also_follows_a_writer_on_the_related_apex_shared_package(sessions):
    with sessions() as db:
        store = AuthoringJobRepository(db)
        source = start(db, 1)
        writer = store.begin_repair(3, 1)
        db.commit()
        result = store.wait_for_apex(source, 3)
        assert result.wait_for_apex_id == 3 and result.target_package_id is None
        db.commit()
    with sessions() as db:
        store = AuthoringJobRepository(db)
        assert store.wake_dependencies() == 0
        store.finish(writer.job_id, state="cancelled")
        db.commit()
        assert store.wake_dependencies() == 1
        db.commit()


def test_catalog_lists_bound_hostnames_and_excludes_in_progress_or_paused_packages(sessions, tmp_path):
    with sessions() as db:
        db.get(ApexDomain, 2).site_ai_package_id = 1
        db.add_all([
            SiteAiPackage(),
            SiteAiPackage(current_commit_oid="c" * 40, runtime_paused=True),
        ])
        db.commit()
    exports = Mock()
    exports.materialize.return_value = SimpleNamespace(source=tmp_path)
    catalog = TargetCatalog(session_scope=sessions, exports=exports)
    snapshot = catalog.snapshot(1)
    assert snapshot.apex_hostname == "main.test"
    assert len(snapshot.packages) == 1
    package = snapshot.packages[0]
    assert package.package_id == 1 and package.current_bindings == 2
    assert package.apex_hostnames == ("media.test", "published.test")
    exports.materialize.assert_called_once_with(package_id=1, commit_oid="a" * 40)
    with sessions() as db:
        AuthoringJobRepository(db).begin_repair(3, 1)
        db.commit()
    assert catalog.snapshot(1).packages == ()


def test_keyword_search_joins_only_current_reusable_snapshot_sources(sessions, monkeypatch, tmp_path):
    with sessions.begin() as db:
        db.add_all(ApexDomain(id=n, apex_hostname=f"{n}published.test", site_ai_package_id=1)
                   for n in range(10, 20))
    export = tmp_path / "export"
    export.mkdir()
    exports = Mock()
    exports.materialize.return_value = SimpleNamespace(source=export)
    catalog = TargetCatalog(session_scope=sessions, exports=exports)
    root = tmp_path / "snapshot"
    root.mkdir()
    catalog.materialize(root, job=SimpleNamespace(job_id=1, apex_domain_id=3), snapshot=catalog.snapshot(3))
    monkeypatch.setenv("AICHIVER_DATABASE_URL", sessions.kw["bind"].url.render_as_string(hide_password=False))
    monkeypatch.chdir(root)
    monkeypatch.delenv("AICHIVER_DISCOVERY_ROOT", raising=False)

    def search(**kwargs):
        return tool._apexes_payload(query="PUBLISHED.test", limit=2, **kwargs)["items"]

    # Authoring must ignore any catalog.json in its candidate.
    assert "source" not in search()[0]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AICHIVER_DISCOVERY_ROOT", str(root))
    exact, related = search()
    assert exact["apex_hostname"] == "published.test"
    assert exact["source"] == related["source"] == "packages/1/"
    assert exact["snapshot_binding_count"] == 11 and len(exact["snapshot_apexes"]) == 8
    assert "snapshot_apexes" not in related
    assert len(search(detail=True)[0]["snapshot_apexes"]) == 11
    assert tool._apexes_payload(query="main", limit=1)["items"][0]["source"] is None

    with sessions.begin() as db:
        writer = AuthoringJobRepository(db).begin_repair(3, 1)
    current = search()[0]
    assert current["source"] is None and current["package_writer"]["job_id"] == writer.job_id
    with sessions.begin() as db:
        AuthoringJobRepository(db).finish(writer.job_id, state="cancelled")
        db.get(SiteAiPackage, 1).current_commit_oid = "b" * 40
    stale = search()[0]
    assert stale["package_state"] == "ready" and stale["source"] is None


def test_search_api_and_evidence_cli_expose_live_jobs_and_are_read_only(sessions, monkeypatch, capsys):
    with sessions() as db:
        store = AuthoringJobRepository(db)
        stale = store.begin_apex_workflow(1)
        store.finish(stale.job_id, state="failed", reason="old failure")
        current = start(db, 1)
        candidate = store.create_target(current)
        failed = store.begin_apex_workflow(2)
        store.finish(failed.job_id, state="failed", reason="model unavailable")
        writer = store.begin_repair(3, 1)
        store.blacklist_apex(4)
        db.commit()
    with sessions() as db:
        db.execute(text("SET TRANSACTION READ ONLY"))
        payload = search_apexes(db, query=" TEST ", limit=32)
        items = {item["apex_hostname"]: item for item in payload["items"]}
        assert items["main.test"]["package_id"] == 0
        assert items["main.test"]["authoring_job"]["job_id"] == current.job_id
        assert items["main.test"]["authoring_job"]["target_package_id"] == candidate.target_package_id
        assert items["main.test"]["authoring_job"]["unfinished"] is True
        assert items["media.test"]["authoring_job"]["resolution"] == "model unavailable"
        assert items["media.test"]["authoring_job"]["unfinished"] is False
        assert items["published.test"]["package_writer"]["job_id"] == writer.job_id
        assert items["published.test"]["package_state"] == "waiting"
        assert items["blocked.test"]["blacklisted"] is True
        assert search_apexes(db, query="test", limit=1)["has_more"] is True
        assert search_apexes(db, query="%", limit=1)["items"] == []
        assert search_apexes(db, query="_", limit=1)["items"] == []
        db.commit()

    app = FastAPI()
    app.include_router(router)

    def session():
        with sessions() as db:
            db.execute(text("SET TRANSACTION READ ONLY"))
            yield db

    app.dependency_overrides[db_session] = session
    with TestClient(app) as client:
        response = client.get("/api/domains/search", params={"q": " TEST ", "limit": 32})
        assert response.status_code == 200 and response.json() == payload
        for params in ({"q": " "}, {"q": "x", "limit": 33}, {"q": "x", "limit": 0}, {}):
            assert client.get("/api/domains/search", params=params).status_code == 422
    monkeypatch.setenv("AICHIVER_DATABASE_URL", sessions.kw["bind"].url.render_as_string(hide_password=False))
    assert tool.main(["apexes", "--query", "TEST", "--limit", "32"]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "ok", **payload}
