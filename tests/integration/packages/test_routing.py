from types import SimpleNamespace

from sqlalchemy import event, select
import pytest

from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import ApexBlacklistEntry, ApexDomain, SiteAiPackage
from aichiver.packages.contracts import Invocation
from aichiver.packages.routing import APEX_PROCESSABLE, RouteReader


def test_creation_waits_only_for_its_apex_while_repair_waits_for_shared_package(postgres_session_factory):
    sessions = postgres_session_factory
    with sessions() as db:
        db.add(SiteAiPackage(id=0))
        db.add_all([ApexDomain(id=1, apex_hostname="example.com", site_ai_package_id=0),
                    ApexDomain(id=2, apex_hostname="example.org", site_ai_package_id=0)])
        db.commit()
        job = AuthoringJobRepository(db).begin_apex_workflow(1)
        db.commit()
    routes = RouteReader(sessions)
    first = Invocation(0, "router", "process_url", url="https://example.com/page")
    second = Invocation(0, "router", "process_url", url="https://example.org/page")
    assert routes(first) == "waiting"
    assert routes(second) == "ready"
    with sessions() as db:
        store = AuthoringJobRepository(db)
        token, _ = store.take_claim(job.job_id)
        store.start_generation(token)
        store.create_target(token)
        store.begin_update(token)
        db.commit()
    assert routes(first) == "modifying"
    assert routes(second) == "ready"
    with sessions() as db:
        store = AuthoringJobRepository(db)
        store.finish(job.job_id, state="cancelled")
        repair = store.begin_repair(1, 0)
        db.commit()
        eligible = select(ApexDomain.id).join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id).where(APEX_PROCESSABLE)
        assert db.scalars(eligible).all() == []
    assert routes(first) == routes(second) == "waiting"
    assert routes(Invocation(0, "periodic", "task")) == "waiting"
    with sessions() as db:
        store = AuthoringJobRepository(db)
        token, _ = store.take_claim(repair.job_id)
        store.start_generation(token)
        store.begin_update(token)
        db.commit()
    assert routes(first) == routes(second) == "modifying"


