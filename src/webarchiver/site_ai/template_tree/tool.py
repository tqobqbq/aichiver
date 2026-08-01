"""LLM-callable surface for the codec engine (§7.2).

``induce_page_codec`` returns one unified codec.html plus its structural decisions
and per-hole region digest (field, kind, presence, sample values); ``assert_codec``
eats an edited codec.html and reports drift against one page — the agent's edit→check
loop; ``render_codec_preview`` gives a readable render of the artifact;
``merge_page_codecs`` mechanically wraps legacy single-form codecs into one root oneof;
``profile_codec_holes`` / ``scan_codec_relations`` report per-hole value evidence and
per-sample-verified relation candidates. Production induction already collapses
proven exact equality to identity derives; remaining relations are read-only review
signals for edited codecs. Pure functions over samples; DB/storage plumbing stays in
site_ai.tools.
"""

from __future__ import annotations

from collections import Counter

from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.derive import evaluate, vocabulary
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.lex import Tok, tokenize
from webarchiver.site_ai.template_tree.markup_audit import markup_profile
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.relations import (
    aligned_scalar_fields,
    exact_equal_pairs,
)
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.safety import value_profile


_NON_DOM_RAW_TEXT_ELEMENTS = frozenset({"pre", "script", "style", "textarea", "title"})
_UNFOCUSED_RELATION_FIELD_LIMIT = 128


def induce_page_codec(samples: list[dict]) -> dict:
    """Induce exactly one unified codec; multiple templates violate the engine contract."""
    templates = induce(samples)
    if not templates:
        return {
            "status": "no_template",
            "reason": "no_parseable_samples",
            "sample_count": len(samples),
            "unified": False,
            "form_count": 0,
            "form_names": [],
            "structural_decisions": [],
        }
    if len(templates) != 1:
        return {
            "status": "induction_contract_violation",
            "reason": "expected_one_unified_template",
            "template_count": len(templates),
            "sample_count": len(samples),
            "unified": False,
            "form_count": 0,
            "form_names": [],
            "structural_decisions": [],
        }
    return {"status": "ok", **_codec_artifact(templates[0])}


def _codec_artifact(template: Template) -> dict:
    form_names = list(dict.fromkeys(
        name
        for hole in template.walk_holes()
        if hole.kind == "oneof"
        for name, _arm in hole.arms or ()
    ))
    decisions = template.meta.get("structural_decisions", [])
    return {
        "unified": True,
        "form_count": len(form_names),
        "form_names": form_names,
        "structural_decisions": decisions if isinstance(decisions, (dict, list)) else [],
        "codec_html": to_codec_html(template),
        "region_digest": _region_digest(template),
        "samples_used": template.sample_count,
    }


def assert_codec(codec_html: str, html: str) -> dict:
    """Self-check an edited codec.html artifact against one page (§7.2): the agent's edit→check loop.
    Eats the *artifact* (not re-induced samples), so it validates exactly what the agent authored."""
    return assert_extract(compile_codec_html(codec_html), html).to_json()


def render_codec_preview(codec_html: str, record: dict | None = None) -> dict:
    """Render a codec artifact with supplied or sample/default values for human/LLM review (§7.2)."""
    plan = compile_codec_html(codec_html)
    preview_record = dict(record or _sample_record(plan.template))
    return {
        "status": "ok",
        "html": render(plan, preview_record),
        "record": preview_record,
        "template_digest": plan.digest,
        "field_count": len(list(plan.walk_holes())),
    }


