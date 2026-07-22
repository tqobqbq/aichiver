from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.site_ai.contracts import CrawlerArtifactManifest, SiteAiPackageManifest
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_lineage import artifact_stem, load_package_manifest
from webarchiver.site_ai.round_trip_evidence import round_trip_difference
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.plan import Plan


def manifest_crawler_for_script(
    package_dir: str | Path,
    script_path: str | Path,
    *,
    manifest: SiteAiPackageManifest | None = None,
    require_active: bool = True,
) -> CrawlerArtifactManifest:
    """Resolve a routed path to exactly one manifest-declared crawler."""
    root = Path(package_dir).expanduser().resolve(strict=False)
    routed = Path(script_path).expanduser()
    routed = routed.resolve(strict=False) if routed.is_absolute() else (root / routed).resolve(strict=False)
    try:
        routed.relative_to(root)
    except ValueError as exc:
        raise SitePackageError("routed crawler escapes package root") from exc
    package_manifest = manifest or load_package_manifest(root)
    matches: list[CrawlerArtifactManifest] = []
    for crawler in package_manifest.crawlers:
        declared = (root / crawler.script).resolve(strict=False)
        try:
            declared.relative_to(root)
        except ValueError as exc:
            raise SitePackageError("manifest crawler escapes package root") from exc
        if declared == routed:
            matches.append(crawler)
    if len(matches) != 1:
        raise SitePackageError("routed script is not exactly one manifest crawler")
    crawler = matches[0]
    if require_active and not crawler.active:
        raise SitePackageError("routed manifest crawler is inactive")
    return crawler


def registered_crawler_for_manifest(
    db: Session,
    *,
    package_dir: str | Path,
    crawler: CrawlerArtifactManifest,
) -> CrawlerScript:
    """Bind a manifest crawler identity to its registered row and exact package path."""
    row = db.query(CrawlerScript).filter(CrawlerScript.id == crawler.script_id).one_or_none()
    if row is None:
        raise SitePackageError(f"manifest crawler {crawler.script_id} is not registered")
    root = Path(package_dir).expanduser().resolve(strict=False)
    declared = (root / crawler.script).resolve(strict=False)
    registered = Path(row.script_path).expanduser().resolve(strict=False)
    if registered != declared:
        raise SitePackageError(
            f"manifest crawler {crawler.script_id} path does not match its registered script path"
        )
    return row


def authored_codec_sources(script_sources: list[Path], codecs: list[str]) -> dict[str, Path]:
    script_stems = {source.stem for source in script_sources}
    out: dict[str, Path] = {}
    for codec in codecs:
        path = Path(codec).expanduser().resolve(strict=False)
        if not path.is_file():
            raise FileNotFoundError(f"authored codec not found: {codec}")
        name = path.name
        if not name.endswith(".codec.html") or not name[:-len(".codec.html")].isdigit():
            raise SitePackageError(f"crawler codec must be numbered N.codec.html: {codec}")
        stem = name[:-len(".codec.html")]
        if stem not in script_stems:
            raise SitePackageError(f"authored codec has no matching numbered script: {name}")
        if stem in out:
            raise SitePackageError(f"duplicate authored codec for crawler {stem}: {codec}")
        out[stem] = path
    missing = sorted(script_stems - set(out))
    if missing:
        raise SitePackageError(f"missing authored codec for numbered crawler(s): {missing}")
    return out


def normalize_crawler_supersedes(script_sources: list[Path], mapping: dict[str, int]) -> dict[str, int]:
    if not mapping:
        return {}
    stems = {source.stem for source in script_sources}
    out: dict[str, int] = {}
    unknown: list[str] = []
    for raw_key, raw_value in mapping.items():
        stem = artifact_stem(str(raw_key or "").strip())
        if stem not in stems:
            unknown.append(str(raw_key))
            continue
        if isinstance(raw_value, bool):
            raise SitePackageError("crawler supersedes values must be non-negative script ids")
        try:
            script_id = int(raw_value)
        except (TypeError, ValueError) as exc:
            raise SitePackageError("crawler supersedes values must be non-negative script ids") from exc
        if script_id < 0:
            raise SitePackageError("crawler supersedes values must be non-negative script ids")
        previous = out.get(stem)
        if previous is not None and previous != script_id:
            raise SitePackageError(f"conflicting supersedes declarations for crawler {stem}")
        out[stem] = script_id
    if unknown:
        raise SitePackageError(f"crawler supersedes references unknown authored crawler(s): {sorted(unknown)}")
    return out


def numbered_script_paths(package_dir: Path) -> list[Path]:
    return sorted(p for p in package_dir.glob("*.py") if p.stem.isdigit())


def numbered_codec_paths(package_dir: Path) -> list[Path]:
    return sorted(p for p in package_dir.glob("*.codec.html") if p.name[:-len(".codec.html")].isdigit())


def assert_numbered_bijection(package_dir: Path) -> None:
    scripts = {p.stem for p in numbered_script_paths(package_dir)}
    codecs = {p.name[:-len(".codec.html")] for p in numbered_codec_paths(package_dir)}
    missing_codecs = sorted(scripts - codecs)
    orphan_codecs = sorted(codecs - scripts)
    if missing_codecs or orphan_codecs:
        raise SitePackageError(
            "numbered crawler scripts and codecs must be one-to-one"
            f" (missing_codecs={missing_codecs}, orphan_codecs={orphan_codecs})"
        )


