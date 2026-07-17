from __future__ import annotations

import importlib.util
import sys
import threading
from collections import OrderedDict
from pathlib import Path
from types import ModuleType
from typing import Any

from webarchiver.paths import DEFAULT_SCRIPTS_ROOT
from webarchiver.settings import get_settings

SCRIPT_ROOT = DEFAULT_SCRIPTS_ROOT
# LRU over a filesystem version fingerprint. Device/inode and ctime make an
# atomic same-size replacement visible even if a deployment preserves mtime;
# old execution frames keep their module reference while the next load gets a
# new module. 10^5–10^6 registered packages still load only on demand.
_CACHE_LOCK = threading.RLock()
_MODULE_CACHE: OrderedDict[tuple[str, int, int, int, int, int], ModuleType] = OrderedDict()
_KNOWN_HOOKS = (
    "run",
    "simulate_schema",
    "apply_schema",
    "capture_url",
    "analyze_html",
    "render_view",
    "render_capture",
    "render",
    "render_url",
    "get_record_by_url",
    "discover_urls",
    "receive_url",
    "route_url",
)
_CRAWLER_REQUIRED_HOOKS = (
    "simulate_schema",
    "apply_schema",
    "capture_url",
    "analyze_html",
    "render_capture",
)
_SCHEMA_HOOKS = ("simulate_schema", "apply_schema")
_CAPTURE_HOOKS = ("capture_url", "analyze_html")
_RENDER_HOOKS = ("render_capture", "render_view", "render", "render_url", "get_record_by_url")
_DISCOVERY_HOOKS = ("discover_urls", "receive_url")
_ROUTER_HOOKS = ("route_url",)


class ScriptNotFoundError(RuntimeError):
    pass


def get_script_root() -> Path:
    return Path(get_settings().scripts_root).expanduser().resolve(strict=False)


def load_script_module(script_path: str) -> ModuleType:
    path = Path(script_path).expanduser().resolve(strict=False)
    if not path.exists():
        raise ScriptNotFoundError(f"Script not found: {script_path}")
    stat = path.stat()
    key = (
        str(path),
        int(stat.st_dev),
        int(stat.st_ino),
        int(stat.st_mtime_ns),
        int(stat.st_ctime_ns),
        int(stat.st_size),
    )
    with _CACHE_LOCK:
        cached = _MODULE_CACHE.get(key)
        if cached is not None:
            _MODULE_CACHE.move_to_end(key)
            return cached
    module_name = f"webarchiver_script_{path.stem}_{abs(hash(key))}"
    module = _load_source_module(module_name, path)
    with _CACHE_LOCK:
        cached = _MODULE_CACHE.get(key)
        if cached is not None:
            _MODULE_CACHE.move_to_end(key)
            sys.modules.pop(module_name, None)
            return cached
        _MODULE_CACHE[key] = module
        _MODULE_CACHE.move_to_end(key)
        _evict_over_capacity()
    return module


def _evict_over_capacity() -> None:
    """Drop least-recently-used modules past the configured bound (caller holds the lock)."""
    capacity = int(get_settings().script_module_cache_entries)
    while len(_MODULE_CACHE) > capacity:
        _evicted_key, evicted = _MODULE_CACHE.popitem(last=False)
        sys.modules.pop(getattr(evicted, "__name__", ""), None)


