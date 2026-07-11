from __future__ import annotations

from pathlib import Path

from webarchiver.script_runtime.helpers import load_script_review_metadata
from webarchiver.script_runtime.loader import build_script_contract_report, load_script_module


def build_script_doctor_report(script_path: str) -> dict[str, object]:
    path = Path(script_path).expanduser().resolve(strict=False)
    checks = {"path_exists": path.is_file()}
    if not checks["path_exists"]:
        return {
            "profile": "webarchiver-script-doctor-v1",
            "status": "invalid",
            "script_path": str(path),
            "checks": checks,
            "metadata": {},
            "contract": None,
            "issues": ["script file does not exist"],
        }

    metadata = load_script_review_metadata(str(path))
    try:
        module = load_script_module(str(path))
    except Exception as exc:  # noqa: BLE001 - operator-facing diagnostic.
        checks["imports"] = False
        return {
            "profile": "webarchiver-script-doctor-v1",
            "status": "invalid",
            "script_path": str(path),
            "checks": checks,
            "metadata": metadata,
            "contract": None,
            "issues": [f"script import failed: {type(exc).__name__}: {str(exc)[:300]}"],
        }

    contract = getattr(module, "__webarchiver_contract_report__", build_script_contract_report(module, path=path))
    checks.update(
        {
            "imports": True,
            "known_hooks_present": bool(contract.get("callable_hooks")),
            "capture_url_present": bool(contract.get("hooks", {}).get("capture_url")),
            "render_view_present": bool(contract.get("hooks", {}).get("render_view")),
            "render_capture_present": bool(contract.get("hooks", {}).get("render_capture")),
            "capability_policy_present": bool(contract.get("capability_policy_present")),
            "extraction_schema_present": "extraction_schema" in metadata,
        }
    )
    issues = list(contract.get("issues") or [])
    return {
        "profile": "webarchiver-script-doctor-v1",
        "status": "valid" if not issues and checks["known_hooks_present"] else "invalid",
        "script_path": str(path),
        "checks": checks,
        "metadata": metadata,
        "contract": contract,
        "issues": issues,
    }
