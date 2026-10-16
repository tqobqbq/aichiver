from __future__ import annotations


def test_site_ai_responses_are_never_http_cached(api) -> None:
    client, _db, _console = api

    response = client.get("/api/site-ai/packages")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
