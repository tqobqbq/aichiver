from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any


def build_route_inventory(app: object) -> list[dict[str, object]]:
    routes = getattr(app, "routes", [])
    items: list[dict[str, object]] = []
    for route in routes:
        path = getattr(route, "path", None)
        methods = sorted(method for method in (getattr(route, "methods", None) or []) if method not in {"HEAD", "OPTIONS"})
        if not isinstance(path, str) or not methods:
            continue
        endpoint = getattr(route, "endpoint", None)
        tags = list(getattr(route, "tags", []) or [])
        items.append(
            {
                "path": path,
                "methods": methods,
                "name": getattr(route, "name", None),
                "endpoint": getattr(endpoint, "__name__", None),
                "tags": tags,
                "readiness": _readiness(tags),
            }
        )
    return sorted(items, key=lambda item: (str(item["path"]), ",".join(item["methods"])))


def route_inventory_markdown(items: Iterable[dict[str, object]]) -> str:
    lines = [
        "# Mounted API Route Inventory",
        "",
        "> Generated from `app.routes`; do not edit route rows by hand.",
        "",
        "| Method | Path | Tags | Readiness | Endpoint |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in items:
        methods = ", ".join(str(method) for method in item.get("methods", []))
        tags = ", ".join(str(tag) for tag in item.get("tags", []))
        lines.append(
            "| "
            + " | ".join(
                [
                    _cell(methods),
                    _cell(item.get("path")),
                    _cell(tags),
                    _cell(item.get("readiness")),
                    _cell(item.get("endpoint")),
                ]
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def write_route_inventory_markdown(app: object, path: str | Path) -> dict[str, object]:
    items = build_route_inventory(app)
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(route_inventory_markdown(items), encoding="utf-8")
    return {"status": "written", "path": str(output_path), "route_count": len(items)}


def _readiness(tags: list[Any]) -> str:
    tag_values = {str(tag) for tag in tags}
    if tag_values & {"readiness", "review-dashboard"}:
        return "operator"
    if tag_values & {"plugin", "human-handoff"}:
        return "experimental"
    if tag_values & {"auth"}:
        return "internal"
    return "stable"


def _cell(value: object) -> str:
    return str(value or "").replace("|", "\\|")
