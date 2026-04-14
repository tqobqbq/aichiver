from __future__ import annotations

from pathlib import Path


def render_router_source(domain_script_map: dict[str, str]) -> str:
    lines = [
        "from __future__ import annotations",
        "",
        "from pathlib import Path",
        "from urllib.parse import urlparse",
        "",
        "SCRIPT_ROOT = Path(__file__).resolve().parent",
        "",
        "DOMAIN_SCRIPT_MAP = {",
    ]
    for domain, relative_path in sorted(domain_script_map.items()):
        lines.append(f"    {domain!r}: {relative_path!r},")
    lines.extend(
        [
            "}",
            "",
            "DEFAULT_SCRIPT_MAP = {",
            "    'requests': 'domain/requests_baseline.py',",
            "    'playwright': 'domain/playwright_baseline.py',",
            "}",
            "",
            "def route_url(url: str) -> str | None:",
            "    host = (urlparse(url).hostname or '').lower()",
            "    if not host:",
            "        return None",
            "    parts = host.split('.')",
            "    apex = '.'.join(parts[-2:]) if len(parts) >= 2 else host",
            "    relative = DOMAIN_SCRIPT_MAP.get(apex)",
            "    if relative:",
            "        return str((SCRIPT_ROOT / relative).resolve())",
            "    return str((SCRIPT_ROOT / DEFAULT_SCRIPT_MAP['requests']).resolve())",
            "",
        ]
    )
    return "\n".join(lines)


def export_router_file(router_path: Path, domain_script_map: dict[str, str]) -> None:
    router_path.write_text(render_router_source(domain_script_map), encoding='utf-8')
