from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.generated_workflow import GeneratedScriptWorkflow
from webarchiver.router_admin import get_router_map, relative_script_path
from webarchiver.script_generation import DEFAULT_GENERATED_DIR

router = APIRouter(prefix="/api/generated-scripts", tags=["generated-scripts"])
workflow = GeneratedScriptWorkflow()


@router.post("")
def create_generated_script(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    samples = payload.get("samples") or []
    if not isinstance(samples, list):
        raise HTTPException(status_code=400, detail="samples must be a list")
    trial_urls = payload.get("trial_urls") or []
    if trial_urls and not isinstance(trial_urls, list):
        raise HTTPException(status_code=400, detail="trial_urls must be a list")
    return workflow.create_and_optionally_trial(
        db,
        samples=samples,
        suggested_script_name=str(payload.get("suggested_script_name") or "").strip() or None,
        apex_domain=str(payload.get("apex_domain") or "").strip().lower() or None,
        trial_urls=[str(item) for item in trial_urls] if trial_urls else None,
    )


@router.get("")
def list_generated_scripts() -> dict[str, list[str]]:
    files = sorted(path.name for path in DEFAULT_GENERATED_DIR.glob("*.py"))
    return {"files": files}


@router.get("/{script_name}/preview")
def preview_generated_script(script_name: str) -> dict[str, object]:
    path = DEFAULT_GENERATED_DIR / f"{script_name}.py"
    if not path.exists():
        raise HTTPException(status_code=404, detail="generated script not found")
    router_map = get_router_map()
    rel = relative_script_path(str(path))
    mapped_domains = [domain for domain, target in router_map.items() if target == rel]
    source = path.read_text(encoding="utf-8")
    logic_summary = {
        "thread_bias": "/thread/" in source or "/topic/" in source,
        "article_bias": "/post/" in source or "/article/" in source,
        "tag_bias": "/tag/" in source,
        "archive_bias": "/archive/" in source,
    }
    return {
        "script_name": script_name,
        "script_path": str(path),
        "relative_script_path": rel,
        "mapped_domains": mapped_domains,
        "source": source,
        "logic_summary": logic_summary,
        "review_summary": {
            "mapped_domain_count": len(mapped_domains),
            "has_specialized_bias": any(logic_summary.values()),
            "has_source": True,
        },
    }


@router.get("/{script_name}/diff/{other_script_name}")
def diff_generated_scripts(script_name: str, other_script_name: str) -> dict[str, object]:
    first = DEFAULT_GENERATED_DIR / f"{script_name}.py"
    second = DEFAULT_GENERATED_DIR / f"{other_script_name}.py"
    if not first.exists() or not second.exists():
        raise HTTPException(status_code=404, detail="one or both generated scripts not found")
    first_source = first.read_text(encoding="utf-8")
    second_source = second.read_text(encoding="utf-8")
    return {
        "script_name": script_name,
        "other_script_name": other_script_name,
        "same_source": first_source == second_source,
        "first_size": len(first_source),
        "second_size": len(second_source),
    }
