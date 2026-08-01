from __future__ import annotations

import copy
from pathlib import Path

from webarchiver.site_ai import codec_source_cache
from webarchiver.site_ai.codec_governance_validation import prepare_codec_template
from webarchiver.site_ai.contracts import TemplateContract
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.template_tree.plan import Plan, compile_codec_html


def load_template_contract(package_dir: Path, *, script_path: str | Path) -> TemplateContract:
    plan = load_codec(package_dir, script_path=script_path)
    template = copy.deepcopy(plan.template)
    prepared = prepare_codec_template(
        template,
        apex_hostname=str(template.meta.get("apex_hostname") or "").strip() or None,
    )
    return TemplateContract.from_template(prepared)


def load_codec(package_dir: Path, *, script_path: str | Path) -> Plan:
    """Load and compile the routed crawler's codec artifact as a content-hash Plan."""
    src = codec_source(package_dir, script_path=script_path)
    return compile_codec_html(codec_source_cache.read_text_cached(src))


def clear_codec_source_cache() -> None:
    codec_source_cache.clear()


def codec_source_cache_info() -> dict[str, object]:
    return codec_source_cache.info()


def codec_source(package_dir: Path, *, script_path: str | Path) -> Path:
    package_dir = package_dir.expanduser().resolve(strict=False)
    codec = package_dir / codec_relative_for_script(script_relative_to_package(package_dir, script_path))
    if codec.is_file():
        return codec
    raise SitePackageError(f"crawler codec not found: {codec}")


def script_relative_to_package(package_dir: Path, script_path: str | Path) -> Path:
    raw = Path(script_path).expanduser()
    path = raw.resolve(strict=False) if raw.is_absolute() else (package_dir / raw).resolve(strict=False)
    try:
        return path.relative_to(package_dir)
    except ValueError as exc:
        raise SitePackageError(f"crawler script path escapes package root: {script_path}") from exc


def codec_relative_for_script(script_relative: str | Path) -> Path:
    rel = Path(script_relative)
    if rel.suffix != ".py" or not rel.stem.isdigit():
        raise SitePackageError(f"crawler script must be numbered N.py: {script_relative}")
    return rel.with_name(f"{rel.stem}.codec.html")


__all__ = [
    "clear_codec_source_cache",
    "codec_relative_for_script",
    "codec_source",
    "codec_source_cache_info",
    "load_codec",
    "load_template_contract",
    "script_relative_to_package",
]
