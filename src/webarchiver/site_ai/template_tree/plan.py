"""Compiled codec plan cache keyed by artifact content (§5.1/§5.5).

The source artifact is immutable after promote, so runtime correctness should not
depend on path, mtime, or size. This module is the single cache boundary for
codec execution; richer anchor/JSON/render subplans can be added to ``Plan``
without changing package routing.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
from collections import Counter, OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from re import Pattern

from webarchiver.site_ai.template_tree.codec import from_codec_html
from webarchiver.site_ai.template_tree.canon import canon_literal
from webarchiver.site_ai.template_tree.derive import compile_spec as compile_derive_spec
from webarchiver.site_ai.template_tree.embedded import (
    DecodedProjectionTarget,
    ProjectionTarget,
    compile_decoded_projection_targets,
    compile_projection_targets,
)
from webarchiver.site_ai.template_tree.lex import tokenize
from webarchiver.site_ai.template_tree.model import Hole, Template

_DEFAULT_CAPACITY = 256
_CACHE: OrderedDict[str, "Plan"] = OrderedDict()
_LOCK = threading.RLock()
_MATCH_MODES = {"exact", "normalized", "numeric", "regex"}
_NUMERIC_TOL_RE = re.compile(r"\Anumeric(?:\s*(?:±|\+/-|\+-)\s*(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?))?\Z")


@dataclass(frozen=True, slots=True)
class AnchorPlan:
    canonical: str
    prefix: str
    unique_in_template: bool
    unique_in_scope: bool


@dataclass(frozen=True, slots=True)
class JsonCarrierPlan:
    field: str
    handler: str
    data_paths: tuple[str, ...]
    constant_values: tuple[tuple[str, object], ...]
    constant_paths: tuple[str, ...]
    decode_paths: tuple[str, ...]
    path_fields: tuple[tuple[str, str], ...] = ()
    string_parts: tuple[tuple[str, dict], ...] = ()
    volatile_paths: tuple[tuple[str, str], ...] = ()
    projection_targets: tuple[ProjectionTarget, ...] = ()
    decoded_projection_targets: tuple[DecodedProjectionTarget, ...] = ()

    def align_dict(self) -> dict[str, object]:
        return {
            "constant": dict(self.constant_values),
            "data_paths": list(self.data_paths),
            "decode": list(self.decode_paths),
            "path_fields": dict(self.path_fields),
            "string_parts": dict(self.string_parts),
            "volatile_paths": dict(self.volatile_paths),
        }


@dataclass(frozen=True, slots=True)
class VolatilePlan:
    field: str
    type: str
    spec: dict[str, object]
    pattern: Pattern[str] | None = None
    min_len: int | None = None
    max_len: int | None = None
    number_range: tuple[float, float] | None = None
    digits: int | None = None

    def shape_error(self, value: str) -> str | None:
        if self.type == "number":
            number = _number(value)
            if number is None:
                return "volatile_shape_mismatch"
            if self.number_range is not None:
                low, high = self.number_range
                if not (low <= number <= high):
                    return "volatile_shape_mismatch"
            if self.digits is not None and len(re.sub(r"\D", "", value)) != self.digits:
                return "volatile_shape_mismatch"
            return None
        if self.type != "string":
            return "volatile_shape_mismatch"
        if self.min_len is not None and len(value) < self.min_len:
            return "volatile_shape_mismatch"
        if self.max_len is not None and len(value) > self.max_len:
            return "volatile_shape_mismatch"
        if self.pattern is not None and self.pattern.fullmatch(value) is None:
            return "volatile_shape_mismatch"
        return None


@dataclass(frozen=True, slots=True)
class DerivePlan:
    field: str
    fn: list
    match: str
    policy: str
    evaluate: Callable[[dict], str]


@dataclass(frozen=True, slots=True)
class RecordAssertPlan:
    fields: tuple[str, ...]
    tol: str
    label: str


@dataclass(frozen=True, slots=True)
class RenderStep:
    kind: str
    value: str = ""
    field: str = ""
    hole_id: int = 0
    span_kind: str = ""
    child: tuple["RenderStep", ...] = ()
    arms: tuple[tuple[str, tuple["RenderStep", ...]], ...] = ()
    assert_depth: str = "deep"
    extract: bool = True


@dataclass(frozen=True, slots=True)
class Plan:
    digest: str
    source_kind: str
    template: Template
    anchors: dict[int, AnchorPlan]
    structure_skeletons: dict[int, tuple[tuple, ...]]
    json_carriers: dict[int, JsonCarrierPlan]
    volatiles: dict[str, VolatilePlan]
    derives: dict[str, DerivePlan]
    derives_by_hole: dict[int, DerivePlan]
    record_asserts: tuple[RecordAssertPlan, ...]
    render_ops: tuple[RenderStep, ...]

    @property
    def meta(self) -> dict:
        return self.template.meta

    @property
    def parts(self) -> list:
        return self.template.parts

    @property
    def page_type(self) -> str:
        return self.template.page_type

    @property
    def fields(self) -> dict:
        return self.template.fields

    def holes(self):
        return self.template.holes()

    def walk_holes(self):
        return self.template.walk_holes()

    def anchor_for(self, literal: str) -> AnchorPlan:
        cached = self.anchors.get(id(literal))
        if cached is not None:
            return cached
        canonical = canon_literal(literal)
        return AnchorPlan(canonical, canonical[:64], False, False)

    def structure_skeleton_for(self, hole: Hole) -> tuple[tuple, ...] | None:
        return self.structure_skeletons.get(id(hole))

    def json_carrier_for(self, hole: Hole) -> JsonCarrierPlan | None:
        return self.json_carriers.get(id(hole))

    def volatile_for(self, field: str) -> VolatilePlan | None:
        return self.volatiles.get(field)

    def derive_for(self, field: str) -> DerivePlan | None:
        return self.derives.get(field)

    def derive_for_hole(self, hole: Hole) -> DerivePlan | None:
        return self.derives_by_hole.get(id(hole))


def compile_codec_html(codec_html: str) -> Plan:
    return _compile("codec.html", codec_html, lambda: from_codec_html(codec_html))


def plan_digest(source_kind: str, source: str) -> str:
    data = source.encode("utf-8", errors="surrogateescape")
    return hashlib.sha256(source_kind.encode("utf-8") + b"\0" + data).hexdigest()


def plan_cache_info() -> dict[str, object]:
    with _LOCK:
        return {
            "capacity": _capacity(),
            "size": len(_CACHE),
            "digests": list(_CACHE.keys()),
        }


def clear_plan_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def _compile(source_kind: str, source: str, build) -> Plan:
    digest = plan_digest(source_kind, source)
    capacity = _capacity()
    if capacity <= 0:
        return _build_plan(digest, source_kind, build())
    with _LOCK:
        cached = _CACHE.get(digest)
        if cached is not None:
            _CACHE.move_to_end(digest)
            return cached
    plan = _build_plan(digest, source_kind, build())
    with _LOCK:
        cached = _CACHE.get(digest)
        if cached is not None:
            _CACHE.move_to_end(digest)
            return cached
        _CACHE[digest] = plan
        _CACHE.move_to_end(digest)
        while len(_CACHE) > capacity:
            _CACHE.popitem(last=False)
    return plan


def _build_plan(digest: str, source_kind: str, template: Template) -> Plan:
    _validate_authoring(template)
    anchors = _compile_anchors(template)
    derives, derives_by_hole = _compile_derives(template)
    return Plan(
        digest=digest,
        source_kind=source_kind,
        template=template,
        anchors=anchors,
        structure_skeletons=_compile_structure_skeletons(template),
        json_carriers=_compile_json_carriers(template),
        volatiles=_compile_volatiles(template),
        derives=derives,
        derives_by_hole=derives_by_hole,
        record_asserts=_compile_record_asserts(template),
        render_ops=_compile_render_ops(template.parts),
    )


def _validate_authoring(template: Template) -> None:
    if _first_literal_anchor(template) is None and _leading_oneof(template) is None:
        raise ValueError("codec template must contain at least one literal anchor")
    for hole in template.walk_holes():
        child = hole.item or hole.body
        if hole.kind == "iter" and child is not None and _leading_literal_anchor(child) is None:
            raise ValueError(f"iterator_unanchored: {hole.field}")
        if hole.kind == "opt" and child is not None and _leading_literal_anchor(child) is None:
            raise ValueError(f"optional_unanchored: {hole.field}")
        if hole.kind == "scope" and child is not None and _leading_literal_anchor(child) is None:
            raise ValueError(f"scope_unanchored: {hole.field}")
        if hole.kind == "oneof":
            if len(hole.arms or ()) < 2:
                raise ValueError(f"oneof_underpopulated: {hole.field}")
            for name, arm in hole.arms:
                if _leading_literal_anchor(arm) is None:
                    raise ValueError(f"oneof_arm_unanchored: {hole.field}.{name}")
    _validate_record_assert_authoring(template)


def _leading_oneof(template: Template) -> Hole | None:
    """The oneof hole opening the template, if nothing anchorable precedes it (§4.3-⑤)."""
    for part in template.parts:
        if isinstance(part, str):
            if canon_literal(part):
                return None
            continue
        return part if part.kind == "oneof" else None
    return None


def _first_literal_anchor(template: Template) -> str | None:
    for part in template.parts:
        if isinstance(part, str):
            anchor = canon_literal(part)
            if anchor:
                return anchor
    return None


def _leading_literal_anchor(template: Template) -> str | None:
    if not template.parts or not isinstance(template.parts[0], str):
        return None
    return canon_literal(template.parts[0]) or None


def _validate_record_assert_authoring(template: Template) -> None:
    specs = template.meta.get("record_asserts") if isinstance(template.meta, dict) else None
    if specs is None:
        return
    if not isinstance(specs, list):
        raise ValueError("record_asserts must be a list")
    known_fields = {"source_url", *_record_fields(template)}
    for spec in specs:
        if not isinstance(spec, dict) or spec.get("assert") != "equal":
            raise ValueError("record_asserts entries must be equal assertions")
        fields = tuple(str(field).strip() for field in spec.get("fields", ()) if str(field).strip())
        if len(fields) < 2:
            raise ValueError("record_asserts.equal requires at least two fields")
        missing = sorted(field for field in fields if field not in known_fields)
        if missing:
            raise ValueError(f"record_asserts reference unknown fields: {missing}")
        tol = str(spec.get("tol") or "exact")
        if not _valid_match_mode(tol):
            raise ValueError(f"record_asserts.tol is invalid: {tol}")


def _record_fields(template: Template) -> set[str]:
    fields: set[str] = set()
    for hole in template.holes():
        if hole.kind == "scope":
            if hole.body is not None and hole.extract and hole.assert_depth == "deep":
                fields.update(_record_fields(hole.body))
            continue
        if hole.kind != "scope" and hole.stored and not hole.opaque and not hole.volatile:
            if hole.embedded and isinstance(hole.embedded_align, dict):
                fields.update(_embedded_record_fields(hole))
            else:
                fields.add(hole.field)
    return fields


def _embedded_record_fields(hole: Hole) -> set[str]:
    align = hole.embedded_align if isinstance(hole.embedded_align, dict) else {}
    fields: set[str] = set()
    path_fields = align.get("path_fields") if isinstance(align.get("path_fields"), dict) else {}
    string_parts = align.get("string_parts") if isinstance(align.get("string_parts"), dict) else {}
    for path in align.get("data_paths", ()) or ():
        text = str(path)
        spec = string_parts.get(text)
        if isinstance(spec, dict):
            fields.update(str(chunk["field"]) for chunk in spec.get("chunks", []) if isinstance(chunk, dict) and chunk.get("field"))
        else:
            fields.add(str(path_fields.get(text) or f"{hole.field}.{text}"))
    return fields


def _valid_match_mode(value: str) -> bool:
    mode = str(value or "").strip()
    return mode in _MATCH_MODES or _NUMERIC_TOL_RE.fullmatch(mode) is not None


def _compile_anchors(template: Template) -> dict[int, AnchorPlan]:
    literals: list[tuple[int, str]] = []
    scoped: list[tuple[list[tuple[int, str]], Counter[str]]] = []
    _collect_literals(template.parts, literals, scoped)
    canonical = {ident: canon_literal(literal) for ident, literal in literals}
    counts = Counter(value[:64] for value in canonical.values() if value)
    scope_counts: dict[int, Counter[str]] = {}
    for scope_literals, local_counts in scoped:
        for ident, _literal in scope_literals:
            scope_counts[ident] = local_counts
    out: dict[int, AnchorPlan] = {}
    for ident, value in canonical.items():
        if not value:
            continue
        prefix = value[:64]
        out[ident] = AnchorPlan(
            value,
            prefix,
            counts[prefix] == 1,
            scope_counts.get(ident, Counter())[prefix] == 1,
        )
    return out


def _collect_literals(parts: list, out: list[tuple[int, str]], scoped: list[tuple[list[tuple[int, str]], Counter[str]]]) -> None:
    local: list[tuple[int, str]] = []
    for part in parts:
        if isinstance(part, str):
            item = (id(part), part)
            out.append(item)
            if canon_literal(part):
                local.append(item)
            continue
        for child in part.subtemplates():
            _collect_literals(child.parts, out, scoped)
    scoped.append((local, Counter(canon_literal(literal)[:64] for _ident, literal in local)))


def _compile_structure_skeletons(template: Template) -> dict[int, tuple[tuple, ...]]:
    out: dict[int, tuple[tuple, ...]] = {}
    for hole in template.walk_holes():
        if hole.kind == "scope" and hole.assert_depth == "structure" and hole.body is not None:
            out[id(hole)] = _tag_skeleton(_literal_html(hole.body.parts))
    return out


def _compile_json_carriers(template: Template) -> dict[int, JsonCarrierPlan]:
    out: dict[int, JsonCarrierPlan] = {}
    for hole in _active_holes(template):
        if not hole.embedded:
            continue
        align = hole.embedded_align if isinstance(hole.embedded_align, dict) else {}
        constants = align.get("constant") if isinstance(align.get("constant"), dict) else {}
        out[id(hole)] = JsonCarrierPlan(
            field=hole.field,
            handler=hole.embedded,
            data_paths=tuple(str(item) for item in align.get("data_paths", ()) or ()),
            constant_values=tuple((str(path), value) for path, value in constants.items()),
            constant_paths=tuple(str(item) for item in constants),
            decode_paths=tuple(str(item) for item in align.get("decode", ()) or ()),
            path_fields=tuple((str(path), str(field)) for path, field in (align.get("path_fields") or {}).items())
            if isinstance(align.get("path_fields"), dict) else (),
            string_parts=tuple((str(path), dict(spec)) for path, spec in (align.get("string_parts") or {}).items())
            if isinstance(align.get("string_parts"), dict) else (),
            volatile_paths=tuple((str(path), str(field)) for path, field in (align.get("volatile_paths") or {}).items())
            if isinstance(align.get("volatile_paths"), dict) else (),
            projection_targets=compile_projection_targets(align),
            decoded_projection_targets=compile_decoded_projection_targets(align),
        )
    return out


def _compile_volatiles(template: Template) -> dict[str, VolatilePlan]:
    specs = template.meta.get("volatiles") if isinstance(template.meta, dict) else None
    authored = specs if isinstance(specs, dict) else {}
    out: dict[str, VolatilePlan] = {}
    for field in sorted(_volatile_fields(template)):
        spec = dict(authored.get(field) or {"type": "string"})
        out[field] = _volatile_plan(field, spec)
    return out


def _volatile_fields(template: Template) -> set[str]:
    fields: set[str] = set()
    for hole in _active_holes(template):
        if hole.volatile:
            fields.add(hole.field)
        align = hole.embedded_align if isinstance(hole.embedded_align, dict) else {}
        volatile_paths = align.get("volatile_paths") if isinstance(align.get("volatile_paths"), dict) else {}
        fields.update(str(field) for field in volatile_paths.values() if str(field))
    return fields


def _compile_derives(template: Template) -> tuple[dict[str, DerivePlan], dict[int, DerivePlan]]:
    authored = template.meta.get("derives") if isinstance(template.meta, dict) else None
    rules = authored if isinstance(authored, dict) else {}
    by_field: dict[str, DerivePlan] = {}
    by_hole: dict[int, DerivePlan] = {}
    for hole in _active_derive_holes(template):
        rule = rules.get(hole.field) if isinstance(rules.get(hole.field), dict) else {}
        fn = hole.derive
        plan = DerivePlan(
            field=hole.field,
            fn=fn,
            match=str(rule.get("match") or "exact"),
            policy=str(rule.get("on_fail") or "hard_fail"),
            evaluate=compile_derive_spec(fn),
        )
        by_hole[id(hole)] = plan
        by_field.setdefault(hole.field, plan)
    return by_field, by_hole


def _active_derive_holes(template: Template):
    for hole in _active_holes(template):
        if hole.derive is not None:
            yield hole


def _derives_are_active_inside(hole: Hole) -> bool:
    return hole.kind != "scope" or hole.assert_depth == "deep"


def _active_holes(template: Template):
    for hole in template.holes():
        yield hole
        if not _derives_are_active_inside(hole):
            continue
        for child in hole.subtemplates():
            yield from _active_holes(child)


def _compile_record_asserts(template: Template) -> tuple[RecordAssertPlan, ...]:
    specs = template.meta.get("record_asserts") if isinstance(template.meta, dict) else None
    if not isinstance(specs, list):
        return ()
    out: list[RecordAssertPlan] = []
    for spec in specs:
        if not isinstance(spec, dict) or spec.get("assert") != "equal":
            continue
        fields = tuple(str(field) for field in spec.get("fields", ()) if str(field))
        if len(fields) < 2:
            continue
        out.append(RecordAssertPlan(fields=fields, tol=str(spec.get("tol") or "exact"), label="=".join(fields)))
    return tuple(out)


def _compile_render_ops(parts: list) -> tuple[RenderStep, ...]:
    out: list[RenderStep] = []
    for part in parts:
        if isinstance(part, str):
            out.append(RenderStep(kind="literal", value=part))
            continue
        if part.opaque:
            out.append(RenderStep(kind="opaque", field=part.field, hole_id=id(part), span_kind="opaque"))
        elif part.kind == "iter":
            out.append(RenderStep(
                kind="iter",
                field=part.field,
                hole_id=id(part),
                child=_compile_render_ops(part.item.parts if part.item is not None else []),
            ))
        elif part.kind == "opt":
            out.append(RenderStep(
                kind="opt",
                field=part.field,
                hole_id=id(part),
                child=_compile_render_ops(part.body.parts if part.body is not None else []),
            ))
        elif part.kind == "scope":
            out.append(RenderStep(
                kind="scope",
                field=part.field,
                hole_id=id(part),
                span_kind="scope",
                child=_compile_render_ops(part.body.parts if part.body is not None else []),
                assert_depth=part.assert_depth,
                extract=part.extract,
            ))
        elif part.kind == "oneof":
            out.append(RenderStep(
                kind="oneof",
                field=part.field,
                hole_id=id(part),
                arms=tuple((name, _compile_render_ops(arm.parts)) for name, arm in part.arms or ()),
            ))
        else:
            out.append(RenderStep(kind="field", field=part.field, hole_id=id(part), span_kind=_render_span_kind(part)))
    return tuple(out)


def _render_span_kind(hole: Hole) -> str:
    if hole.embedded:
        return "embedded"
    if hole.volatile:
        return "volatile"
    if hole.default:
        return "default"
    if hole.derive is not None:
        return "derive"
    return "hole"


def _volatile_plan(field: str, spec: dict[str, object]) -> VolatilePlan:
    typ = str(spec.get("type") or "string")
    pattern = _volatile_pattern(str(spec.get("charset") or "")) if typ == "string" else None
    rng = spec.get("range", spec.get("value_range"))
    return VolatilePlan(
        field=field,
        type=typ,
        spec=spec,
        pattern=pattern,
        min_len=spec.get("min_len") if isinstance(spec.get("min_len"), int) else None,
        max_len=spec.get("max_len") if isinstance(spec.get("max_len"), int) else None,
        number_range=_number_range(rng),
        digits=spec.get("digits") if isinstance(spec.get("digits"), int) and spec.get("digits") >= 0 else None,
    )


def _volatile_pattern(charset: str) -> Pattern[str] | None:
    if charset == "hex":
        return re.compile(r"[0-9A-Fa-f]+")
    if charset in {"token", "base64"}:
        return re.compile(r"[A-Za-z0-9_\-+/=.:]+")
    if charset in {"digit", "digits"}:
        return re.compile(r"[0-9]+")
    return None


def _number_range(value: object) -> tuple[float, float] | None:
    if not isinstance(value, list) or len(value) != 2:
        return None
    low = _number(value[0])
    high = _number(value[1])
    if low is None or high is None:
        return None
    return (low, high)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def _literal_html(parts: list) -> str:
    out: list[str] = []
    for part in parts:
        if isinstance(part, str):
            out.append(part)
            continue
        for child in part.subtemplates():
            out.append(_literal_html(child.parts))
    return "".join(out)


def _tag_skeleton(html: str) -> tuple[tuple, ...]:
    return tuple(tok.key for tok in tokenize(html) if tok.kind in {"open", "close", "void"})


def _capacity() -> int:
    try:
        value = int(os.environ.get("WEBARCHIVER_CODEC_PLAN_CACHE_SIZE", "") or _DEFAULT_CAPACITY)
    except ValueError:
        return _DEFAULT_CAPACITY
    return max(0, value)