def samples_for_codec(codec_rel: Path, samples_by_codec: dict[str, list[dict | str]] | None) -> list[dict | str]:
    if not samples_by_codec:
        return []
    for key in (codec_rel.name, artifact_stem(codec_rel.name), codec_rel.stem, str(codec_rel)):
        samples = samples_by_codec.get(key)
        if samples is not None:
            return samples
    return []


def validate_codec_round_trip_samples(template: Template | Plan, samples: list[dict | str], *, label: str) -> None:
    for index, sample in enumerate(samples):
        observation, error = _observe_codec_round_trip_sample(template, sample, index=index)
        if error is not None:
            raise error
        status = observation["status"]
        if status == "empty":
            raise SitePackageError(f"round-trip sample {index} for {label} is empty")
        if status != "ok":
            raise SitePackageError(f"codec round-trip sample {index} for {label} failed status {status}")
        if observation["round_trip_equal"] is not True:
            raise SitePackageError(f"codec round-trip sample {index} for {label} did not reconstruct masked byte-exact")
        if observation.get("failure_reason") == "unexplained_residual":
            raise SitePackageError(
                f"codec round-trip sample {index} for {label} contains unexplained residual; "
                "declare the changing region as semantic data or an explicit ignored/volatile scope"
            )


def observe_codec_round_trip_samples(
    template: Template | Plan,
    samples: list[dict | str],
) -> list[dict[str, object]]:
    """Return full per-sample round-trip evidence without failing fast."""
    return [
        _observe_codec_round_trip_sample(template, sample, index=index)[0]
        for index, sample in enumerate(samples)
    ]


def _observe_codec_round_trip_sample(
    template: Template | Plan,
    sample: dict | str,
    *,
    index: int,
) -> tuple[dict[str, object], Exception | None]:
    from webarchiver.site_ai.drift_hints import drift_hint
    from webarchiver.site_ai.template_tree import assert_extract, render
    from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal

    url = ""
    capture_id: int | None = None
    drift: list[dict[str, object]] = []
    stage = "sample"
    try:
        if isinstance(sample, dict):
            url = str(sample.get("url") or "")
            raw_capture_id = sample.get("capture_id")
            if isinstance(raw_capture_id, int) and not isinstance(raw_capture_id, bool):
                capture_id = raw_capture_id
        html = sample_html(sample)
        if not html.strip():
            return _round_trip_observation(
                index, url, "empty", None, drift, "", capture_id=capture_id
            ), None
        stage = "assert"
        result = assert_extract(template, html)
        stage = "drift"
        drift = [item.to_json() for item in result.drift]
        _add_observed_anchor_variants(html, drift)
        hint = drift_hint(drift)
        if result.status != "ok":
            return _round_trip_observation(
                index, url, result.status, None, drift, hint, capture_id=capture_id
            ), None
        stage = "render"
        rendered = render(template, result.extracted)
        stage = "round_trip"
        equal = bool(residual_round_trip_equal(rendered, html, result.residual, result.masks))
        observation = _round_trip_observation(
            index, url, result.status, equal, drift, hint, capture_id=capture_id
        )
        if bool(result.quality.get("has_unexplained_residual", False)):
            observation["quality"] = {
                "residual_ratio": result.quality.get("residual_ratio", 0.0),
                "has_unexplained_residual": True,
                "unexplained_bytes": result.residual_breakdown.get(
                    "unexplained_bytes", 0
                ),
            }
            observation["passed"] = False
            observation["failure_reason"] = "unexplained_residual"
        if not equal:
            observation["round_trip_difference"] = round_trip_difference(
                rendered,
                html,
                result.residual,
                result.masks,
            )
        return observation, None
    except Exception as exc:
        observation = _round_trip_observation(
            index, url, "error", None, drift, drift_hint(drift), capture_id=capture_id
        )
        observation["error"] = {"stage": stage, "type": type(exc).__name__, "message": str(exc)}
        return observation, exc


def _round_trip_observation(
    index: int,
    url: str,
    status: str,
    round_trip_equal: bool | None,
    drift: list[dict[str, object]],
    hint: str,
    *,
    capture_id: int | None,
) -> dict[str, object]:
    observation: dict[str, object] = {
        "index": index,
        "url": url,
        "status": status,
        "passed": status == "ok" and round_trip_equal is True,
        "round_trip_equal": round_trip_equal,
        "drift": drift,
        "drift_hint": hint,
    }
    if capture_id is not None:
        observation["capture_id"] = capture_id
    return observation


def _add_observed_anchor_variants(
    html: str,
    drift: list[dict[str, object]],
) -> None:
    """Add exact nearby spelling evidence only in the reporting layer."""
    for row in drift:
        expected = row.get("expected")
        if (
            row.get("kind") != "anchor"
            or row.get("observed") is not None
            or not isinstance(expected, str)
        ):
            continue
        variants = [
            expected[:index] + expected[index + 1 :]
            for index, character in enumerate(expected)
            if character in "\\\"'"
        ]
        row["observed"] = next(
            (candidate for candidate in variants if candidate and candidate in html),
            None,
        )


def sample_html(sample: dict | str) -> str:
    if isinstance(sample, str):
        return sample
    if isinstance(sample, dict):
        return str(sample.get("html") or sample.get("raw_html") or "")
    return ""


__all__ = [
    "assert_numbered_bijection",
    "manifest_crawler_for_script",
    "registered_crawler_for_manifest",
    "authored_codec_sources",
    "normalize_crawler_supersedes",
    "numbered_codec_paths",
    "numbered_script_paths",
    "observe_codec_round_trip_samples",
    "sample_html",
    "samples_for_codec",
    "validate_codec_round_trip_samples",
]
