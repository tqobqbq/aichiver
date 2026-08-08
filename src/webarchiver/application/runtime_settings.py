"""Validated, process-aware runtime setting overlays for the operator console."""

from __future__ import annotations

import time
from dataclasses import dataclass
from math import isfinite
from threading import Lock
from typing import Any

from sqlalchemy.orm import Session

from webarchiver.db.models import RuntimeSetting
from webarchiver.settings import Settings, get_settings
from webarchiver.time import unix_seconds


@dataclass(frozen=True)
class SettingSpec:
    key: str
    value_type: type
    description: str
    category: str
    apply_mode: str
    minimum: float | None = None
    maximum: float | None = None
    restart_targets: tuple[str, ...] = ()
    exclusive_minimum: bool = False

    def validate(self, value: object) -> Any:
        if self.value_type is bool:
            if not isinstance(value, bool):
                raise ValueError(f"{self.key} must be a boolean")
            return value
        if self.value_type is int:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{self.key} must be an integer")
        elif self.value_type is float:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{self.key} must be a number")
            try:
                value = float(value)
            except OverflowError as exc:
                raise ValueError(f"{self.key} must be finite") from exc
            if not isfinite(value):
                raise ValueError(f"{self.key} must be finite")
        else:  # pragma: no cover - specs only use bool/int/float
            raise ValueError(f"{self.key} has an unsupported type")
        if self.minimum is not None:
            if self.exclusive_minimum and value <= self.minimum:
                raise ValueError(f"{self.key} must be > {self.minimum}")
            if not self.exclusive_minimum and value < self.minimum:
                raise ValueError(f"{self.key} must be >= {self.minimum}")
        if self.maximum is not None and value > self.maximum:
            raise ValueError(f"{self.key} must be <= {self.maximum}")
        return value


# Safe operational knobs only: nothing here changes storage layout, identity,
# schema, or security posture. Bounds keep a typo from stalling the crawler.
SETTING_SPECS: dict[str, SettingSpec] = {
    spec.key: spec
    for spec in (
        SettingSpec("crawl_workers", int, "Concurrent crawl workers per sweep round", "Concurrency", "restart-required", 1, 64, ("crawl pool",)),
        SettingSpec("plan_workers", int, "Concurrent crawl-plan workers", "Concurrency", "restart-required", 0, 32, ("plan pool",)),
        SettingSpec("sweep_min_round_interval_seconds", float, "Minimum delay between sweep rounds", "Scheduling", "restart-required", 0, 86400, ("sweep runner",)),
        SettingSpec("default_request_timeout_seconds", float, "HTTP fetch timeout", "Fetching", "next-run", 1, 600),
        SettingSpec("default_playwright_timeout_seconds", float, "Browser fetch timeout", "Fetching", "next-run", 1, 600),
        SettingSpec("max_link_candidates_per_page", int, "Maximum discovered links admitted from one page", "Frontier", "next-run", 1, 10_000),
        SettingSpec("frontier_model_save_every_updates", int, "Frontier model checkpoint interval", "Frontier", "next-run", 1, 100_000),
        SettingSpec("escalation_enabled", bool, "Enable the fetch-escalation pipeline", "Escalation", "next-run"),
        SettingSpec("escalation_max_tiers", int, "Maximum escalation tier", "Escalation", "next-run", 1, 8),
        SettingSpec("proxy_pool_enabled", bool, "Route escalated fetches through the proxy pool", "Escalation", "next-run"),
        SettingSpec("proxy_cooldown_seconds", float, "Cooldown after a proxy failure", "Escalation", "next-run", 0, 86400),
        SettingSpec(
            "site_ai_validation_wall_seconds",
            float,
            "Validation invocation wall time",
            "Site AI limits",
            "next-run",
            minimum=0,
            exclusive_minimum=True,
        ),
        SettingSpec("site_ai_validation_memory_bytes", int, "Validation process-tree memory", "Site AI limits", "next-run", 1),
        SettingSpec("site_ai_validation_pids", int, "Validation process-tree PID count", "Site AI limits", "next-run", 1),
        SettingSpec("site_ai_validation_scratch_bytes", int, "Validation scratch capacity", "Site AI limits", "next-run", 1),
        SettingSpec("site_ai_validation_result_bytes", int, "Validation result capacity", "Site AI limits", "next-run", 1),
        SettingSpec("site_ai_validation_log_bytes", int, "Validation log capacity", "Site AI limits", "next-run", 1),
        SettingSpec("site_ai_validation_rpc_bytes", int, "Validation broker/helper transfer budget", "Site AI limits", "next-run", 1),
        SettingSpec(
            "site_ai_runtime_wall_seconds",
            float,
            "Runtime invocation wall time",
            "Site AI limits",
            "next-run",
            minimum=0,
            exclusive_minimum=True,
        ),
        SettingSpec("site_ai_runtime_memory_bytes", int, "Runtime process-tree memory", "Site AI limits", "next-run", 1),
        SettingSpec("site_ai_runtime_pids", int, "Runtime process-tree PID count", "Site AI limits", "next-run", 1),
        SettingSpec("site_ai_runtime_scratch_bytes", int, "Runtime scratch capacity", "Site AI limits", "next-run", 1),
        SettingSpec("site_ai_runtime_result_bytes", int, "Runtime result capacity", "Site AI limits", "next-run", 1),
        SettingSpec("site_ai_runtime_log_bytes", int, "Runtime log capacity", "Site AI limits", "next-run", 1),
        SettingSpec("site_ai_runtime_rpc_bytes", int, "Runtime broker/helper transfer budget", "Site AI limits", "next-run", 1),
    )
}