def merge_page_codecs(codecs: list[str], form_names: list[str]) -> dict:
    """Mechanically wrap legacy single-form codecs into one root oneof (§4.3-⑨).

    Already-unified inputs fail closed. Contract meta merges key-by-key; a
    conflicting value for the same key is an error, never a silent pick.
    Differing record schemas nest under ``record_schema.oneof_forms``.
    """
    if len(codecs) != len(form_names):
        raise ValueError("merge_page_codecs: codecs and form_names must have the same length")
    if len(codecs) < 2:
        raise ValueError("merge_page_codecs: merging requires at least two codecs")
    if len(set(form_names)) != len(form_names):
        raise ValueError("merge_page_codecs: form names must be unique")
    templates = [from_codec_html(codec) for codec in codecs]
    for name, template in zip(form_names, templates, strict=True):
        if any(hole.kind == "oneof" for hole in template.walk_holes()):
            raise ValueError(f"merge_page_codecs: input form {name!r} already contains oneof")
    arms = [(name, Template(parts=t.parts)) for name, t in zip(form_names, templates, strict=True)]
    merged = Template(
        parts=[Hole(field="page", kind="oneof", arms=arms)],
        page_type=templates[0].page_type,
        sample_count=sum(t.sample_count for t in templates),
        confidence=min(t.confidence for t in templates),
        url_patterns=tuple(dict.fromkeys(pattern for t in templates for pattern in t.url_patterns)),
        meta=_merged_meta(templates, form_names),
    )
    return {
        "status": "ok",
        "unified": True,
        "form_count": len(form_names),
        "codec_html": to_codec_html(merged),
        "form_names": list(form_names),
        "region_digest": _region_digest(merged),
    }


def profile_codec_holes(codec_html: str, samples: list) -> dict:
    """Per-hole value evidence over extractable live samples (§5.5): presence,
    distinct counts, full-occurrence markup shape, and the raw measurements behind
    is_volatile (entropy, charset mix, URL shape).

    Read-only — whether a hole becomes {{@volatile:}} or opaque is the LLM's decision;
    this reports the quantities that decision needs, it never writes them."""
    sample_values, sample_reports = _sample_field_values(codec_html, samples)
    template = from_codec_html(codec_html)
    embedded_origins = _embedded_value_origins(template)
    non_dom_origins = _non_dom_value_origins(template)
    names = sorted({name for values in sample_values for name in values})
    holes = []
    for name in names:
        values = [v for values in sample_values for v in values.get(name, ())]
        non_blank = [v for v in values if v.strip()]
        embedded_origin = next(
            (
                origin
                for prefix, origin in embedded_origins
                if name == prefix or name.startswith(prefix + ".")
            ),
            None,
        )
        non_dom_origin = non_dom_origins.get(name)
        row = {
            "field": name,
            "present_on": sum(1 for values in sample_values if any(v.strip() for v in values.get(name, ()))),
            "occurrences": len(values),
            "distinct": len(set(values)),
            "values": _value_head(non_blank),
            "profile": value_profile(non_blank),
        }
        if embedded_origin is not None:
            row["value_origin"] = embedded_origin
        elif non_dom_origin is not None:
            row["value_origin"] = non_dom_origin
        markup = markup_profile(
            non_blank,
            excluded_reason=(
                "embedded_data_value"
                if embedded_origin is not None
                else _non_dom_excluded_reason(non_dom_origin)
                if non_dom_origin is not None
                else None
            ),
        )
        if markup["tagged_values"]:
            row["markup"] = markup
        holes.append(row)
    return {
        "status": "ok",
        **_evidence_summary(sample_values, sample_reports),
        "holes": holes,
    }


def _embedded_value_origins(template: Template) -> list[tuple[str, dict[str, str]]]:
    origins: list[tuple[str, dict[str, str]]] = []

    def visit(current: Template, prefix: str) -> None:
        for hole in current.holes():
            field_path = f"{prefix}.{hole.field}" if prefix else hole.field
            if hole.embedded is not None:
                origins.append(
                    (
                        field_path,
                        {"kind": "embedded", "handler": hole.embedded},
                    )
                )
            child_prefix = prefix if hole.kind == "scope" else field_path
            for child in hole.subtemplates():
                visit(child, child_prefix)

    visit(template, "")
    origins.sort(key=lambda item: (-len(item[0]), item[0]))
    return origins


