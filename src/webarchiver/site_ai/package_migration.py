from __future__ import annotations

from pathlib import Path

from webarchiver.site_ai.codec_governance import prepare_codec_template
from webarchiver.site_ai.contracts import CrawlerArtifactManifest, SiteAiPackageManifest
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_crawlers import (
    assert_numbered_bijection,
    numbered_script_paths,
    validate_codec_round_trip_samples,
)
from webarchiver.site_ai.package_io import read_json, remove_retired_shared_artifacts, write_json, write_text
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Template


def migrate_package_to_codec(package_dir: Path, *, captures_by_script: dict[str, list[dict | str]] | None = None) -> dict:
    """Backfill a legacy package by writing one same-number codec per numbered crawler."""
    scripts = numbered_script_paths(package_dir)
    if not scripts:
        raise SitePackageError("cannot migrate package without numbered crawler scripts")
    if captures_by_script is None:
        raise SitePackageError("package migration requires per-crawler historical captures")
    written: list[str] = []
    templates = _induce_migration_templates(scripts, captures_by_script)
    for script in scripts:
        payload = to_codec_html(templates[script.stem])
        codec = script.with_suffix(".codec.html")
        if codec.exists() and codec.read_text(encoding="utf-8") != payload:
            raise SitePackageError(f"refusing to overwrite immutable crawler codec: {codec.name}")
        write_text(codec, payload)
        written.append(str(codec))
    assert_numbered_bijection(package_dir)
    manifest = _backfill_migration_manifest(package_dir, scripts)
    remove_retired_shared_artifacts(package_dir)
    primary = templates[scripts[0].stem]
    schema = dict(primary.meta["record_schema"])
    schema_summary: dict[str, object] = {"record_schema": schema}
    forms = schema.get("oneof_forms")
    if isinstance(forms, dict):
        schema_summary["record_forms"] = sorted(forms)
    else:
        schema_summary.update({
            "record_type": schema["record_type"],
            "required_fields": schema["required_fields"],
        })
    return {
        "package_dir": str(package_dir),
        "extraction_engine": "codec",
        **schema_summary,
        "codec_paths": written,
        "manifest_path": str(package_dir / "manifest.json"),
        "crawler_count": len(manifest.crawlers),
    }


def _induce_migration_templates(scripts: list[Path], captures_by_script: dict[str, list[dict | str]]) -> dict[str, Template]:
    from webarchiver.site_ai.template_tree.induce import induce

    out: dict[str, Template] = {}
    for script in scripts:
        samples = _migration_samples_for_script(script, captures_by_script)
        if len(samples) < 2:
            raise SitePackageError(f"migration requires at least two historical captures for {script.name}")
        induced = induce(samples)
        if not induced:
            raise SitePackageError(f"could not induce codec for {script.name} from historical captures")
        if len(induced) != 1:
            raise SitePackageError(
                f"unified induction returned {len(induced)} templates for {script.name}"
            )
        template = prepare_codec_template(induced[0], apex_hostname=None)
        validate_codec_round_trip_samples(template, samples, label=script.name)
        out[script.stem] = template
    return out


def _migration_samples_for_script(script: Path, captures_by_script: dict[str, list[dict | str]]) -> list[dict | str]:
    for key in (script.name, script.stem, str(script)):
        samples = captures_by_script.get(key)
        if samples is not None:
            return samples
    raise SitePackageError(f"missing historical captures for {script.name}")


def _backfill_migration_manifest(package_dir: Path, scripts: list[Path]) -> SiteAiPackageManifest:
    path = package_dir / "manifest.json"
    payload = read_json(path) if path.is_file() else {}
    existing = _manifest_or_none(payload)
    old_crawlers = _existing_crawlers_by_artifact(payload)
    crawlers: list[CrawlerArtifactManifest] = []
    for index, script in enumerate(scripts):
        old = old_crawlers.get(script.name) or old_crawlers.get(f"{script.stem}.codec.html")
        script_id = old.script_id if old is not None else _migration_script_id(script, payload, primary=(index == 0))
        crawlers.append(
            CrawlerArtifactManifest(
                script_id=script_id,
                script=script.name,
                codec=f"{script.stem}.codec.html",
                supersedes=old.supersedes if old is not None else None,
                active=True,
            )
        )
    if existing is not None:
        manifest = existing.model_copy(
            update={
                "script_id": existing.script_id if existing.script_id is not None else crawlers[0].script_id,
                "crawlers": crawlers,
                "entrypoints": {**existing.entrypoints, "router": existing.entrypoints.get("router", "router.py")},
            }
        )
    else:
        manifest = SiteAiPackageManifest(
            apex_hostname=_migration_apex_hostname(package_dir, payload),
            apex_domain_id=_migration_apex_domain_id(package_dir, payload),
            script_id=crawlers[0].script_id,
            crawlers=crawlers,
            status="approved",
            entrypoints={"router": "router.py"},
        )
    write_json(path, manifest.model_dump(mode="json", exclude_none=True))
    return manifest


def _manifest_or_none(payload: dict[str, object]) -> SiteAiPackageManifest | None:
    if not payload:
        return None
    try:
        return SiteAiPackageManifest.model_validate(payload)
    except Exception:
        return None


def _existing_crawlers_by_artifact(payload: dict[str, object]) -> dict[str, CrawlerArtifactManifest]:
    rows = payload.get("crawlers")
    if not isinstance(rows, list):
        return {}
    out: dict[str, CrawlerArtifactManifest] = {}
    for row in rows:
        try:
            crawler = CrawlerArtifactManifest.model_validate(row)
        except Exception:
            continue
        out[crawler.script] = crawler
        out[crawler.codec] = crawler
    return out


def _migration_script_id(script: Path, payload: dict[str, object], *, primary: bool) -> int:
    if primary:
        try:
            value = int(payload.get("script_id"))
            if value >= 0:
                return value
        except (TypeError, ValueError):
            pass
    try:
        return int(script.stem)
    except ValueError:
        return 0


def _migration_apex_hostname(package_dir: Path, payload: dict[str, object]) -> str:
    for key in ("apex_hostname", "apex"):
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    return package_dir.name or "migrated-package"


def _migration_apex_domain_id(package_dir: Path, payload: dict[str, object]) -> int | None:
    raw = payload.get("apex_domain_id")
    try:
        parsed = int(raw)
        if parsed > 0:
            return parsed
    except (TypeError, ValueError):
        pass
    try:
        parsed = int(package_dir.name)
        return parsed if parsed > 0 else None
    except ValueError:
        return None


__all__ = ["migrate_package_to_codec"]
