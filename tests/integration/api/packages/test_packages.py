from __future__ import annotations

from tests.helpers.authoring import job_with_conversation

import pytest
from sqlalchemy import event

from aichiver.db.models import ApexBlacklistEntry, ApexDomain, AuthoringWorkflow, SiteAiPackage


def test_package_list_uses_stable_keyset_and_includes_default(api) -> None:
    client, _db, _console = api

    first = client.get("/api/site-ai/packages", params={"limit": 1}).json()
    second = client.get(
        "/api/site-ai/packages",
        params={"limit": 1, "cursor": first["next_cursor"]},
    ).json()

    assert [row["id"] for row in first["items"]] == [1]
    assert [row["id"] for row in second["items"]] == [0]
    assert second["items"][0]["current_binding_count"] == 1
    assert second["next_cursor"] is None


def test_package_search_and_page_jump_use_current_frontend_names(api) -> None:
    client, db, _console = api
    db.get(SiteAiPackage, 1).frontend_registered_name = "example-console"
    db.commit()
    for search in ("1", "example-console"):
        response = client.get("/api/site-ai/packages", params={"q": search}).json()
        assert [row["id"] for row in response["items"]] == [1]
        assert response["items"][0]["frontend_name"] == "example-console"
    assert client.get("/api/site-ai/packages", params={"q": "console"}).json()["items"] == []
    assert [row["id"] for row in client.get("/api/site-ai/packages", params={"q": "console", "match": "contains"}).json()["items"]] == [1]
    assert [row["id"] for row in client.get("/api/site-ai/packages", params={"limit": 1, "offset": 1}).json()["items"]] == [0]


def test_package_and_domain_lists_do_not_advertise_unused_status_filters(api) -> None:
    client, _db, _console = api
    schema = client.get("/openapi.json").json()

    for path in ("/api/site-ai/packages", "/api/domains"):
        parameters = schema["paths"][path]["get"]["parameters"]
        assert "status" not in {parameter["name"] for parameter in parameters}


@pytest.mark.parametrize("extra_packages", [0, 8])
def test_package_list_and_detail_share_bounded_projection_queries(api, extra_packages: int) -> None:
    _client, db, console = api
    revision = db.get(SiteAiPackage, 1).current_commit_oid
    db.add_all([
        SiteAiPackage(id=2, current_commit_oid=revision, runtime_paused=True),
        SiteAiPackage(id=3),
        *(SiteAiPackage(id=package_id) for package_id in range(4, 4 + extra_packages)),
        ApexDomain(id=2, apex_hostname="bound.example", site_ai_package_id=1),
        ApexDomain(id=3, apex_hostname="also-bound.example", site_ai_package_id=1),
        job_with_conversation(db, id=10, apex_domain_id=2, target_package_id=1, operation="repair", state="generating"),
        job_with_conversation(db, id=11, apex_domain_id=1, target_package_id=2, operation="reuse", state="queued"),
        job_with_conversation(db, id=12, apex_domain_id=3, target_package_id=3, operation="create", state="failed"),
    ])
    db.commit()
    selects = []

    def record_select(_connection, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record_select)
    try:
        page = console.list_packages(db, before_id=None, limit=100)
        assert len(selects) == 3
        assert len(page.rows) == 4 + extra_packages
        assert page.has_more is False
        assert page.next_id is None
        listed = {item["id"]: item for item in page.rows}
        for package_id in range(4):
            selects.clear()
            assert console.package(db, package_id) == listed[package_id]
            assert len(selects) == 3

        selects.clear()
        empty = console.list_packages(db, before_id=0, limit=100)
        assert empty.rows == []
        assert empty.next_id is None
        assert len(selects) == 1
    finally:
        event.remove(engine, "before_cursor_execute", record_select)

    assert listed[0] == {
        "id": 0, "frontend_name": None, "status": "ready", "has_writer": False, "runtime_paused": False,
        "current_commit_oid": None, "current_binding_count": 1, "pending_binding_count": 0,
    }
    assert listed[1] == {
        "id": 1, "frontend_name": None, "status": "modifying", "has_writer": True, "runtime_paused": False,
        "current_commit_oid": revision, "current_binding_count": 2, "pending_binding_count": 0,
    }
    assert listed[2] == {
        "id": 2, "frontend_name": None, "status": "waiting", "has_writer": True, "runtime_paused": True,
        "current_commit_oid": revision, "current_binding_count": 0, "pending_binding_count": 1,
    }
    assert listed[3]["status"] == "unavailable"
    assert listed[3]["has_writer"] is False
    assert listed[3]["pending_binding_count"] == 0


@pytest.mark.parametrize("job_state,expected_writer", [("queued", True), ("failed", False)])
def test_domain_writer_projection_includes_unfinished_repair_jobs(api, job_state, expected_writer) -> None:
    client, db, _console = api
    db.get(ApexDomain, 1).site_ai_package_id = 1
    db.add(job_with_conversation(db, apex_domain_id=1, target_package_id=1, operation="repair", state=job_state))
    db.commit()

    response = client.get("/api/domains")

    assert response.status_code == 200
    domain = response.json()["items"][0]
    assert domain["site_ai_package_id"] == 1
    assert domain["site_ai_package_has_writer"] is expected_writer
    assert domain["site_ai_package_waiting"] is False


@pytest.mark.parametrize("query", ["%", "_"])
def test_domain_list_search_treats_wildcards_as_literals(api, query: str) -> None:
    client, _db, _console = api

    response = client.get("/api/domains", params={"q": query})

    assert response.status_code == 200
    assert response.json() == {"items": [], "has_more": False, "next_cursor": None}


def test_domain_blacklist_projection_and_unblacklist_receipt(api) -> None:
    client, db, _console = api
    db.add(ApexBlacklistEntry(apex_domain_id=1))
    db.commit()

    item = client.get("/api/domains").json()["items"][0]
    assert item["blacklisted"] is True
    assert item["route_state"] == "unavailable"

    response = client.delete("/api/domains/1/blacklist")
    assert response.status_code == 200
    assert response.json() == {"id": 1, "blacklisted": False}
    item = client.get("/api/domains").json()["items"][0]
    assert item["blacklisted"] is False
    assert item["route_state"] == "ready"
    assert client.delete("/api/domains/1/blacklist").status_code == 200
    assert client.delete("/api/domains/404/blacklist").status_code == 404


def test_default_package_browser_reads_application_deployment_source(api) -> None:
    client, _db, console = api
    deployed_router = "def select(url, function_name, kwargs):\n    raise RuntimeError('deployed')\n"
    (console.layout.default_package_root / "router.py").write_text(deployed_router)

    files = client.get("/api/site-ai/packages/0/files")
    router = client.get("/api/site-ai/packages/0/files/router.py")

    assert files.status_code == 200
    assert [item["path"] for item in files.json()["items"]] == [
        "lifecycle.py",
        "router.py",
    ]
    assert files.json()["current_commit_oid"] is None
    assert router.status_code == 200
    assert router.json()["encoding"] == "utf-8"
    assert router.json()["content"] == deployed_router


@pytest.mark.parametrize("package_id", [-(1 << 31), -1, 0, (1 << 31) - 1])
def test_package_routes_accept_full_signed_path_identity(
    api,
    package_id: int,
) -> None:
    client, _db, _console = api

    response = client.get(f"/api/site-ai/packages/{package_id}")

    assert response.status_code != 422