def _non_dom_value_origins(template: Template) -> dict[str, dict[str, str]]:
    markers: dict[str, str] = {}

    def emit(current: Template, prefix: str) -> str:
        out: list[str] = []
        for part in current.parts:
            if isinstance(part, str):
                out.append(part)
                continue
            field_path = f"{prefix}.{part.field}" if prefix else part.field
            children = tuple(part.subtemplates())
            if not children:
                marker = f"\x00WA_HOLE_{len(markers)}\x00"
                markers[marker] = field_path
                out.append(marker)
                continue
            child_prefix = prefix if part.kind == "scope" else field_path
            out.extend(emit(child, child_prefix) for child in children)
        return "".join(out)

    skeleton = emit(template, "")
    marker_origins = _marker_non_dom_origins(skeleton, tuple(markers))
    field_origins: dict[str, list[dict[str, str] | None]] = {}
    for marker, field in markers.items():
        field_origins.setdefault(field, []).append(marker_origins.get(marker))

    origins: dict[str, dict[str, str]] = {}
    for field, occurrences in field_origins.items():
        # A repeated field with any DOM occurrence still carries real DOM evidence.
        # Exclude the aggregate only when every occurrence is non-DOM.
        if occurrences and all(origin is not None for origin in occurrences):
            origins[field] = min(
                (origin for origin in occurrences if origin is not None),
                key=lambda origin: (
                    origin["kind"],
                    origin.get("element", ""),
                    origin.get("attribute", ""),
                ),
            )
    return origins


def _marker_non_dom_origins(
    source: str,
    markers: tuple[str, ...],
) -> dict[str, dict[str, str]]:
    positions = {marker: source.index(marker) for marker in markers}
    origins: dict[str, dict[str, str]] = {}
    tag_events: list[tuple[int, int, str, str]] = []
    cursor = 0
    while (start := source.find("<", cursor)) >= 0:
        if source.startswith("<!--", start):
            close = source.find("-->", start + 4)
            end = len(source) if close < 0 else close + 3
            for marker, position in positions.items():
                if start <= position < end:
                    origins[marker] = {"kind": "comment"}
            cursor = end
            continue
        if not _looks_like_tag_start(source, start):
            cursor = start + 1
            continue
        end = _complete_tag_end(source, start)
        if end is None:
            cursor = start + 1
            continue
        raw = source[start:end]
        present = {
            marker: f"data-wa-hole-{index}"
            for index, marker in enumerate(markers)
            if start <= positions[marker] < end
        }
        cleaned = raw
        for marker, placeholder in present.items():
            cleaned = cleaned.replace(marker, f" {placeholder} ")
        token = next(
            (
                item
                for item in tokenize(cleaned)
                if item.kind in {"open", "close", "void"}
            ),
            None,
        )
        if token is not None:
            tag_events.append((start, end, token.kind, token.name))
            if token.kind in {"open", "void"}:
                for marker, placeholder in present.items():
                    origins[marker] = {
                        "kind": "attribute",
                        "element": token.name,
                        "attribute": _marker_attribute(token, placeholder),
                    }
        cursor = end

    intervals = _raw_text_intervals(tag_events, len(source))
    for marker, position in positions.items():
        containing = [
            interval
            for interval in intervals
            if interval[0] <= position < interval[1]
        ]
        if containing:
            _start, _end, element = max(
                containing,
                key=lambda interval: (interval[0], -interval[1]),
            )
            origins[marker] = {"kind": "raw_text", "element": element}
    return origins


def _complete_tag_end(source: str, start: int) -> int | None:
    quote = ""
    for index in range(start + 1, len(source)):
        char = source[index]
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == ">":
            return index + 1
    return None


def _looks_like_tag_start(source: str, start: int) -> bool:
    index = start + 2 if source.startswith("</", start) else start + 1
    return index < len(source) and (source[index].isalpha() or source[index] in "!?")


def _marker_attribute(token: Tok, placeholder: str) -> str:
    for attribute, value, _quote in token.attrs:
        if placeholder in value:
            return attribute
        if placeholder in attribute:
            return "*"
    return "*"


def _raw_text_intervals(
    events: list[tuple[int, int, str, str]],
    source_length: int,
) -> list[tuple[int, int, str]]:
    active: dict[str, tuple[int, int]] = {}
    intervals: list[tuple[int, int, str]] = []
    for event_index, (start, end, kind, name) in enumerate(events):
        if name not in _NON_DOM_RAW_TEXT_ELEMENTS:
            continue
        if kind == "open":
            active.setdefault(name, (event_index, end))
        elif kind == "close" and name in active:
            _open_index, body_start = active.pop(name)
            intervals.append((body_start, start, name))

    # Do not let one malformed, unclosed carrier poison the rest of the page.
    # It owns only the local text up to the next syntactic tag boundary.
    for name, (event_index, body_start) in active.items():
        body_end = (
            events[event_index + 1][0]
            if event_index + 1 < len(events)
            else source_length
        )
        intervals.append((body_start, body_end, name))
    return intervals


