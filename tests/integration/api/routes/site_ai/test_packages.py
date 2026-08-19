from __future__ import annotations

import pytest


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


def test_package_status_filter_is_the_fresh_two_state_vocabulary(api) -> None:
    client, _db, _console = api

    assert (
        client.get("/api/site-ai/packages", params={"status": "active"}).status_code
        == 200
    )
    assert (
        client.get("/api/site-ai/packages", params={"status": "updating"}).status_code
        == 200
    )
    assert (
        client.get("/api/site-ai/packages", params={"status": "candidate"}).status_code
        == 422
    )


def test_default_package_browser_reads_immutable_deployment(api) -> None:
    client, _db, console = api
    snapshot = console.releases.current(0)
    deployed_router = (snapshot.source / "router.py").read_text()
    (console.layout.default_package_root / "router.py").write_text(
        "def route(ctx, url):\n    raise RuntimeError('mutable')\n"
    )

    files = client.get("/api/site-ai/packages/0/files")
    router = client.get("/api/site-ai/packages/0/files/router.py")

    assert files.status_code == 200
    assert [item["path"] for item in files.json()["items"]] == [
        "lifecycle.py",
        "router.py",
    ]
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
