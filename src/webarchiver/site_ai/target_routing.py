"""Generic routing checks for code-owned entry URLs and subject terms.

The subject is a relevance value, not a package-routing identity.  These checks
derive probes only from the frozen target context; they contain no site-specific
path rules and never include the target strings in their report.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit


TARGET_ROUTING_PROFILE = "webarchiver-target-routing-v1"
_SUBJECT_PROBE_SEGMENT = "__webarchiver_subject_probe__"


def target_routing_context(
    db: Any,
    *,
    apex_hostname: str,
) -> dict[str, object]:
    """Read the host-owned frozen target without returning it in audit output."""

    if db is None:
        return {"configured": False, "entry_urls": (), "subject_term": ""}
    try:
        from webarchiver.db.models import ApexDomain

        apex = (
            db.query(ApexDomain)
            .filter(ApexDomain.apex_hostname == str(apex_hostname))
            .one_or_none()
        )
    except Exception:
        return {"configured": False, "entry_urls": (), "subject_term": ""}
    raw_notes = getattr(apex, "notes_json", None) if apex is not None else None
    notes = raw_notes if isinstance(raw_notes, dict) else {}
    raw_entries = notes.get("site_ai_entry_urls")
    entries = (
        tuple(
            dict.fromkeys(
                str(item).strip()
                for item in raw_entries
                if isinstance(item, str) and str(item).strip()
            )
        )
        if isinstance(raw_entries, list)
        else ()
    )
    subject = notes.get("site_ai_subject_term")
    subject_term = subject.strip() if isinstance(subject, str) else ""
    return {
        "configured": bool(entries and subject_term),
        "entry_urls": entries,
        "subject_term": subject_term,
    }


def audit_target_routing(
    route_url: Callable[[str], object],
    *,
    entry_urls: Sequence[str],
    subject_term: str,
    live_check_urls: Iterable[str] = (),
) -> dict[str, object]:
    """Require structural routing and reject subject-segment near misses.

    Reports contain only low-cardinality categories and counts.  Target URLs,
    subject strings, probe URLs, router results, and exceptions are deliberately
    omitted because this report can be returned to the generation model.
    """

    categories: Counter[str] = Counter()
    subject_entries: list[tuple[object, list[str], tuple[int, ...]]] = []
    generalized_probe_count = 0

    for raw_entry in entry_urls:
        parsed = _parsed_http_url(raw_entry)
        if parsed is None:
            categories["invalid_target_entry"] += 1
            continue
        decoded = [unquote(item) for item in parsed.path.split("/")]
        positions = tuple(
            index for index, segment in enumerate(decoded) if segment == subject_term
        )
        if not positions:
            continue
        subject_entries.append((parsed, decoded, positions))
        try:
            expected = route_url(str(raw_entry))
        except Exception:
            categories["target_entry_router_error"] += 1
            continue
        if not _nonempty_route(expected):
            categories["target_entry_unrouted"] += 1
            continue
        encoded_segments = parsed.path.split("/")
        for position in positions:
            probe_segments = list(encoded_segments)
            probe_segments[position] = quote(_SUBJECT_PROBE_SEGMENT, safe="")
            probe_url = urlunsplit(parsed._replace(path="/".join(probe_segments)))
            generalized_probe_count += 1
            try:
                observed = route_url(probe_url)
            except Exception:
                categories["subject_probe_router_error"] += 1
                continue
            if observed != expected:
                categories["subject_path_not_generalized"] += 1

    near_miss_count = 0
    for raw_live_url in live_check_urls:
        live = _parsed_http_url(raw_live_url)
        if live is None:
            continue
        live_segments = [unquote(item) for item in live.path.split("/")]
        for entry, entry_segments, positions in subject_entries:
            if not _same_origin(entry, live) or len(entry_segments) != len(live_segments):
                continue
            for position in positions:
                if live_segments[position] == subject_term:
                    continue
                if all(
                    left == right
                    for index, (left, right) in enumerate(
                        zip(entry_segments, live_segments, strict=True)
                    )
                    if index != position
                ):
                    near_miss_count += 1
                    categories["live_check_subject_near_miss"] += 1
                    break

    return {
        "profile": TARGET_ROUTING_PROFILE,
        "configured": bool(subject_entries),
        "subject_entry_count": len(subject_entries),
        "generalized_probe_count": generalized_probe_count,
        "live_check_near_miss_count": near_miss_count,
        "violation_count": sum(categories.values()),
        "category_counts": dict(sorted(categories.items())),
        "passed": not categories,
    }


def audit_code_owned_target_routing(
    db: Any,
    *,
    apex_hostname: str,
    route_url: Callable[[str], object],
    live_check_urls: Iterable[str] = (),
) -> dict[str, object]:
    context = target_routing_context(db, apex_hostname=apex_hostname)
    if context.get("configured") is not True:
        return {
            "profile": TARGET_ROUTING_PROFILE,
            "configured": False,
            "subject_entry_count": 0,
            "generalized_probe_count": 0,
            "live_check_near_miss_count": 0,
            "violation_count": 0,
            "category_counts": {},
            "passed": True,
        }
    return audit_target_routing(
        route_url,
        entry_urls=tuple(context["entry_urls"]),
        subject_term=str(context["subject_term"]),
        live_check_urls=live_check_urls,
    )


def target_routing_issue_messages(audit: Mapping[str, object]) -> list[str]:
    counts = audit.get("category_counts")
    if not isinstance(counts, Mapping):
        return ["target routing contract failed: invalid_audit"]
    return [
        f"target routing contract failed: {str(category)} ({int(count)})"
        for category, count in sorted(counts.items())
        if isinstance(count, int) and not isinstance(count, bool) and count > 0
    ]


def _parsed_http_url(value: object):
    try:
        parsed = urlsplit(str(value))
        _ = parsed.port
    except (TypeError, ValueError):
        return None
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
        return None
    return parsed


def _same_origin(left: Any, right: Any) -> bool:
    try:
        return (
            left.scheme.casefold(),
            str(left.hostname or "").casefold().rstrip("."),
            left.port,
        ) == (
            right.scheme.casefold(),
            str(right.hostname or "").casefold().rstrip("."),
            right.port,
        )
    except ValueError:
        return False


def _nonempty_route(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


__all__ = [
    "TARGET_ROUTING_PROFILE",
    "audit_code_owned_target_routing",
    "audit_target_routing",
    "target_routing_context",
    "target_routing_issue_messages",
]