def _non_dom_excluded_reason(origin: dict[str, str]) -> str:
    return {
        "attribute": "attribute_value",
        "comment": "comment_value",
        "raw_text": "raw_text_value",
    }[origin["kind"]]


def scan_codec_relations(
    codec_html: str,
    samples: list,
    *,
    fields: list[str] | None = None,
) -> dict:
    """Relations still present in a codec, verified on every extractable sample.

    Production induction has already converted proven exact equal stored leaves to
    identity derives. Exact pairs can remain after an LLM edit or in a hand-authored
    codec; they and selected closed-vocabulary transforms are review signals.

    Read-only: a relation is reported only when it holds on ALL samples and the
    fields actually vary (a single sample proves nothing and is never reported).

    When ``fields`` is supplied, relation discovery is restricted before the
    combinatorial work begins while preserving the public "touches any named
    field" meaning.  This matters for embedded-state records whose flattened
    extraction can contain hundreds or thousands of scalar paths even though
    the codec itself has only a small number of holes.
    """
    sample_values, sample_reports = _sample_field_values(codec_html, samples)
    aligned = aligned_scalar_fields(sample_values)
    names = sorted(aligned)
    requested = {
        str(field).strip()
        for field in (fields or [])
        if str(field).strip()
    }
    focused = fields is not None
    selected_names = [name for name in names if name in requested]
    if not focused and len(names) > _UNFOCUSED_RELATION_FIELD_LIMIT:
        return {
            "status": "focused_fields_required",
            **_evidence_summary(sample_values, sample_reports),
            "field_count": len(names),
            "unfocused_field_limit": _UNFOCUSED_RELATION_FIELD_LIMIT,
            "instruction": (
                "Pass fields containing every named candidate in the possible "
                "equality or derive; do not use relation scanning as full-codec cleanup."
            ),
            "equal_pairs": [],
            "derive_candidates": [],
        }
    if focused:
        exact_pairs = sorted(
            {
                tuple(sorted((selected, candidate)))
                for selected in selected_names
                for candidate in names
                if selected != candidate
                and aligned[selected] == aligned[candidate]
            }
        )
    else:
        exact_pairs = list(exact_equal_pairs(sample_values))
    equal_pairs = [
        {"assert": "equal", "fields": [left, right], "verified_on": len(sample_values)}
        for left, right in exact_pairs
    ]
    derive_candidates = []
    unary = sorted(name for name, (lo, hi) in vocabulary().items() if (lo, hi) == (1, 1) and name != "identity")
    for target in names:
        sources = names if not focused or target in requested else selected_names
        for source in sources:
            if source == target or aligned[source] == aligned[target]:
                continue
            for fn in unary:
                spec = [fn, {"field": source}]
                if _relation_holds(spec, {source: aligned[source]}, aligned[target]):
                    derive_candidates.append({"field": target, "fn": spec, "fields": [source], "verified_on": len(sample_values)})
    derive_candidates.extend(
        _url_join_relation_candidates(
            aligned,
            names,
            requested=requested if focused else None,
            verified_on=len(sample_values),
        )
    )
    return {
        "status": "ok",
        **_evidence_summary(sample_values, sample_reports),
        "vocabulary": {name: list(arity) for name, arity in sorted(vocabulary().items())},
        "equal_pairs": equal_pairs,
        "derive_candidates": derive_candidates,
    }


