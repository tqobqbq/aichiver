from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.route_packages.manifest import ensure_default_manifest
from webarchiver.script_runtime.loader import get_script_root


SCRIPT_MODULE_NAME = "crawler.py"


def materialize_script_folder(
    db: Session,
    *,
    script_id: int,
    source_script_path: str,
    apex_domain_id: int,
) -> dict[str, object]:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise LookupError(f"script not found: {script_id}")

    source_path = Path(source_script_path).expanduser().resolve(strict=False)
    if not source_path.exists():
        raise FileNotFoundError(f"generated script source not found: {source_script_path}")

    folder_path = get_script_root() / str(script_id)
    folder_path.mkdir(parents=True, exist_ok=True)
    ensure_default_manifest(folder_path, apex_domain_id=apex_domain_id, folder_id=script_id)

    target_path = folder_path / SCRIPT_MODULE_NAME
    if source_path != target_path.resolve(strict=False):
        target_path.write_text(source_path.read_text(encoding="utf-8"), encoding="utf-8")

    router_path = folder_path / "router.py"
    router_path.write_text(_router_source(), encoding="utf-8")

    script.script_path = str(target_path)
    db.flush()
    return {
        "script_id": script_id,
        "folder_id": script_id,
        "folder_path": str(folder_path),
        "script_path": str(target_path),
        "router_path": str(router_path),
    }


def _router_source() -> str:
    return (
        "from __future__ import annotations\n\n"
        "from pathlib import Path\n\n\n"
        "def route_url(url: str) -> str:\n"
        "    _ = url\n"
        f"    return str(Path(__file__).with_name({SCRIPT_MODULE_NAME!r}))\n"
    )
