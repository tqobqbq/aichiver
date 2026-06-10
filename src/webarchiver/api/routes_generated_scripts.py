from __future__ import annotations

from fastapi import APIRouter, HTTPException

from webarchiver.api.runtime import generated_script_file_service

router = APIRouter(prefix="/api/generated-scripts", tags=["generated-scripts"])
file_service = generated_script_file_service


@router.get("")
def list_generated_scripts() -> dict[str, list[str]]:
    return file_service.list_generated_scripts()


@router.get("/{script_name}/preview")
def preview_generated_script(script_name: str) -> dict[str, object]:
    try:
        return file_service.preview_generated_script(script_name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="generated script not found") from exc


@router.get("/{script_name}/diff/{other_script_name}")
def diff_generated_scripts(script_name: str, other_script_name: str) -> dict[str, object]:
    try:
        return file_service.diff_generated_scripts(script_name, other_script_name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="one or both generated scripts not found") from exc