def _url_join_relation_candidates(
    aligned: dict[str, tuple[str, ...]],
    names: list[str],
    *,
    requested: set[str] | None,
    verified_on: int,
) -> list[dict[str, object]]:
    """Find url_join relations from first-sample split indexes, then verify all.

    The old triple loop tried every target/base/path combination.  A valid
    ``url_join`` must split the first target value at one of its slash
    positions, so indexing canonical first-sample base/path values produces the
    identical candidate set without cubic work.
    """

    bases: dict[str, list[str]] = {}
    paths: dict[str, list[str]] = {}
    for name in names:
        first = aligned[name][0]
        bases.setdefault(first.rstrip("/"), []).append(name)
        paths.setdefault(first.lstrip("/"), []).append(name)

    out: list[dict[str, object]] = []
    for target in names:
        if not any("/" in value for value in aligned[target]):
            continue
        first_target = aligned[target][0]
        candidate_pairs: set[tuple[str, str]] = set()
        for index, character in enumerate(first_target):
            if character != "/":
                continue
            for base in bases.get(first_target[:index], []):
                for path in paths.get(first_target[index + 1 :], []):
                    if len({base, path, target}) != 3:
                        continue
                    if requested is not None and not ({base, path, target} & requested):
                        continue
                    candidate_pairs.add((base, path))
        for base, path in sorted(candidate_pairs):
            spec = ["url_join", {"field": base}, {"field": path}]
            if _relation_holds(
                spec,
                {base: aligned[base], path: aligned[path]},
                aligned[target],
            ):
                out.append(
                    {
                        "field": target,
                        "fn": spec,
                        "fields": [base, path],
                        "verified_on": verified_on,
                    }
                )
    return out


def _relation_holds(spec: list, sources: dict[str, tuple[str, ...]], expected: tuple[str, ...]) -> bool:
    for i, value in enumerate(expected):
        record = {name: values[i] for name, values in sources.items()}
        try:
            if evaluate(spec, record) != value:
                return False
        except Exception:
            return False
    return True


def _sample_field_values(codec_html: str, samples: list) -> tuple[list[dict[str, list[str]]], list[dict[str, object]]]:
    """Assert each sample once and retain every complete or partially extracted record."""
    plan = compile_codec_html(codec_html)
    out: list[dict[str, list[str]]] = []
    reports: list[dict[str, object]] = []
    for index, sample in enumerate(samples):
        html = sample if isinstance(sample, str) else str(sample.get("html") or sample.get("raw_html") or "")
        if not html.strip():
            reports.append({"index": index, "status": "blank_sample", "used": False, "field_count": 0})
            continue
        result = assert_extract(plan, html)
        values = _field_values(result.extracted)
        used = result.status == "ok" or bool(result.extracted)
        report: dict[str, object] = {
            "index": index,
            "status": result.status,
            "used": used,
            "field_count": len(values),
        }
        if result.drift:
            report["drift"] = [item.to_json() for item in result.drift[:3]]
        reports.append(report)
        if used:
            out.append(values)
    return out, reports


def _evidence_summary(sample_values: list[dict[str, list[str]]], reports: list[dict[str, object]]) -> dict:
    partial = [report for report in reports if report["used"] and report["status"] != "ok"]
    skipped = [report for report in reports if not report["used"]]
    return {
        "sample_count": len(sample_values),
        "input_sample_count": len(reports),
        "complete_sample_count": sum(report["status"] == "ok" for report in reports),
        "partial_sample_count": len(partial),
        "skipped_sample_count": len(skipped),
        "status_counts": dict(sorted(Counter(str(report["status"]) for report in reports).items())),
        "partial_samples": [_sample_report(report) for report in partial[:5]],
        "skipped_samples": [_sample_report(report) for report in skipped[:5]],
    }


def _sample_report(report: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in report.items() if key != "used"}


def _field_values(record: dict) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}

    def add(path: str, value: object) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                add(f"{path}.{key}" if path else str(key), item)
        elif isinstance(value, list):
            for item in value:
                add(path, item)
        elif value is not None:
            out.setdefault(path, []).append(str(value))

    add("", record)
    return out


def _value_head(values: list[str], limit: int = 5) -> list[str]:
    return list(dict.fromkeys(values))[:limit]


def _merged_meta(templates: list[Template], form_names: list[str]) -> dict:
    merged: dict = {}
    for name, t in zip(form_names, templates, strict=True):
        for key, value in (t.meta or {}).items():
            if key == "record_schema":
                continue
            if key == "record_asserts" and value:
                raise ValueError(
                    f"merge_page_codecs: form {name!r} has arm-local record_asserts "
                    "that cannot run on the merged root-oneof record"
                )
            if key not in merged or merged[key] == value:
                merged[key] = value
            elif isinstance(merged[key], dict) and isinstance(value, dict):
                conflicts = sorted(k for k in value if k in merged[key] and merged[key][k] != value[k])
                if conflicts:
                    raise ValueError(f"merge_page_codecs: form {name!r} conflicts on {key}: {conflicts}")
                merged[key] = {**merged[key], **value}
            elif isinstance(merged[key], list) and isinstance(value, list):
                merged[key] = merged[key] + [item for item in value if item not in merged[key]]
            else:
                raise ValueError(f"merge_page_codecs: form {name!r} conflicts on {key}")
    schemas = {
        name: t.meta["record_schema"]
        for name, t in zip(form_names, templates, strict=True)
        if isinstance(t.meta, dict) and t.meta.get("record_schema") is not None
    }
    if schemas:
        values = list(schemas.values())
        merged["record_schema"] = values[0] if all(v == values[0] for v in values) else {"oneof_forms": schemas}
    return merged


