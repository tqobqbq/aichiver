from __future__ import annotations

from aichiver.site_ai.source.contracts import PackageReleaseError


def test_site_ai_responses_are_never_http_cached(api) -> None:
    client, _db, _console = api

    response = client.get("/api/site-ai/packages")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


def test_snapshot_failures_do_not_expose_internal_paths(api, monkeypatch) -> None:
    client, _db, console = api

    def fail(_db, _package_id: int):
        raise PackageReleaseError(
            "runtime metadata is missing: /srv/private/site-ai/releases/secret.json"
        )

    monkeypatch.setattr(console, "_package_source", fail)

    response = client.get("/api/site-ai/packages/0/files")

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "Site-AI package snapshot is unavailable or inconsistent"
    )
    assert "/srv/private" not in response.text
