from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from webarchiver.api.app import create_app
from webarchiver.application import runtime_settings
from webarchiver.capture_identity import CAPTURE_TIMEOUT_MAX_SECONDS
from webarchiver.db.models import RuntimeSetting
from webarchiver.settings import Settings


SITE_AI_LIMIT_KEYS = {
    f"site_ai_{phase}_{name}"
    for phase in ("validation", "runtime")
    for name in (
        "wall_seconds",
        "memory_bytes",
        "pids",
        "scratch_bytes",
        "result_bytes",
        "log_bytes",
        "rpc_bytes",
    )
}

LEGACY_SETTING_KEYS = {
    "generated_scripts_dir",
    "default_workspace_name",
    "plan_max_fetches",
    "plan_max_seconds",
}
LEGACY_SETTING_PREFIXES = (
    "trial_",
    "enable_trial_",
    "plan_process_",
    "script_",
    "worker_",
)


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


def test_list_settings_reports_defaults_and_masks_sensitive_values(db: Session) -> None:
    payload = runtime_settings.list_settings(db)

    editable = {item["key"]: item for item in payload["editable"]}
    assert "crawl_workers" in editable
    assert editable["crawl_workers"]["override_value"] is None
    assert editable["crawl_workers"]["active_value"] == editable["crawl_workers"]["default_value"]
    assert editable["crawl_workers"]["apply_mode"] == "restart-required"
    read_only = {item["key"]: item for item in payload["read_only"]}
    assert "database_url" in read_only
    assert "webarchiver:webarchiver@" not in str(read_only["database_url"]["value"])
    # No sensitive key is ever editable.
    assert not set(read_only) & set(editable)


def test_only_fresh_site_ai_limits_are_exposed_without_hard_maximum(db: Session) -> None:
    payload = runtime_settings.list_settings(db)
    editable = {item["key"]: item for item in payload["editable"]}

    assert SITE_AI_LIMIT_KEYS <= editable.keys()
    assert all(editable[key]["maximum"] is None for key in SITE_AI_LIMIT_KEYS)
    exposed = (
        Settings.model_fields.keys()
        | editable.keys()
        | {item["key"] for item in payload["read_only"]}
    )
    assert not LEGACY_SETTING_KEYS & exposed
    assert not any(key.startswith(LEGACY_SETTING_PREFIXES) for key in exposed)


def test_site_ai_limit_spec_accepts_values_above_any_old_platform_ceiling() -> None:
    assert runtime_settings.SETTING_SPECS[
        "site_ai_validation_wall_seconds"
    ].validate(10**100) == float(10**100)
    assert runtime_settings.SETTING_SPECS[
        "site_ai_runtime_memory_bytes"
    ].validate(10**100) == 10**100


def test_site_ai_wall_limit_accepts_any_finite_positive_value() -> None:
    spec = runtime_settings.SETTING_SPECS["site_ai_validation_wall_seconds"]

    assert spec.maximum is None
    assert spec.validate(1e-300) == 1e-300
    for invalid in (
        0,
        -1,
        10**1_000,
        float("nan"),
        float("inf"),
        float("-inf"),
    ):
        with pytest.raises(ValueError):
            spec.validate(invalid)

    with pytest.raises(ValueError):
        Settings(site_ai_validation_wall_seconds=float("inf"))


@pytest.mark.parametrize(
    "key",
    ("default_request_timeout_seconds", "default_playwright_timeout_seconds"),
)
def test_runtime_capture_timeout_uses_compact_capture_id_limit(key: str) -> None:
    spec = runtime_settings.SETTING_SPECS[key]

    assert spec.maximum == CAPTURE_TIMEOUT_MAX_SECONDS
    assert spec.validate(CAPTURE_TIMEOUT_MAX_SECONDS) == float(
        CAPTURE_TIMEOUT_MAX_SECONDS
    )
    with pytest.raises(ValueError, match=str(CAPTURE_TIMEOUT_MAX_SECONDS)):
        spec.validate(CAPTURE_TIMEOUT_MAX_SECONDS + 1)


def test_set_setting_persists_and_overrides_effective_value(db: Session) -> None:
    result = runtime_settings.set_setting(db, key="crawl_workers", value=8, updated_by="operator")

    assert result["key"] == "crawl_workers"
    assert result["override_value"] == 8
    assert result["active_value"] == 4
    assert result["pending_value"] == 8
    listed = {item["key"]: item for item in runtime_settings.list_settings(db)["editable"]}
    assert listed["crawl_workers"]["override_value"] == 8
    assert listed["crawl_workers"]["updated_by"] == "operator"