def _region_digest(t: Template) -> list[dict]:
    """One row per hole — stable address, kind, role hint, sample values, count — the LLM's view (§7.2)."""
    return _fields(t, (), _AddressCursor(), "")


def _fields(t: Template, path: tuple[str, ...], cursor: "_AddressCursor", base_address: str) -> list[dict]:
    out: list[dict] = []
    for part in t.parts:
        if isinstance(part, str):
            cursor.feed(part)
            continue
        h = part
        address = _address(base_address, cursor.current(), f"{h.kind}:{h.field}")
        out.append(_field(h, address=address, address_parts=cursor.current_parts(), path=(*path, h.field)))
    return out


class _AddressCursor:
    """Small structural address builder for the LLM digest.

    It consumes only literal HTML already present in the codec, so it is stable under
    field renames and item count changes. Segments are tag key + same-key sibling
    ordinal inside the current parent, matching the §7.2 durable address intent.
    """

    def __init__(self) -> None:
        self._stack: list[tuple[str, str, dict]] = []
        self._siblings: list[Counter[str]] = [Counter()]

    def feed(self, html: str) -> None:
        for tok in tokenize(html):
            if tok.kind == "open":
                segment, part = self._next_segment(tok)
                self._stack.append((tok.name, segment, part))
                self._siblings.append(Counter())
            elif tok.kind == "void":
                self._next_segment(tok)
            elif tok.kind == "close":
                self._close(tok.name)

    def current(self) -> str:
        return "/".join(segment for _, segment, _part in self._stack) or "document"

    def current_parts(self) -> list[dict]:
        return [dict(part) for _name, _segment, part in self._stack]

    def _next_segment(self, tok: Tok) -> tuple[str, dict]:
        key = tok.name + ("." + ".".join(tok.classes) if tok.classes else "")
        self._siblings[-1][key] += 1
        ordinal = self._siblings[-1][key]
        return f"{key}:{ordinal}", {
            "tag": tok.name,
            "classes": list(tok.classes),
            "sibling_index": ordinal,
            "key": key,
        }

    def _close(self, name: str) -> None:
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == name:
                del self._stack[index:]
                del self._siblings[index + 1:]
                return


def _address(base: str, scope: str, marker: str) -> str:
    prefix = "/".join(part for part in (base, scope) if part)
    return f"{prefix}#{marker}"


def _field(h: Hole, *, address: str, address_parts: list[dict], path: tuple[str, ...]) -> dict:
    out: dict = {
        "address": address,
        "address_parts": address_parts,
        "field": h.field,
        "field_path": ".".join(path),
        "kind": h.kind,
        "role": _role_hint(h),
        "presence": round(h.presence, 3),
        "assert_depth": h.assert_depth,
        "extract": h.extract,
        "stored": h.stored,
    }
    derived_from = _identity_source(h.derive)
    if derived_from is not None:
        out["derived_from"] = derived_from[:128]
    elif h.derive:
        out["derive_fn"] = str(h.derive[0])[:64]
    if h.kind == "var":
        out["content_kind"] = h.content_kind
        if h.samples:
            out["samples"] = list(h.samples[:3])          # data-forward LLM view
    if h.volatile:
        out["volatile"] = True
    if h.opaque:
        out["opaque"] = True
    if h.embedded:
        out["embedded"] = h.embedded
    if h.embedded_align:
        data_paths = list(h.embedded_align.get("data_paths", ()))
        constant_paths = sorted(h.embedded_align.get("constant", {}).keys())
        decode_paths = list(h.embedded_align.get("decode", ()))
        out["json_paths"] = {
            "data": data_paths,
            "constant": constant_paths,
            "decode": decode_paths,
            "tree": _json_path_tree(data_paths=data_paths, constant_paths=constant_paths, decode_paths=decode_paths),
        }
        ignored_paths = sorted(
            str(path)
            for path in h.embedded_align.get("ignored_paths", ()) or ()
            if str(path)
        )
        if ignored_paths:
            out["json_paths"]["ignored"] = ignored_paths
    if h.count is not None:
        out["count"] = {
            "observed_min": h.count[0],
            "observed_median": h.count[1],
            "observed_max": h.count[2],
            "min": h.min_count if h.min_count is not None else h.count[0],
            "max": h.max_count,
        }
    if h.item is not None:
        out["item_fields"] = _fields(h.item, (*path, "item"), _AddressCursor(), address + "/item")
    if h.body is not None:
        out["body_fields"] = _fields(h.body, (*path, "body"), _AddressCursor(), address + "/body")
    if h.arms:
        out["forms"] = [
            {"form": name, "fields": _fields(arm, (*path, name), _AddressCursor(), f"{address}/{name}")}
            for name, arm in h.arms
        ]
    return out