# Shown in the console for context, never editable, secrets masked.
SENSITIVE_KEYS: tuple[str, ...] = (
    "database_url",
    "site_ai_data_database_url",
    "site_ai_backend_control_database_url",
    "secret_key",
    "credential_encryption_key",
    "flaresolverr_endpoint",
    "twocaptcha_api_key",
    "capsolver_api_key",
)

READ_ONLY_KEYS: tuple[str, ...] = (
    "host",
    "port",
    "scripts_root",
    "local_artifact_root",
    "local_artifact_packfile_max_bytes",
    "multipart_boundary",
)

_CACHE_TTL_SECONDS = 5.0
_cache_lock = Lock()
_cache_value: dict[str, Any] | None = None
_cache_at: float = 0.0


def clear_overlay_cache() -> None:
    global _cache_value, _cache_at
    with _cache_lock:
        _cache_value = None
        _cache_at = 0.0


def restore_environment_baseline() -> None:
    """Undo any applied overrides on the ``Settings`` singleton (test teardown)."""
    with _baseline_lock:
        baselines = _baseline_value
    if not baselines:
        return
    settings = get_settings()
    for key, baseline in baselines.items():
        if getattr(settings, key) != baseline:
            setattr(settings, key, baseline)
    with _restart_active_lock:
        global _restart_active_value
        _restart_active_value = {
            key: value
            for key, value in baselines.items()
            if SETTING_SPECS[key].apply_mode == "restart-required"
        }


def _overrides(db: Session) -> dict[str, Any]:
    rows = db.query(RuntimeSetting).all()
    overrides: dict[str, Any] = {}
    for row in rows:
        spec = SETTING_SPECS.get(row.key)
        if spec is None:
            continue
        payload = row.value_json if isinstance(row.value_json, dict) else {}
        if "value" not in payload:
            continue
        try:
            overrides[row.key] = spec.validate(payload["value"])
        except ValueError:
            continue
    return overrides


def cached_overrides(db: Session) -> dict[str, Any]:
    global _cache_value, _cache_at
    now = time.monotonic()
    with _cache_lock:
        if _cache_value is not None and now - _cache_at < _CACHE_TTL_SECONDS:
            return _cache_value
    fresh = _overrides(db)
    with _cache_lock:
        _cache_value = fresh
        _cache_at = time.monotonic()
    return fresh


def overlay_value(db: Session, key: str) -> Any:
    """Value used at the next operation boundary in this process."""
    if key not in SETTING_SPECS:
        raise KeyError(key)
    overrides = cached_overrides(db)
    if SETTING_SPECS[key].apply_mode == "restart-required":
        return _active_restart_values()[key]
    return overrides.get(key, _baselines().get(key, getattr(get_settings(), key)))


_baseline_lock = Lock()
_baseline_value: dict[str, Any] | None = None
_restart_active_lock = Lock()
_restart_active_value: dict[str, Any] | None = None


def _baselines() -> dict[str, Any]:
    """Environment-derived values of all whitelisted keys, captured once.

    ``apply_runtime_overrides`` mutates the cached ``Settings`` instance, so the
    pristine environment baseline must be recorded before the first apply.
    """
    global _baseline_value
    with _baseline_lock:
        if _baseline_value is None:
            settings = get_settings()
            _baseline_value = {key: getattr(settings, key) for key in SETTING_SPECS}
        return _baseline_value


