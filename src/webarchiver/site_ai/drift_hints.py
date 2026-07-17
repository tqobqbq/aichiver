"""Deterministic, compact repair hints for template drift evidence.

The drift list is the source of truth and remains full fidelity.  This module
only adds a short, stable description suitable for a repair prompt or a human
review.  It never infers a new template, relaxes an assertion, or calls a
language model.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping


_HINT_LIMIT = 300
_VALUE_LIMIT = 48
_FIELD_LIMIT = 40
_MORE_MARKER = " +{count} more in drift/drift_ref."
_ACTION = " Repair only listed mismatches; preserve unrelated fixed anchors; rerun assertion and historical round-trip."
_ROUTE_ACTION = " Select the matching route/template before editing this template."

_KIND_ORDER = {
    "route": 0,
    "anchor": 1,
    "slot": 2,
    "iterator": 3,
    "oneof": 4,
    "json": 5,
    "equal": 6,
    "volatile": 7,
    "derive": 8,
}


def drift_hint(drift: Iterable[Mapping[str, object] | object]) -> str:
    """Return a deterministic one-line repair hint for structured drift.

    The hint deliberately names *what* failed and the observed/expected
    values, while leaving the repair decision to the caller.  Full-fidelity
    entries are still carried separately by ``drift_evidence``.
    """

    items = [raw for item in drift if (raw := _as_mapping(item)) is not None]
    rows = _normalise_rows(items)
    if not rows:
        return ""

    route = any(row["kind"] == "route" for row in rows)
    prefix = f"Template drift ({len(items)}): "
    action = _ROUTE_ACTION if route else _ACTION
    available = max(0, _HINT_LIMIT - len(prefix) - len(action))
    rendered: list[str] = []
    omitted = 0
    used = 0
    for index, row in enumerate(rows):
        text = _render_row(row)
        extra = len(text) if not rendered else len(text) + 2
        remaining = len(rows) - index - 1
        marker = _MORE_MARKER.format(count=remaining)
        # Reserve room for the omission marker whenever rows will not fit.
        reserve = len(marker) if remaining else 0
        if used + extra + reserve > available:
            if not rendered and available > 3:
                rendered.append(text[: available - 3] + "...")
                used = available
                omitted = len(rows) - 1
                break
            omitted = len(rows) - index
            break
        rendered.append(text)
        used += extra

    body = "; ".join(rendered)
    if omitted:
        body += _MORE_MARKER.format(count=omitted)
    return (prefix + body + action)[:_HINT_LIMIT]


def _normalise_rows(drift: Iterable[Mapping[str, object] | object]) -> list[dict[str, object]]:
    rows: dict[tuple[str, str, str, str, str], dict[str, object]] = {}
    for item in drift:
        raw = _as_mapping(item)
        if not raw:
            continue
        kind = _atom(raw.get("kind"), "unknown")
        reason = _atom(raw.get("reason"), "unknown")
        field = _field(raw.get("field") if raw.get("field") is not None else raw.get("hole"))
        expected = _value(raw.get("expected"))
        observed = _value(raw.get("observed"))
        key = (kind, reason, field, expected, observed)
        row = rows.get(key)
        if row is None:
            rows[key] = {
                "kind": kind,
                "reason": reason,
                "field": field,
                "expected": expected,
                "observed": observed,
                "count": 1,
            }
        else:
            row["count"] = int(row["count"]) + 1
    return sorted(
        rows.values(),
        key=lambda row: (
            _KIND_ORDER.get(row["kind"], len(_KIND_ORDER)),
            row["field"],
            row["reason"],
            row["expected"],
            row["observed"],
        ),
    )


def _as_mapping(item: Mapping[str, object] | object) -> Mapping[str, object] | None:
    if isinstance(item, Mapping):
        return item
    to_json = getattr(item, "to_json", None)
    value = to_json() if callable(to_json) else None
    return value if isinstance(value, Mapping) else None


def _atom(value: object, default: str) -> str:
    if value is None:
        return default
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text[:_VALUE_LIMIT] or default


def _field(value: object) -> str:
    text = _atom(value, "*")
    return text[:_FIELD_LIMIT]


def _value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        text = re.sub(r"\s+", " ", value).strip()
        rendered = json.dumps(text, ensure_ascii=False)
    else:
        try:
            rendered = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError):
            rendered = json.dumps(str(value), ensure_ascii=False)
    if len(rendered) <= _VALUE_LIMIT:
        return rendered
    return rendered[: _VALUE_LIMIT - 3] + "..."


def _render_row(row: Mapping[str, object]) -> str:
    text = f'{row["kind"]}/{row["reason"]} field={row["field"]}'
    if row["expected"]:
        text += f' expected={row["expected"]}'
    if row["observed"]:
        text += f' observed={row["observed"]}'
    if int(row["count"]) > 1:
        text += f' x{row["count"]}'
    return text


__all__ = ["drift_hint"]
