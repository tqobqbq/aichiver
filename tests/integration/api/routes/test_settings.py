from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from aichiver.composition.api_application import build_api_application
from aichiver.application.platform import runtime_settings


@pytest.fixture()
def db(postgres_database_engine: Engine) -> Session:
    settings = runtime_settings.get_settings()
    active_values = {
        key: getattr(settings, key) for key in runtime_settings.SETTING_SPECS
    }
    restart_values = runtime_settings._restart_active_value
    if restart_values is not None:
        restart_values = dict(restart_values)
    maker = sessionmaker(bind=postgres_database_engine, expire_on_commit=False)
    session = maker()
    runtime_settings.clear_overlay_cache()
    try:
        yield session
    finally:
        session.close()
        for key, value in active_values.items():
            setattr(settings, key, value)
        runtime_settings._restart_active_value = restart_values
        runtime_settings.clear_overlay_cache()


def test_settings_routes_roundtrip(db: Session) -> None:
    from aichiver.api.deps import db_session

    app = build_api_application()
    app.dependency_overrides[db_session] = lambda: db
    client = TestClient(app)

    response = client.get("/api/settings")
    assert response.status_code == 200
    assert any(
        item["key"] == "crawl_workers"
        for item in response.json()["editable"]
    )

    response = client.put(
        "/api/settings/crawl_workers",
        json={"value": 6, "updated_by": "operator"},
    )
    assert response.status_code == 200
    assert response.json()["active_value"] == 4
    assert response.json()["pending_value"] == 6

    response = client.put("/api/settings/crawl_workers", json={"value": 9999})
    assert response.status_code == 400

    response = client.put("/api/settings/secret_key", json={"value": "x"})
    assert response.status_code == 404

    response = client.delete("/api/settings/crawl_workers")
    assert response.status_code == 200
    assert response.json() == {"key": "crawl_workers", "removed": True}
