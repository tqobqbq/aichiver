from __future__ import annotations

from aichiver.capture_identity import unpack_capture_id
from aichiver.site_ai.authoring.tools.context import SiteAiToolContext
from aichiver.site_ai.authoring.tools.evidence import _apex_html_samples


def write_capture_candidates(
    context: SiteAiToolContext | None,
    *,
    limit: int = 10,
) -> list[dict[str, object]]:
    """Return bounded, unique-URL captures with readable archived HTML."""

    samples = _write_capture_samples(context, limit=limit)
    return _capture_candidates_from_samples(samples, limit=limit)


def _capture_candidates_from_samples(
    samples: list[dict[str, object]],
    *,
    limit: int,
) -> list[dict[str, object]]:
    candidates: list[dict[str, object]] = []
    seen_urls: set[str] = set()
    for sample in samples:
        capture_id = sample.get("capture_id")
        url = str(sample.get("url") or "")[:300]
        if not _valid_capture_id(capture_id) or not url or url in seen_urls:
            continue
        seen_urls.add(url)
        candidates.append({"capture_id": capture_id, "url": url})
        if len(candidates) >= limit:
            break
    return candidates


def _valid_capture_id(value: object) -> bool:
    try:
        unpack_capture_id(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return False
    return True


def _write_capture_samples(
    context: SiteAiToolContext | None,
    *,
    limit: int,
) -> list[dict[str, object]]:
    """Load distinct captures in live-first authoring-evidence order."""

    if context is None or limit < 1:
        return []
    sample_limit = min(30, max(limit * 3, limit))
    from aichiver.db.models import ApexDomain

    apex = (
        context.db.query(ApexDomain)
        .filter(ApexDomain.id == int(context.apex_domain_id))
        .one_or_none()
    )
    live_ids = {
        int(item)
        for item in (
            (apex.notes_json or {}).get("site_ai_live_capture_ids", []) if apex else []
        )
        if isinstance(item, int) and not isinstance(item, bool)
    }
    live_samples: list[dict[str, object]] = []
    ordered_live_ids = sorted(live_ids, reverse=True)
    for offset in range(0, len(ordered_live_ids), 200):
        remaining = sample_limit - len(live_samples)
        if remaining <= 0:
            break
        live_samples.extend(
            _apex_html_samples(
                context,
                remaining,
                capture_ids=ordered_live_ids[offset : offset + 200],
            )
        )
    seed_samples = _apex_html_samples(context, sample_limit)
    samples: list[dict[str, object]] = []
    seen_capture_ids: set[int] = set()
    for sample in (*live_samples, *seed_samples):
        capture_id = sample.get("capture_id")
        if not isinstance(capture_id, int) or isinstance(capture_id, bool):
            continue
        if capture_id in seen_capture_ids:
            continue
        seen_capture_ids.add(capture_id)
        samples.append(sample)
        if len(samples) >= sample_limit:
            break
    return samples


__all__ = ["write_capture_candidates"]
