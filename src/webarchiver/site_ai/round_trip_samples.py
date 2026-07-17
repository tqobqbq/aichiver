from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.db.models import Artifact, ContentTypeCode, FullDomain, GetCapture, GetUrl
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.script_runtime.loader import load_script_module
from webarchiver.site_ai.errors import SitePackageError


ROUND_TRIP_SAMPLE_LIMIT = 10


def round_trip_samples_for_apex(
    db: Session,
    *,
    apex_domain_id: int,
    scripts: list[str],
    codecs: list[str],
    router_path: str,
    storage_factory: Callable[[], Any],
) -> dict[str, list[dict[str, object]]]:
    samples = historical_html_samples_for_apex(
        db,
        apex_domain_id=apex_domain_id,
        storage_factory=storage_factory,
        limit=ROUND_TRIP_SAMPLE_LIMIT,
    )
    if not samples:
        raise SitePackageError("site package materialization requires at least one historical HTML round-trip sample")

    script_codecs = script_codec_names(scripts=scripts, codecs=codecs)
    if len(script_codecs) == 1:
        return {next(iter(script_codecs.values())): samples}

    grouped = route_samples_to_codecs(samples, script_codecs=script_codecs, router_path=router_path)
    missing = sorted(set(script_codecs.values()) - set(grouped))
    if missing:
        raise SitePackageError(f"missing historical round-trip samples for authored codec(s): {missing}")
    return grouped


def historical_html_samples_for_apex(
    db: Session,
    *,
    apex_domain_id: int,
    storage_factory: Callable[[], Any],
    limit: int,
) -> list[dict[str, object]]:
    try:
        storage = storage_factory()
    except Exception as exc:
        raise SitePackageError("artifact storage is unavailable for materialize round-trip samples") from exc
    if storage is None:
        raise SitePackageError("artifact storage is unavailable for materialize round-trip samples")

    rows = (
        db.query(GetCapture, GetUrl, Artifact, ContentTypeCode.name)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(Artifact, Artifact.id == GetCapture.artifact_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == apex_domain_id,
            GetCapture.is_deleted.is_(False),
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
            GetCapture.artifact_id.isnot(None),
            Artifact.is_deleted.is_(False),
        )
        .order_by(GetCapture.id.asc())
        .limit(max(limit * 3, limit, 1))
        .all()
    )
    samples: list[dict[str, object]] = []
    for capture, url, artifact, content_type in rows:
        if content_type and not is_html_content_type(str(content_type)):
            continue
        try:
            raw = storage.get_bytes(artifact.storage_path)
        except FileNotFoundError:
            continue
        html, ok, _error = _decode_with_charset_detection(raw, content_type=str(content_type or "text/html"))
        if not ok or html is None or not html.strip():
            continue
        samples.append(
            {
                "capture_id": capture.id,
                "url": capture.final_url or url.original_url,
                "html": html,
            }
        )
        if len(samples) >= limit:
            break
    return samples


def script_codec_names(*, scripts: list[str], codecs: list[str]) -> dict[str, str]:
    codec_names = {Path(str(codec)).name for codec in codecs}
    out: dict[str, str] = {}
    for script in scripts:
        path = Path(str(script))
        if path.suffix != ".py" or not path.stem.isdigit():
            raise SitePackageError(f"crawler script must be numbered N.py: {script}")
        codec_name = f"{path.stem}.codec.html"
        if codec_name not in codec_names:
            raise SitePackageError(f"missing authored codec for numbered crawler: {codec_name}")
        out[str(path.expanduser().resolve(strict=False))] = codec_name
    return out


def route_samples_to_codecs(
    samples: list[dict[str, object]],
    *,
    script_codecs: dict[str, str],
    router_path: str,
) -> dict[str, list[dict[str, object]]]:
    try:
        router = load_script_module(router_path)
    except Exception as exc:
        raise SitePackageError("cannot load authored router for round-trip sample assignment") from exc
    route_url = getattr(router, "route_url", None)
    if not callable(route_url):
        raise SitePackageError("authored router must define route_url(url)")

    grouped: dict[str, list[dict[str, object]]] = {}
    for sample in samples:
        url = sample.get("url")
        if not isinstance(url, str) or not url.strip():
            raise SitePackageError("historical round-trip sample is missing url for router assignment")
        try:
            routed = route_url(url)
        except Exception as exc:
            raise SitePackageError(f"authored router failed for historical sample url: {url}") from exc
        if not isinstance(routed, str) or not routed.strip():
            raise SitePackageError(f"authored router did not route historical sample url: {url}")
        routed_path = Path(routed).expanduser()
        router_dir = Path(router_path).expanduser().resolve(strict=False).parent
        resolved = routed_path.resolve(strict=False) if routed_path.is_absolute() else (router_dir / routed_path).resolve(strict=False)
        codec_name = script_codecs.get(str(resolved))
        if codec_name is None:
            raise SitePackageError(f"authored router selected a non-authored crawler for historical sample url: {url}")
        grouped.setdefault(codec_name, []).append(sample)
    return grouped


def is_html_content_type(content_type: str) -> bool:
    head = content_type.split(";", 1)[0].strip().lower()
    return head in {"text/html", "application/xhtml+xml"}
