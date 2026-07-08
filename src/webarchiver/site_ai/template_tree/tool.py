"""LLM-callable surface for the codec engine (§7.2).

``induce_page_codec`` returns the codec.html artifact plus a per-hole region digest
(field, kind, presence, sample values) for the model to read and edit; ``assert_codec``
eats an edited codec.html and reports drift against one page — the agent's edit→check
loop; ``render_codec_preview`` gives a readable render of the artifact;
``merge_page_codecs`` mechanically wraps page-form codecs into one root oneof;
``profile_codec_holes`` / ``scan_codec_relations`` report per-hole value evidence and
per-sample-verified relation candidates — read-only measurements, the value judgments
(volatile/opaque/derive/equal, §5.5 U11) stay with the LLM. Pure functions over
samples; DB/storage plumbing stays in site_ai.tools.
"""

from __future__ import annotations

from collections import Counter

from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.derive import evaluate, vocabulary
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.lex import Tok, tokenize
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.safety import value_profile


def induce_page_codec(samples: list[dict], *, page_type: str | None = None) -> dict:
    """Induce templates and return the codec.html artifact + a region digest the LLM edits (§7.2)."""
    templates = induce(samples)
    if not templates:
        return {"status": "no_template", "reason": "no_parseable_samples", "sample_count": len(samples)}
    chosen = next((t for t in templates if t.page_type == page_type), templates[0])
    return {
        "status": "ok",
        "page_type_count": len(templates),
        "codec_html": to_codec_html(chosen),
        "region_digest": _region_digest(chosen),
        "samples_used": chosen.sample_count,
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
    """Mechanically wrap page-form codecs into one root-oneof codec (§4.3-⑨).

    Deterministic assembly only — whether to merge and how the forms are named is
    the LLM's call. Contract meta merges key-by-key; a conflicting value for the
    same key is an error, never a silent pick. Differing record schemas are the
    point of multi-form pages, so they nest under ``record_schema.oneof_forms``.
    """
    if len(codecs) != len(form_names):
        raise ValueError("merge_page_codecs: codecs and form_names must have the same length")
    if len(codecs) < 2:
        raise ValueError("merge_page_codecs: merging requires at least two codecs")
    if len(set(form_names)) != len(form_names):
        raise ValueError("merge_page_codecs: form names must be unique")
    templates = [from_codec_html(codec) for codec in codecs]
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
        "codec_html": to_codec_html(merged),
        "form_names": list(form_names),
        "region_digest": _region_digest(merged),
    }


def profile_codec_holes(codec_html: str, samples: list) -> dict:
    """Per-hole value evidence over matching live samples (§5.5): presence,
    distinct counts, and the raw measurements behind is_volatile (entropy,
    charset mix, URL shape).

    Read-only — whether a hole becomes {{@volatile:}} or opaque is the LLM's decision;
    this reports the quantities that decision needs, it never writes them."""
    sample_values, skipped = _sample_field_values(codec_html, samples)
    names = sorted({name for values in sample_values for name in values})
    holes = []
    for name in names:
        values = [v for values in sample_values for v in values.get(name, ())]
        non_blank = [v for v in values if v.strip()]
        holes.append({
            "field": name,
            "present_on": sum(1 for values in sample_values if any(v.strip() for v in values.get(name, ()))),
            "occurrences": len(values),
            "distinct": len(set(values)),
            "values": _value_head(non_blank),
            "profile": value_profile(non_blank),
        })
    return {
        "status": "ok",
        "sample_count": len(sample_values),
        "input_sample_count": len(samples),
        "skipped_sample_count": len(skipped),
        "skipped_samples": skipped[:5],
        "holes": holes,
    }


def scan_codec_relations(codec_html: str, samples: list) -> dict:
    """Cross-field relation candidates verified on every matching sample (§5.5):
    exact equal pairs, plus selected derive relations expressible in the closed
    vocabulary.

    Read-only — whether a candidate becomes a derive or record_asserts annotation is
    the LLM's decision. A relation is reported only when it holds on ALL samples and
    the fields actually vary (a single sample proves nothing and is never reported)."""
    sample_values, skipped = _sample_field_values(codec_html, samples)
    aligned = _aligned_scalar_fields(sample_values)
    names = sorted(aligned)
    equal_pairs = [
        {"assert": "equal", "fields": [left, right], "verified_on": len(sample_values)}
        for i, left in enumerate(names)
        for right in names[i + 1:]
        if aligned[left] == aligned[right]
    ]
    derive_candidates = []
    unary = sorted(name for name, (lo, hi) in vocabulary().items() if (lo, hi) == (1, 1) and name != "identity")
    for target in names:
        for source in names:
            if source == target or aligned[source] == aligned[target]:
                continue
            for fn in unary:
                spec = [fn, {"field": source}]
                if _relation_holds(spec, {source: aligned[source]}, aligned[target]):
                    derive_candidates.append({"field": target, "fn": spec, "fields": [source], "verified_on": len(sample_values)})
        if any("/" in value for value in aligned[target]):
            for base in names:
                for path in names:
                    if len({base, path, target}) != 3:
                        continue
                    spec = ["url_join", {"field": base}, {"field": path}]
                    if _relation_holds(spec, {base: aligned[base], path: aligned[path]}, aligned[target]):
                        derive_candidates.append({"field": target, "fn": spec, "fields": [base, path], "verified_on": len(sample_values)})
    return {
        "status": "ok",
        "sample_count": len(sample_values),
        "input_sample_count": len(samples),
        "skipped_sample_count": len(skipped),
        "skipped_samples": skipped[:5],
        "vocabulary": {name: list(arity) for name, arity in sorted(vocabulary().items())},
        "equal_pairs": equal_pairs,
        "derive_candidates": derive_candidates,
    }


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
    """Extract matching samples and group record values by dotted field path, per sample.

    Profile/scan tools are evidence tools for a specific authored codec. A sample
    that does not currently assert cleanly against that codec belongs in repair
    evidence, not in relation/volatile measurements, because it can erase real
    per-field alignments or invent coincidences.
    """
    plan = compile_codec_html(codec_html)
    out: list[dict[str, list[str]]] = []
    skipped: list[dict[str, object]] = []
    for index, sample in enumerate(samples):
        html = sample if isinstance(sample, str) else str(sample.get("html") or sample.get("raw_html") or "")
        if not html.strip():
            skipped.append({"index": index, "status": "blank_sample"})
            continue
        result = assert_extract(plan, html)
        if result.status != "ok":
            skipped.append({
                "index": index,
                "status": result.status,
                "drift": [item.to_json() for item in result.drift[:3]],
            })
            continue
        out.append(_field_values(result.extracted))
    return out, skipped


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


def _aligned_scalar_fields(per_sample: list[dict[str, list[str]]]) -> dict[str, tuple[str, ...]]:
    """Fields with exactly one non-blank value in every sample, varying across samples —
    the only shape a per-sample-verified relation can be claimed on (>= 2 samples)."""
    if len(per_sample) < 2:
        return {}
    out: dict[str, tuple[str, ...]] = {}
    for name in {name for values in per_sample for name in values}:
        columns = [values.get(name, []) for values in per_sample]
        if all(len(column) == 1 and column[0].strip() for column in columns):
            aligned = tuple(column[0] for column in columns)
            if len(set(aligned)) > 1:
                out[name] = aligned
    return out


def _merged_meta(templates: list[Template], form_names: list[str]) -> dict:
    merged: dict = {}
    for name, t in zip(form_names, templates, strict=True):
        for key, value in (t.meta or {}).items():
            if key == "record_schema":
                continue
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
    }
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