def _active_restart_values() -> dict[str, Any]:
    global _restart_active_value
    with _restart_active_lock:
        if _restart_active_value is None:
            baselines = _baselines()
            _restart_active_value = {
                key: baselines[key]
                for key, spec in SETTING_SPECS.items()
                if spec.apply_mode == "restart-required"
            }
        return dict(_restart_active_value)


def apply_runtime_overrides(
    db: Session,
    *,
    activate_restart_required: bool = False,
) -> None:
    """Push DB overrides onto the process-wide ``Settings`` singleton.

    Next-run values refresh at operation boundaries. Restart-required values are
    frozen in this process unless the composition root explicitly activates them
    during startup, before it constructs pools and runners.
    """
    overrides = cached_overrides(db)
    baselines = _baselines()
    settings = get_settings()
    if activate_restart_required:
        restart_values = {
            key: overrides.get(key, baselines[key])
            for key, spec in SETTING_SPECS.items()
            if spec.apply_mode == "restart-required"
        }
        with _restart_active_lock:
            global _restart_active_value
            _restart_active_value = restart_values
    else:
        restart_values = _active_restart_values()
    for key, baseline in baselines.items():
        spec = SETTING_SPECS[key]
        desired = restart_values[key] if spec.apply_mode == "restart-required" else overrides.get(key, baseline)
        if getattr(settings, key) != desired:
            setattr(settings, key, desired)


def _masked(value: str | None) -> str | None:
    if value is None:
        return None
    if not value:
        return ""
    if "://" in value:
        # Mask credentials inside URLs but keep host/db visible.
        scheme, _, rest = value.partition("://")
        if "@" in rest:
            _credentials, _, host_part = rest.rpartition("@")
            return f"{scheme}://***@{host_part}"
        return value
    return "***configured***"


def list_settings(db: Session, settings: Settings | None = None) -> dict[str, object]:
    settings = settings or get_settings()
    overrides = _overrides(db)
    baselines = _baselines()
    rows = {row.key: row for row in db.query(RuntimeSetting).all()}
    editable = []
    for key in sorted(SETTING_SPECS):
        spec = SETTING_SPECS[key]
        default = baselines.get(key, getattr(settings, key))
        override = overrides.get(key)
        active = getattr(settings, key)
        after_restart = override if override is not None else default
        pending = after_restart if spec.apply_mode == "restart-required" and after_restart != active else None
        row = rows.get(key)
        editable.append(
            {
                "key": key,
                "type": spec.value_type.__name__,
                "description": spec.description,
                "category": spec.category,
                "apply_mode": spec.apply_mode,
                "minimum": spec.minimum,
                "maximum": spec.maximum,
                "default_value": default,
                "override_value": override,
                "active_value": active,
                "pending_value": pending,
                "restart_targets": list(spec.restart_targets),
                "updated_at": unix_seconds(row.updated_at) if row is not None else None,
                "updated_by": row.updated_by if row is not None else None,
            }
        )
    read_only = [
        {
            "key": key,
            "value": _masked(getattr(settings, key)) if key in SENSITIVE_KEYS else getattr(settings, key),
            "configured": bool(getattr(settings, key)),
            "apply_mode": "restart-required",
        }
        for key in (*READ_ONLY_KEYS, *SENSITIVE_KEYS)
    ]
    return {"editable": editable, "read_only": read_only}


def set_setting(db: Session, *, key: str, value: object, updated_by: str | None = None) -> dict[str, object]:
    spec = SETTING_SPECS.get(key)
    if spec is None:
        raise KeyError(key)
    validated = spec.validate(value)
    row = db.query(RuntimeSetting).filter(RuntimeSetting.key == key).one_or_none()
    if row is None:
        row = RuntimeSetting(key=key, value_json={"value": validated}, updated_by=updated_by)
        db.add(row)
    else:
        row.value_json = {"value": validated}
        row.updated_by = updated_by
    db.commit()
    clear_overlay_cache()
    apply_runtime_overrides(db)
    listed = {item["key"]: item for item in list_settings(db)["editable"]}
    return listed[key]


def delete_setting(db: Session, *, key: str) -> bool:
    if key not in SETTING_SPECS:
        raise KeyError(key)
    row = db.query(RuntimeSetting).filter(RuntimeSetting.key == key).one_or_none()
    if row is None:
        return False
    db.delete(row)
    db.commit()
    clear_overlay_cache()
    apply_runtime_overrides(db)
    return True