def test_set_setting_rejects_out_of_bounds_and_wrong_type(db: Session) -> None:
    with pytest.raises(ValueError):
        runtime_settings.set_setting(db, key="crawl_workers", value=0)
    with pytest.raises(ValueError):
        runtime_settings.set_setting(db, key="crawl_workers", value="four")
    with pytest.raises(ValueError):
        runtime_settings.set_setting(db, key="escalation_enabled", value=1)
    with pytest.raises(KeyError):
        runtime_settings.set_setting(db, key="database_url", value="postgres://evil")


def test_delete_setting_restores_environment_baseline(db: Session) -> None:
    from webarchiver.settings import get_settings

    runtime_settings.set_setting(db, key="proxy_pool_enabled", value=True)
    assert get_settings().proxy_pool_enabled is True

    assert runtime_settings.delete_setting(db, key="proxy_pool_enabled") is True
    assert get_settings().proxy_pool_enabled is False
    assert runtime_settings.delete_setting(db, key="proxy_pool_enabled") is False


def test_overlay_ignores_corrupt_or_unknown_rows(db: Session) -> None:
    db.add(RuntimeSetting(key="not_a_real_key", value_json={"value": 1}))
    db.add(RuntimeSetting(key="crawl_workers", value_json={"value": "corrupt"}))
    db.commit()
    runtime_settings.clear_overlay_cache()

    # Corrupt/unknown rows fall back to the environment baseline.
    listed = {item["key"]: item for item in runtime_settings.list_settings(db)["editable"]}
    assert listed["crawl_workers"]["override_value"] is None


def test_apply_runtime_overrides_keeps_restart_values_pending(db: Session) -> None:
    from webarchiver.settings import get_settings

    baseline = get_settings().crawl_workers
    runtime_settings.set_setting(db, key="crawl_workers", value=baseline + 3)

    assert get_settings().crawl_workers == baseline

    runtime_settings.delete_setting(db, key="crawl_workers")
    assert get_settings().crawl_workers == baseline


def test_restart_override_activates_once_then_remains_pending_until_next_restart(db: Session) -> None:
    from webarchiver.settings import get_settings

    baseline = get_settings().crawl_workers
    runtime_settings.set_setting(db, key="crawl_workers", value=baseline + 2)

    runtime_settings.apply_runtime_overrides(db, activate_restart_required=True)
    assert get_settings().crawl_workers == baseline + 2
    assert {
        item["key"]: item for item in runtime_settings.list_settings(db)["editable"]
    }["crawl_workers"]["pending_value"] is None

    runtime_settings.set_setting(db, key="crawl_workers", value=baseline + 3)
    assert get_settings().crawl_workers == baseline + 2
    assert {
        item["key"]: item for item in runtime_settings.list_settings(db)["editable"]
    }["crawl_workers"]["pending_value"] == baseline + 3

    runtime_settings.delete_setting(db, key="crawl_workers")
    assert get_settings().crawl_workers == baseline + 2
    assert {
        item["key"]: item for item in runtime_settings.list_settings(db)["editable"]
    }["crawl_workers"]["pending_value"] == baseline

    runtime_settings.apply_runtime_overrides(db, activate_restart_required=True)
    assert get_settings().crawl_workers == baseline


def test_next_run_override_updates_process_snapshot(db: Session) -> None:
    from webarchiver.settings import get_settings

    baseline = get_settings().default_request_timeout_seconds
    runtime_settings.set_setting(db, key="default_request_timeout_seconds", value=baseline + 3)
    assert get_settings().default_request_timeout_seconds == baseline + 3
    runtime_settings.delete_setting(db, key="default_request_timeout_seconds")
    assert get_settings().default_request_timeout_seconds == baseline


def _client_with_db(db: Session) -> TestClient:
    from webarchiver.api.deps import db_session

    app = create_app()
    app.dependency_overrides[db_session] = lambda: db
    return TestClient(app)


def test_settings_routes_roundtrip(db: Session) -> None:
    client = _client_with_db(db)

    response = client.get("/api/settings")
    assert response.status_code == 200
    assert any(item["key"] == "crawl_workers" for item in response.json()["editable"])

    response = client.put("/api/settings/crawl_workers", json={"value": 6, "updated_by": "operator"})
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