def _load_source_module(module_name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None:
        raise ScriptNotFoundError(f"Could not load script: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        code = compile(path.read_text(encoding="utf-8"), str(path), "exec")
        exec(code, module.__dict__)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    module.__webarchiver_contract_report__ = build_script_contract_report(module, path=path)
    return module


def clear_script_module_cache() -> None:
    with _CACHE_LOCK:
        for module in _MODULE_CACHE.values():
            sys.modules.pop(getattr(module, "__name__", ""), None)
        _MODULE_CACHE.clear()


def build_script_contract_report(module: ModuleType, *, path: Path | None = None) -> dict[str, object]:
    hooks = {name: callable(getattr(module, name, None)) for name in _KNOWN_HOOKS}
    callable_hooks = [name for name, present in hooks.items() if present]
    contract_kind = _classify_contract(hooks)
    required_hooks = list(_required_hooks(contract_kind))
    missing_required_hooks = [name for name in required_hooks if not hooks.get(name)]
    capability_policy = _extract_capability_policy(module)
    capability_report, capability_issues = _capability_policy_report(capability_policy)
    script_tables = _extract_script_tables(module)
    entrypoints = _group_entrypoints(hooks)
    render = _render_report(hooks)
    ddl = _ddl_report(hooks, script_tables)
    transport = _transport_report(module)
    issues: list[str] = []
    if not callable_hooks:
        issues.append("no known WebArchiver hooks are callable")
    if missing_required_hooks:
        issues.append(f"missing required {contract_kind} hooks: {', '.join(missing_required_hooks)}")
    issues.extend(capability_issues)
    return {
        "profile": "webarchiver-script-contract-report-v1",
        "status": "valid" if not issues else "invalid",
        "contract_kind": contract_kind,
        "path": str(path) if path is not None else None,
        "hooks": hooks,
        "callable_hooks": callable_hooks,
        "required_hooks": required_hooks,
        "missing_required_hooks": missing_required_hooks,
        "entrypoints": entrypoints,
        "capabilities": capability_report,
        "capability_policy_present": capability_policy is not None,
        "requested_capabilities": list(capability_report["requested"]),
        "transport": transport,
        "ddl": ddl,
        "render": render,
        "issues": issues,
    }


def _extract_capability_policy(module: ModuleType) -> dict[str, Any] | None:
    policy = getattr(module, "capability_policy", None)
    if policy is None and hasattr(module, "_SCRIPT"):
        policy = getattr(module._SCRIPT, "capability_policy", None)
    return policy if isinstance(policy, dict) else None


def _classify_contract(hooks: dict[str, bool]) -> str:
    crawler_hook_present = any(hooks.get(name) for name in _CRAWLER_REQUIRED_HOOKS)
    if hooks.get("route_url") and not crawler_hook_present:
        return "route_package_router"
    if crawler_hook_present:
        return "crawler_script"
    return "unknown"


def _required_hooks(contract_kind: str) -> tuple[str, ...]:
    if contract_kind == "route_package_router":
        return _ROUTER_HOOKS
    if contract_kind == "crawler_script":
        return _CRAWLER_REQUIRED_HOOKS
    return ()


def _group_entrypoints(hooks: dict[str, bool]) -> dict[str, dict[str, bool]]:
    return {
        "schema": _select_hooks(hooks, _SCHEMA_HOOKS),
        "capture": _select_hooks(hooks, _CAPTURE_HOOKS),
        "render": _select_hooks(hooks, _RENDER_HOOKS),
        "discovery": _select_hooks(hooks, _DISCOVERY_HOOKS),
        "router": _select_hooks(hooks, _ROUTER_HOOKS),
    }


def _select_hooks(hooks: dict[str, bool], names: tuple[str, ...]) -> dict[str, bool]:
    return {name: hooks[name] for name in names}


def _capability_policy_report(policy: dict[str, Any] | None) -> tuple[dict[str, object], list[str]]:
    if policy is None:
        return {
            "policy_present": False,
            "policy_status": None,
            "requested": [],
            "runtime_mode": None,
            "runtime_decision": None,
            "failures": [],
        }, []

    requested = policy.get("requested_capabilities")
    failures = list(policy.get("failures") or []) if isinstance(policy.get("failures"), list) else []
    issues: list[str] = []
    if not isinstance(requested, list) or not all(isinstance(item, str) and item for item in requested):
        issues.append("capability_policy.requested_capabilities must be a list of non-empty strings")
        requested_values: list[str] = []
    else:
        requested_values = list(requested)
    return {
        "policy_present": True,
        "policy_status": policy.get("status"),
        "requested": requested_values,
        "runtime_mode": policy.get("runtime_mode"),
        "runtime_decision": policy.get("runtime_capability_decision"),
        "failures": failures,
    }, issues


def _extract_script_tables(module: ModuleType) -> list[str]:
    tables = _extract_script_attribute(module, "script_tables")
    if not isinstance(tables, (list, tuple)):
        return []
    return [table for table in tables if isinstance(table, str) and table]


def _extract_script_attribute(module: ModuleType, name: str) -> object:
    value = getattr(module, name, None)
    if value is None and hasattr(module, "_SCRIPT"):
        value = getattr(module._SCRIPT, name, None)
    return value


def _ddl_report(hooks: dict[str, bool], script_tables: list[str]) -> dict[str, object]:
    return {
        "declared_tables": script_tables,
        "simulate_schema_hook": hooks["simulate_schema"],
        "apply_schema_hook": hooks["apply_schema"],
        "intent": "review_gated_custom_schema" if script_tables else "none_declared",
    }


def _render_report(hooks: dict[str, bool]) -> dict[str, object]:
    available = [name for name in _RENDER_HOOKS if hooks[name]]
    primary = "render_capture" if hooks["render_capture"] else "render_view" if hooks["render_view"] else available[0] if available else None
    return {
        "primary_hook": primary,
        "available_hooks": available,
        "storage_backed_required": primary in {"render_capture", "render_view"},
    }


def _transport_report(module: ModuleType) -> dict[str, object]:
    script = getattr(module, "_SCRIPT", None)
    transport = getattr(script, "capture_transport", None) if script is not None else None
    script_type = type(script) if script is not None else None
    return {
        "capture_transport_present": callable(transport),
        "script_class": f"{script_type.__module__}.{script_type.__qualname__}" if script_type is not None else None,
    }
