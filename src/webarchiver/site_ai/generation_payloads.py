from __future__ import annotations

from pathlib import Path

from webarchiver.db.models import SiteAiPackage
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_paths import site_package_dir


def refusal_package_dir(script_id: int) -> Path:
    path = site_package_dir(script_id)
    (path / "reviews").mkdir(parents=True, exist_ok=True)
    return path


def rewrite_context(
    package: SiteAiPackage,
    *,
    instruction: str | None,
    degraded_plans: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    context = {
        "profile": "site-ai-rewrite-context-v1",
        "previous_package_id": package.id,
        "previous_status": package.status,
        "rewrite_failures": package.rewrite_failures,
        "failure_summary": package.failure_summary_json or {},
        "change_plan": package.change_plan_json or {},
        "raw_html_included": False,
    }
    if degraded_plans:
        context["degraded_plans"] = degraded_plans
    if instruction is not None and instruction.strip():
        context["human_instruction"] = instruction.strip()[:1000]
    return context


def mapping_or_none(value: object) -> dict[str, object] | None:
    return dict(value) if isinstance(value, dict) else None


def mapping_or_empty(value: object) -> dict[str, object]:
    return dict(value) if isinstance(value, dict) else {}


def authored_artifacts(result: dict[str, object]) -> dict[str, object]:
    authored = result.get("authored") if isinstance(result, dict) else None
    if not isinstance(authored, dict) or not authored.get("scripts") or not authored.get("codecs") or not authored.get("router"):
        raise RuntimeError("agent generation result is missing authored scripts/codecs/router")
    return authored


def crawler_supersedes(authored: dict[str, object]) -> dict[str, int]:
    raw = authored.get("supersedes")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for key, value in raw.items():
        label = str(key or "").strip()
        if not label:
            raise SitePackageError("crawler supersedes keys must be non-empty script names, stems, or codec names")
        if isinstance(value, bool):
            raise SitePackageError("crawler supersedes values must be non-negative script ids")
        try:
            script_id = int(value)
        except (TypeError, ValueError) as exc:
            raise SitePackageError("crawler supersedes values must be non-negative script ids") from exc
        if script_id < 0:
            raise SitePackageError("crawler supersedes values must be non-negative script ids")
        out[label] = script_id
    return out
