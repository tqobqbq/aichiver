"""Conservative, site-neutral grouping for HTML codec induction evidence.

Induction is only meaningful across captures that are strong candidates for the
same route and DOM structure.  This module deliberately prefers false negatives
over silently merging unrelated page roles: query/fragment changes and obvious
numeric/UUID identifiers are normalized, while literal path families and exact
normalized DOM shapes remain distinct.

The returned evidence contains bounded URLs and deterministic fingerprints only;
raw HTML never crosses this boundary.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import unquote, urlsplit

from webarchiver.site_ai.template_tree.lex import tokenize


_NUMERIC_PATH_SEGMENT_RE = re.compile(r"[0-9]+\Z")
_UUID_PATH_SEGMENT_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z",
    re.IGNORECASE,
)
_URL_CHARS = 300
_GROUP_DIGEST_CHARS = 16


def induction_capture_groups(
    samples: Iterable[Mapping[str, object]],
) -> list[dict[str, object]]:
    """Return deterministic same-route/same-DOM groups for distinct captures.

    A group can be used for induction only when it has at least two distinct
    capture IDs.  Singleton groups are retained so callers can explain exactly
    which additional structure still needs evidence.
    """

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    seen_capture_ids: set[int] = set()
    for sample in samples:
        capture_id = sample.get("capture_id")
        url = str(sample.get("url") or "").strip()
        html = sample.get("html")
        if (
            not isinstance(capture_id, int)
            or isinstance(capture_id, bool)
            or capture_id <= 0
            or capture_id in seen_capture_ids
            or not url
            or not isinstance(html, str)
            or not html.strip()
        ):
            continue
        route_pattern = induction_route_pattern(url)
        dom_shape_sha256 = induction_dom_shape_sha256(html)
        if not route_pattern or dom_shape_sha256 is None:
            continue
        seen_capture_ids.add(capture_id)
        key = route_pattern, dom_shape_sha256
        group = groups.get(key)
        if group is None:
            digest = hashlib.sha256(
                json.dumps(
                    key,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()[:_GROUP_DIGEST_CHARS]
            group = {
                "group_id": f"structure-{digest}",
                "route_pattern": route_pattern[:_URL_CHARS],
                "dom_shape_sha256": dom_shape_sha256,
                "capture_ids": [],
                "captures": [],
            }
            groups[key] = group
        group["capture_ids"].append(capture_id)
        group["captures"].append(
            {
                "capture_id": capture_id,
                "url": url[:_URL_CHARS],
            }
        )

    rows: list[dict[str, object]] = []
    for group in groups.values():
        capture_ids = list(group["capture_ids"])
        captures = list(group["captures"])
        normalized_urls = [
            _capture_instance_url(str(capture["url"]))
            for capture in captures
        ]
        distinct_url_count = len(set(normalized_urls))
        recommended_capture_ids: list[int] = []
        seen_urls: set[str] = set()
        for capture, normalized_url in zip(captures, normalized_urls, strict=True):
            if normalized_url in seen_urls:
                continue
            seen_urls.add(normalized_url)
            recommended_capture_ids.append(int(capture["capture_id"]))
        recommended_capture_ids.extend(
            int(capture["capture_id"])
            for capture in captures
            if int(capture["capture_id"]) not in recommended_capture_ids
        )
        rows.append(
            {
                **group,
                "capture_count": len(capture_ids),
                "distinct_url_count": distinct_url_count,
                "recommended_capture_ids": recommended_capture_ids,
                "evidence_quality": (
                    "route_instance_diverse"
                    if distinct_url_count >= 2
                    else "temporal_only"
                    if len(capture_ids) >= 2
                    else "insufficient"
                ),
                "ready_for_induction": len(capture_ids) >= 2,
            }
        )
    return sorted(
        rows,
        key=lambda row: (
            -int(row["capture_count"]),
            str(row["route_pattern"]),
            str(row["group_id"]),
        ),
    )


def induction_route_pattern(url: str) -> str:
    """Return a conservative route family, ignoring query and fragment only."""

    try:
        parsed = urlsplit(str(url or "").strip())
        scheme = parsed.scheme.casefold()
        hostname = (parsed.hostname or "").casefold()
        port = parsed.port
    except ValueError:
        return ""
    if scheme not in {"http", "https"} or not hostname:
        return ""
    host_literal = f"[{hostname}]" if ":" in hostname else hostname
    authority = host_literal if port is None else f"{host_literal}:{port}"
    raw_segments = parsed.path.split("/")
    normalized_segments = [
        "{id}" if _obvious_identifier(segment) else segment
        for segment in raw_segments
    ]
    path = "/".join(normalized_segments)
    if not path:
        path = "/"
    return f"{scheme}://{authority}{path}"


def _capture_instance_url(url: str) -> str:
    """Normalize one page instance while retaining query-level pagination."""

    try:
        parsed = urlsplit(str(url or "").strip())
        scheme = parsed.scheme.casefold()
        hostname = (parsed.hostname or "").casefold()
        port = parsed.port
    except ValueError:
        return str(url or "").strip()
    if scheme not in {"http", "https"} or not hostname:
        return str(url or "").strip()
    host_literal = f"[{hostname}]" if ":" in hostname else hostname
    authority = host_literal if port is None else f"{host_literal}:{port}"
    return f"{scheme}://{authority}{parsed.path or '/'}" + (
        f"?{parsed.query}" if parsed.query else ""
    )


def induction_dom_shape_sha256(html: str) -> str | None:
    """Hash the exact normalized DOM-token sequence, excluding page values."""

    shape: list[tuple[object, ...]] = []
    for token in tokenize(html):
        if token.kind in {"open", "void"}:
            attribute_names = tuple(
                sorted({str(name).casefold() for name, _value, _quote in token.attrs})
            )
            shape.append(
                (
                    token.kind,
                    token.name,
                    attribute_names,
                    tuple(token.classes),
                )
            )
        elif token.kind == "close":
            shape.append((token.kind, token.name))
    if not shape:
        return None
    encoded = json.dumps(shape, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _obvious_identifier(raw_segment: str) -> bool:
    segment = unquote(raw_segment).strip()
    return bool(
        _NUMERIC_PATH_SEGMENT_RE.fullmatch(segment)
        or _UUID_PATH_SEGMENT_RE.fullmatch(segment)
    )


__all__ = [
    "induction_capture_groups",
    "induction_dom_shape_sha256",
    "induction_route_pattern",
]
