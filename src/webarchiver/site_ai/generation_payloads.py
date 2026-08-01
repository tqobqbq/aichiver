from __future__ import annotations

import re
from pathlib import Path

from webarchiver.db.models import SiteAiPackage
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_paths import (
    positive_apex_domain_id,
    site_packages_root,
    staging_packages_root,
)
from webarchiver.site_ai.path_safety import path_is_under


SITE_AI_REVIEW_ONLY_DIRNAME = ".site_ai_reviews"
_SAFE_DECISION_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


def refusal_package_dir(apex_domain_id: int, decision_token: str) -> Path:
    """Allocate a review-only refusal path outside production package roots."""

    apex_id = positive_apex_domain_id(apex_domain_id)
    token = str(decision_token or "").strip()
    if not _SAFE_DECISION_TOKEN_RE.fullmatch(token) or token in {".", ".."}:
        raise ValueError("refusal decision token must be a safe path segment")
    scripts_root = staging_packages_root().parent.resolve(strict=False)
    review_root = (scripts_root / SITE_AI_REVIEW_ONLY_DIRNAME).resolve(strict=False)
    if not path_is_under(review_root, scripts_root):
        raise ValueError("refusal review root must remain under the scripts root")
    path = (
        review_root
        / "refusals"
        / str(apex_id)
        / token
    ).resolve(strict=False)
    if path_is_under(path, site_packages_root()):
        raise ValueError("refusal review path must remain outside production packages")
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
    if (
        not isinstance(authored, dict)
        or not authored.get("scripts")
        or not authored.get("codecs")
        or not authored.get("router")
        or authored.get("active_crawl") is None
    ):
        raise RuntimeError(
            "agent generation result is missing authored "
            "scripts/codecs/router/active_crawl"
        )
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
