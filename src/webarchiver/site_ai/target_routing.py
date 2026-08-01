"""Generic routing checks for code-owned entry URLs and subject terms.

The subject is a relevance value, not a package-routing identity.  These checks
derive probes only from the frozen target context; they contain no site-specific
path rules and never include the target strings in their report.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit


TARGET_ROUTING_PROFILE = "webarchiver-target-routing-v1"
_SUBJECT_PROBE_SEGMENT = "__webarchiver_subject_probe__"
_ROUTE_PROBE_FRAGMENT = "__webarchiver_route_probe__"
_ROUTE_PROBE_QUERY_KEY = "__webarchiver_route_probe__"
_ROUTE_PROBE_QUERY_VALUE = "1"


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
        "configured": bool(entries),
        "entry_urls": entries,
        "subject_term": subject_term,
    }


def audit_target_routing(
    route_url: Callable[[str], object],
    *,
    entry_urls: Sequence[str],
    subject_term: str,
    live_check_urls: Iterable[str] = (),
    query_identity_urls: Iterable[str] = (),
) -> dict[str, object]:
    """Require structural routing and reject subject-segment near misses.

    Reports contain only low-cardinality categories and counts.  Target URLs,
    subject strings, probe URLs, router results, and exceptions are deliberately
    omitted because this report can be returned to the generation model.

    ``query_identity_urls`` is host-owned evidence that the query keys, but not
    their sampled values, identify a route.  It is intentionally separate from
    ordinary live-check URLs so listing pagination queries remain decorations
    unless the host explicitly declares otherwise.
    """

    categories: Counter[str] = Counter()
    query_identity_targets: dict[
        tuple[object, ...], tuple[Any, str, tuple[str, ...]]
    ] = {}
    for raw_identity_url in query_identity_urls:
        parsed_identity = _parsed_http_url(raw_identity_url)
        if parsed_identity is None:
            categories["invalid_query_identity_url"] += 1
            continue
        identity = _query_identity_target(parsed_identity)
        if identity is None:
            continue
        target_key, required_keys = identity
        query_identity_targets.setdefault(
            target_key,
            (parsed_identity, str(raw_identity_url), required_keys),
        )
    audited_query_identity_targets: set[tuple[object, ...]] = set()
    subject_entries: list[
        tuple[
            object,
            list[str],
            tuple[int, ...],
            list[tuple[str, str]],
            tuple[int, ...],
        ]
    ] = []
    generalized_probe_count = 0
    variant_target_count = 0
    variant_probe_count = 0
    required_query_target_count = 0

    for raw_entry in entry_urls:
        parsed = _parsed_http_url(raw_entry)
        if parsed is None:
            categories["invalid_target_entry"] += 1
            continue
        try:
            expected = route_url(str(raw_entry))
        except Exception:
            categories["target_entry_router_error"] += 1
            continue
        if not _nonempty_route(expected):
            categories["target_entry_unrouted"] += 1
            continue
        variant_target_count += 1
        probe_count, query_required = _audit_route_variants(
            route_url,
            parsed=parsed,
            expected=expected,
            categories=categories,
            required_query_keys=_required_query_keys(
                parsed,
                query_identity_targets=query_identity_targets,
                audited_targets=audited_query_identity_targets,
            ),
        )
        variant_probe_count += probe_count
        required_query_target_count += int(query_required)
        decoded = [unquote(item) for item in parsed.path.split("/")]
        positions = tuple(
            index
            for index, segment in enumerate(decoded)
            if subject_term and segment == subject_term
        )
        query_pairs = list(parse_qsl(parsed.query, keep_blank_values=True))
        query_positions = tuple(
            index
            for index, (_key, value) in enumerate(query_pairs)
            if subject_term and value == subject_term
        )
        if not positions and not query_positions:
            continue
        subject_entries.append(
            (parsed, decoded, positions, query_pairs, query_positions)
        )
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
        for position in query_positions:
            probe_pairs = list(query_pairs)
            key, _value = probe_pairs[position]
            probe_pairs[position] = (key, _SUBJECT_PROBE_SEGMENT)
            probe_url = urlunsplit(
                parsed._replace(query=urlencode(probe_pairs, doseq=True))
            )
            generalized_probe_count += 1
            try:
                observed = route_url(probe_url)
            except Exception:
                categories["subject_probe_router_error"] += 1
                continue
            if observed != expected:
                categories["subject_query_not_generalized"] += 1

    near_miss_count = 0
    for raw_live_url in live_check_urls:
        live = _parsed_http_url(raw_live_url)
        if live is None:
            categories["invalid_live_check_url"] += 1
            continue
        try:
            live_expected = route_url(str(raw_live_url))
        except Exception:
            categories["live_check_router_error"] += 1
        else:
            required_query_keys = _required_query_keys(
                live,
                query_identity_targets=query_identity_targets,
                audited_targets=audited_query_identity_targets,
            )
            if required_query_keys and not _nonempty_route(live_expected):
                categories["query_identity_target_unrouted"] += 1
            variant_target_count += 1
            probe_count, query_required = _audit_route_variants(
                route_url,
                parsed=live,
                expected=live_expected,
                categories=categories,
                required_query_keys=required_query_keys,
            )
            variant_probe_count += probe_count
            required_query_target_count += int(query_required)
        live_segments = [unquote(item) for item in live.path.split("/")]
        live_query_pairs = list(parse_qsl(live.query, keep_blank_values=True))
        for (
            entry,
            entry_segments,
            positions,
            entry_query_pairs,
            query_positions,
        ) in subject_entries:
            if not _same_origin(entry, live):
                continue
            near_miss = False
            if (
                len(entry_segments) == len(live_segments)
                and entry_query_pairs == live_query_pairs
            ):
                near_miss = any(
                    live_segments[position] != subject_term
                    and all(
                        left == right
                        for index, (left, right) in enumerate(
                            zip(entry_segments, live_segments, strict=True)
                        )
                        if index != position
                    )
                    for position in positions
                )
            if (
                not near_miss
                and entry_segments == live_segments
                and len(entry_query_pairs) == len(live_query_pairs)
            ):
                near_miss = any(
                    live_query_pairs[position][0] == entry_query_pairs[position][0]
                    and live_query_pairs[position][1] != subject_term
                    and all(
                        left == right
                        for index, (left, right) in enumerate(
                            zip(entry_query_pairs, live_query_pairs, strict=True)
                        )
                        if index != position
                    )
                    for position in query_positions
                )
            if near_miss:
                near_miss_count += 1
                categories["live_check_subject_near_miss"] += 1
                break

    for target_key, (parsed, raw_url, required_keys) in query_identity_targets.items():
        if target_key in audited_query_identity_targets:
            continue
        try:
            expected = route_url(raw_url)
        except Exception:
            categories["query_identity_router_error"] += 1
            continue
        if not _nonempty_route(expected):
            categories["query_identity_target_unrouted"] += 1
            continue
        variant_target_count += 1
        probe_count, query_required = _audit_route_variants(
            route_url,
            parsed=parsed,
            expected=expected,
            categories=categories,
            required_query_keys=required_keys,
        )
        variant_probe_count += probe_count
        required_query_target_count += int(query_required)

    return {
        "profile": TARGET_ROUTING_PROFILE,
        "configured": bool(entry_urls),
        "target_entry_count": len(entry_urls),
        "subject_entry_count": len(subject_entries),
        "generalized_probe_count": generalized_probe_count,
        "variant_target_count": variant_target_count,
        "variant_probe_count": variant_probe_count,
        "required_query_target_count": required_query_target_count,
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
    query_identity_urls: Iterable[str] = (),
) -> dict[str, object]:
    context = target_routing_context(db, apex_hostname=apex_hostname)
    identity_urls = tuple(query_identity_urls)
    if context.get("configured") is not True and not identity_urls:
        return {
            "profile": TARGET_ROUTING_PROFILE,
            "configured": False,
            "target_entry_count": 0,
            "subject_entry_count": 0,
            "generalized_probe_count": 0,
            "variant_target_count": 0,
            "variant_probe_count": 0,
            "required_query_target_count": 0,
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
        query_identity_urls=identity_urls,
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


def _audit_route_variants(
    route_url: Callable[[str], object],
    *,
    parsed: Any,
    expected: object,
    categories: Counter[str],
    required_query_keys: Sequence[str] = (),
) -> tuple[int, bool]:
    """Check URL-decoration invariants without retaining any probe values."""

    probe_count = 0
    query_pairs = list(parse_qsl(parsed.query, keep_blank_values=True))
    probe_fragment = _unused_fragment(parsed.fragment)
    benign_key = _unused_query_key(key for key, _value in query_pairs)

    fragment_url = urlunsplit(parsed._replace(fragment=probe_fragment))
    probe_count += 1
    _expect_same_route(
        route_url,
        fragment_url,
        expected=expected,
        mismatch_category="fragment_variant_route_changed",
        categories=categories,
    )

    encoded_benign_query = urlencode(
        ((benign_key, _ROUTE_PROBE_QUERY_VALUE),), doseq=True
    )
    benign_query = (
        f"{parsed.query}&{encoded_benign_query}"
        if parsed.query
        else encoded_benign_query
    )
    benign_url = urlunsplit(
        parsed._replace(query=benign_query, fragment=probe_fragment)
    )
    probe_count += 1
    _expect_same_route(
        route_url,
        benign_url,
        expected=expected,
        mismatch_category="benign_query_fragment_route_changed",
        categories=categories,
    )

    if not query_pairs or not _nonempty_route(expected):
        return probe_count, False

    identity_keys = tuple(
        dict.fromkeys(str(key) for key in required_query_keys if str(key))
    )

    if identity_keys:
        existing_keys = {key for key, _value in query_pairs}
        identity_proven = False
        shape_enforced = False
        for required_key in identity_keys:
            removed_pairs = [
                (key, value)
                for key, value in query_pairs
                if key != required_key
            ]
            renamed_key = _renamed_query_key(required_key, existing=existing_keys)
            renamed_pairs = [
                (renamed_key if key == required_key else key, value)
                for key, value in query_pairs
            ]
            mutated_pairs = [
                (
                    key,
                    _mutate_query_value(value, index=index)
                    if key == required_key
                    else value,
                )
                for index, (key, value) in enumerate(query_pairs)
            ]
            observations: list[tuple[bool, object]] = []
            for probe_pairs in (removed_pairs, renamed_pairs, mutated_pairs):
                probe_url = urlunsplit(
                    parsed._replace(query=urlencode(probe_pairs, doseq=True))
                )
                probe_count += 1
                try:
                    observed = route_url(probe_url)
                except Exception:
                    categories["route_variant_router_error"] += 1
                    observations.append((False, None))
                else:
                    observations.append((True, observed))
            removed, renamed, mutated = observations
            key_shape_enforced = (
                removed[0]
                and removed[1] != expected
                and renamed[0]
                and renamed[1] != expected
            )
            shape_enforced = shape_enforced or key_shape_enforced
            identity_proven = identity_proven or (
                key_shape_enforced and mutated[0] and mutated[1] == expected
            )
        if not identity_proven and shape_enforced:
            categories["required_query_values_not_generalized"] += 1
        elif not identity_proven:
            categories["required_query_key_not_enforced"] += 1
        return probe_count, True

    without_query_url = urlunsplit(parsed._replace(query=""))
    probe_count += 1
    try:
        without_query_route = route_url(without_query_url)
    except Exception:
        categories["route_variant_router_error"] += 1
        query_required = True
    else:
        query_required = without_query_route != expected
    if not query_required:
        return probe_count, False

    mutated_pairs = [
        (key, _mutate_query_value(value, index=index))
        for index, (key, value) in enumerate(query_pairs)
    ]
    mutated_url = urlunsplit(
        parsed._replace(query=urlencode(mutated_pairs, doseq=True))
    )
    probe_count += 1
    _expect_same_route(
        route_url,
        mutated_url,
        expected=expected,
        mismatch_category="required_query_values_not_generalized",
        categories=categories,
    )

    unrelated_url = urlunsplit(
        parsed._replace(
            query=urlencode(((benign_key, _ROUTE_PROBE_QUERY_VALUE),), doseq=True)
        )
    )
    probe_count += 1
    try:
        unrelated_route = route_url(unrelated_url)
    except Exception:
        categories["route_variant_router_error"] += 1
    else:
        if _nonempty_route(unrelated_route):
            categories["required_query_key_not_enforced"] += 1
    return probe_count, True


def _query_identity_target(
    parsed: Any,
) -> tuple[tuple[object, ...], tuple[str, ...]] | None:
    try:
        query_pairs = tuple(parse_qsl(parsed.query, keep_blank_values=True))
    except ValueError:
        return None
    if not query_pairs:
        return None
    required_keys = tuple(
        dict.fromkeys(key for key, _value in query_pairs if str(key))
    )
    if not required_keys:
        return None
    return (
        (
            parsed.scheme.casefold(),
            str(parsed.hostname or "").casefold().rstrip("."),
            parsed.port,
            parsed.path,
            tuple(sorted(query_pairs)),
        ),
        required_keys,
    )


def _required_query_keys(
    parsed: Any,
    *,
    query_identity_targets: Mapping[
        tuple[object, ...], tuple[Any, str, tuple[str, ...]]
    ],
    audited_targets: set[tuple[object, ...]],
) -> tuple[str, ...]:
    identity = _query_identity_target(parsed)
    if identity is None:
        return ()
    target_key, _keys = identity
    target = query_identity_targets.get(target_key)
    if target is None:
        return ()
    audited_targets.add(target_key)
    return target[2]


def _renamed_query_key(key: str, *, existing: set[str]) -> str:
    candidate = f"{_ROUTE_PROBE_QUERY_KEY}{key}"
    while candidate in existing:
        candidate = f"{_ROUTE_PROBE_QUERY_KEY}{candidate}"
    return candidate


def _expect_same_route(
    route_url: Callable[[str], object],
    probe_url: str,
    *,
    expected: object,
    mismatch_category: str,
    categories: Counter[str],
) -> None:
    try:
        observed = route_url(probe_url)
    except Exception:
        categories["route_variant_router_error"] += 1
        return
    if observed != expected:
        categories[mismatch_category] += 1


def _unused_fragment(existing: str) -> str:
    candidate = _ROUTE_PROBE_FRAGMENT
    while candidate == existing:
        candidate += "_"
    return candidate


def _unused_query_key(existing: Iterable[str]) -> str:
    existing_keys = set(existing)
    candidate = _ROUTE_PROBE_QUERY_KEY
    while candidate in existing_keys:
        candidate += "_"
    return candidate


def _mutate_query_value(value: str, *, index: int) -> str:
    """Change a value while retaining common identifier character classes."""

    mutated = list(value)
    for position in range(len(mutated) - 1, -1, -1):
        character = mutated[position]
        if "0" <= character <= "9":
            mutated[position] = "8" if character == "9" else str(int(character) + 1)
        elif "a" <= character <= "z":
            mutated[position] = "y" if character == "z" else chr(ord(character) + 1)
        elif "A" <= character <= "Z":
            mutated[position] = "Y" if character == "Z" else chr(ord(character) + 1)
        else:
            continue
        return "".join(mutated)
    return f"{value}{index + 1}"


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