@pytest.mark.parametrize("identity, query_count", [
    ("request", 1), ("periodic", 1), ("url", 1), ("missing", 2), ("none", 1),
])
@pytest.mark.parametrize("blacklisted, package_id, expected", [
    (False, 0, "ready"), (True, 0, "unavailable"), (False, 7, "unavailable"),
])
def test_route_reader_queries_the_apex_directly_and_falls_back_only_when_missing(
    postgres_session_factory, identity, query_count, blacklisted, package_id, expected,
):
    sessions = postgres_session_factory
    with sessions.begin() as db:
        db.add_all([SiteAiPackage(id=0), SiteAiPackage(id=7, current_commit_oid="a" * 40)])
        db.flush()
        db.add(ApexDomain(id=1, apex_hostname="example.com", site_ai_package_id=0))
        db.flush()
        if blacklisted:
            db.add(ApexBlacklistEntry(apex_domain_id=1))
        engine = db.get_bind()
    kwargs = {
        "request": {"request": SimpleNamespace(apex_domain_id=1, apex_hostname="stale.example")},
        "periodic": {"apex_id": 1}, "url": {}, "missing": {"apex_id": 99}, "none": {},
    }[identity]
    invocation = Invocation(package_id, "periodic" if identity == "periodic" else "router",
                            "refresh" if identity == "periodic" else "process_url", kwargs,
                            url=None if identity in {"periodic", "none"} else "https://example.com/page")
    statements = []

    def executed(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", executed)
    try:
        assert RouteReader(sessions)(invocation) == ("ready" if identity in {"missing", "none"} else expected)
    finally:
        event.remove(engine, "before_cursor_execute", executed)
    assert len(statements) == query_count


def test_runtime_blacklist_is_live_for_apex_and_subdomains(postgres_session_factory):
    sessions = postgres_session_factory
    with sessions.begin() as db:
        db.add(SiteAiPackage(id=0))
        db.flush()
        db.add(ApexDomain(id=1, apex_hostname="example.com", site_ai_package_id=0))
    routes = RouteReader(sessions)
    invocations = tuple(
        Invocation(0, "router", "process_url", url=url)
        for url in ("https://example.com/page", "https://docs.example.com/page")
    )
    assert [routes(invocation) for invocation in invocations] == ["ready", "ready"]
    with sessions.begin() as db:
        db.add(ApexBlacklistEntry(apex_domain_id=1))
    assert [routes(invocation) for invocation in invocations] == ["unavailable", "unavailable"]
    with sessions.begin() as db:
        db.delete(db.get(ApexBlacklistEntry, 1))
    assert [routes(invocation) for invocation in invocations] == ["ready", "ready"]


@pytest.mark.parametrize("modifying", [False, True])
def test_cross_domain_discovery_commits_source_capture_while_target_is_updating(
    postgres_session_factory, tmp_path, modifying,
):
    from types import SimpleNamespace
    from pydantic import SecretStr
    from site_package_sdk import CaptureRef, ProcessUrlRequest
    from aichiver.db.models import Artifact, GetCapture
    from aichiver.db.url_persistence import get_or_create_url, find_get_url_by_identity
    from aichiver.packages.context.archive import DirectArchive
    from aichiver.packages.factory import build_host_resources, production_environment_factory
    from aichiver.packages.layout import PackageLayout
    from aichiver.packages.runtime import PackageRuntime
    from aichiver.packages.source.contracts import RuntimeSnapshot

    sessions = postgres_session_factory
    with sessions() as db:
        db.add_all([SiteAiPackage(id=0),
                    SiteAiPackage(id=7, current_commit_oid="a" * 40)])
        db.commit()
        source_url = get_or_create_url(db, "https://example.com/page")
        source_id = source_url.id
        source_apex = db.scalar(select(ApexDomain).where(ApexDomain.apex_hostname == "example.com")).id
        target = ApexDomain(apex_hostname="example.org", site_ai_package_id=7)
        db.add(target)
        db.flush()
        store = AuthoringJobRepository(db)
        job = store.begin_repair(target.id, 7)
        if modifying:
            token, _ = store.take_claim(job.job_id)
            store.start_generation(token)
            store.begin_update(token)
        db.commit()

    body = b'<html><body><a href="https://example.org/discovered">Topic links</a></body></html>'
    source = tmp_path / "source"
    source.mkdir()
    (source / "router.py").write_text('''
from site_package_sdk import DefaultSiteScript, FetchedResponse
SITE = DefaultSiteScript()
def fetched(script, state):
    state.response = FetchedResponse(state.request.url, "GET", None, None,
        BODY, 200, "text/html; charset=utf-8", state.request.url)
    return state
SITE.process_hooks.replace("fetch-url", "fetch-url", fetched)
def select(url, function_name, kwargs):
    return getattr(SITE, function_name)(**kwargs)
'''.replace("BODY", repr(body)))
    layout = PackageLayout(tmp_path / "state", source)
    layout.ensure_directories()
    resources = build_host_resources(session_factory=sessions, layout=layout, settings=SimpleNamespace(
        local_artifact_root=tmp_path / "artifacts", local_artifact_packfile_max_bytes=4096,
        default_request_timeout_seconds=5.0, site_ai_authoring_proxy_pool_json=SecretStr('{"routes":[]}'),
    ))
    runtime = PackageRuntime(lambda identity: RuntimeSnapshot(identity, source, f"test-{identity}"),
                             environment_factory=production_environment_factory(resources),
                             route_reader=RouteReader(sessions))
    try:
        request = ProcessUrlRequest(url="https://example.com/page", url_id=source_id,
                                    apex_domain_id=source_apex, apex_hostname="example.com")
        result = runtime.call(0, "router", "process_url", {"request": request}, url=request.url)
        assert result.outcome == "completed"
        with sessions() as db:
            capture = db.scalar(select(GetCapture).where(GetCapture.url_id == source_id))
            assert capture is not None and capture.error_kind is None
            assert db.get(Artifact, capture.artifact_id) is not None
            assert DirectArchive(db, storage=resources.storage).read(
                url=request.url, capture=CaptureRef("get", capture.id),
            ).body == body
            assert find_get_url_by_identity(db, "https://example.org/discovered") is not None
    finally:
        runtime.close()
        resources.close()