def _identity_source(spec: object) -> str | None:
    if (
        isinstance(spec, list)
        and len(spec) == 2
        and spec[0] == "identity"
        and isinstance(spec[1], dict)
        and spec[1].get("field")
    ):
        return str(spec[1]["field"])
    return None


def _role_hint(h: Hole) -> str:
    field = h.field.lower()
    if h.kind == "iter":
        return "repeated_group"
    if h.kind == "opt":
        return "optional_region"
    if h.kind == "scope":
        return "assert_scope"
    if h.kind == "oneof":
        return "form_variants"
    if h.embedded:
        return "json_carrier"
    if h.volatile:
        return "volatile"
    if h.opaque:
        return "opaque"
    if h.derive is not None:
        return "derived_assert"
    if field in {"title", "h1"} or "title" in field:
        return "title"
    if "price" in field or "amount" in field:
        return "price"
    if "url" in field or "href" in field or "link" in field:
        return "url"
    if "img" in field or "image" in field or "src" in field:
        return "image"
    if h.content_kind == "rich_html":
        return "rich_text"
    return "value"


def _json_path_tree(*, data_paths: list[str], constant_paths: list[str], decode_paths: list[str]) -> dict:
    root: dict = {}
    for path in data_paths:
        _json_tree_add(root, path, "data")
    for path in constant_paths:
        _json_tree_add(root, path, "constant")
    for path in decode_paths:
        _json_tree_add(root, path, "decode")
    return root


def _json_tree_add(root: dict, path: str, role: str) -> None:
    cur = root
    for part in _json_path_parts(path):
        cur = cur.setdefault(part, {})
    roles = cur.setdefault("_roles", [])
    if role not in roles:
        roles.append(role)


def _json_path_parts(path: str) -> list[str]:
    out: list[str] = []
    for segment in str(path).replace("~", ".~.").split("."):
        segment = segment.strip()
        if not segment:
            continue
        while "[" in segment:
            head, rest = segment.split("[", 1)
            if head:
                out.append(head)
            index, tail = rest.split("]", 1)
            out.append(f"[{index}]")
            segment = tail.lstrip(".")
        if segment:
            out.append(segment)
    return out


def _sample_record(t: Template) -> dict:
    record: dict[str, object] = {}
    for h in t.holes():
        if h.kind == "iter":
            record[h.field] = [_sample_record(h.item)] if h.item is not None else []
        elif h.kind == "opt":
            record[h.field] = _sample_record(h.body) if h.body is not None else {}
        elif h.kind == "scope":
            record.update(_sample_record(h.body) if h.body is not None else {})
        elif h.kind == "oneof":
            name, arm = h.arms[0] if h.arms else ("", None)
            record[h.field] = {"form": name, **(_sample_record(arm) if arm is not None else {})}
        elif h.stored and not h.opaque:
            record[h.field] = h.samples[0] if h.samples else _sample_value(h)
    return record


def _sample_value(h: Hole) -> str:
    if h.volatile:
        return ""
    if h.content_kind == "rich_html":
        return ""
    return h.field
