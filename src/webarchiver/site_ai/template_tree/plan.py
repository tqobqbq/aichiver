"""Compile codec bytes into immutable plans cached by content digest.

Paths, mtimes, and file naming never affect execution. Richer anchor, JSON, or
render subplans can be added to ``Plan`` without changing the file format.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import threading
from collections import Counter, OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from re import Pattern

from webarchiver.site_ai.template_tree.codec import from_codec_html
from webarchiver.site_ai.template_tree.canon import (
    AnchorPattern,
    TagAnchor,
    anchor_pattern,
    canon_literal,
    canonicalize,
)
from webarchiver.site_ai.template_tree.derive import compile_spec as compile_derive_spec
from webarchiver.site_ai.template_tree.embedded import (
    DecodedProjectionTarget,
    ProjectionTarget,
    compile_decoded_projection_targets,
    compile_projection_targets,
    handler_names,
    validate_alignment,
)
from webarchiver.site_ai.template_tree.lex import tokenize
from webarchiver.site_ai.template_tree.model import ASSERT_DEPTH_VALUES, Hole, Template
from webarchiver.site_ai.template_tree.record_addresses import (
    validate_stored_record_addresses,
)

_DEFAULT_CAPACITY = 256
_CACHE: OrderedDict[str, "Plan"] = OrderedDict()
_LOCK = threading.RLock()
_MATCH_MODES = {"exact", "normalized", "numeric", "regex"}
_DERIVE_RULE_KEYS = frozenset({"fn", "match", "on_fail"})
_DERIVE_POLICIES = frozenset({"hard_fail", "fallback_store", "warn", "re_derive"})
_VOLATILE_SPEC_KEYS = frozenset(
    {"type", "charset", "min_len", "max_len", "digits", "range", "value_range"}
)
_VOLATILE_TYPES = frozenset({"string", "number"})
_VOLATILE_CHARSETS = frozenset({"hex", "token", "base64", "digit", "digits"})
_NUMERIC_TOL_RE = re.compile(r"\Anumeric(?:\s*(?:±|\+/-|\+-)\s*(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?))?\Z")


@dataclass(frozen=True, slots=True)
class AnchorPlan:
    canonical: str
    prefix: str
    unique_in_template: bool
    unique_in_scope: bool
    pattern: AnchorPattern | None = None


@dataclass(frozen=True, slots=True)
class DynamicAttributePlan:
    name: str
    fixed_value: str | None
    pattern: Pattern[str] | None
    captures: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class DynamicTagPattern:
    kind: str
    name: str
    attrs: tuple[DynamicAttributePlan, ...]


DynamicAnchorPattern = tuple[str | TagAnchor | DynamicTagPattern, ...]


@dataclass(frozen=True, slots=True)
class DynamicAnchorPlan:
    parts: tuple[str | Hole, ...]
    holes: tuple[Hole, ...]
    pattern: DynamicAnchorPattern

    @property
    def part_count(self) -> int:
        return len(self.parts)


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
    separator: tuple["RenderStep", ...] = ()
    arms: tuple[tuple[str, tuple["RenderStep", ...]], ...] = ()
    assert_depth: str = "deep"
    extract: bool = True


@dataclass(frozen=True, slots=True)
class Plan:
    digest: str
    source_kind: str
    template: Template
    anchors: dict[int, AnchorPlan]
    dynamic_anchors: dict[int, DynamicAnchorPlan]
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
        return AnchorPlan(canonical, canonical[:64], False, False, anchor_pattern(literal))

    def dynamic_anchor_for(self, literal: str) -> DynamicAnchorPlan | None:
        return self.dynamic_anchors.get(id(literal))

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


def compile_codec_html(codec_html: str, *, cache: bool = True) -> Plan:
    return _compile("codec.html", codec_html, lambda: from_codec_html(codec_html), cache=cache)


def compile_template(template: Template) -> Plan:
    """Compile an already-built runtime template without serialization or caching."""
    source = repr(template)
    return _build_plan(plan_digest("template", source), "template", template, validate_authoring=False)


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


def _compile(source_kind: str, source: str, build, *, cache: bool = True) -> Plan:
    digest = plan_digest(source_kind, source)
    if not cache:
        return _build_plan(digest, source_kind, build())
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


def _build_plan(
    digest: str,
    source_kind: str,
    template: Template,
    *,
    validate_authoring: bool = True,
) -> Plan:
    if validate_authoring:
        _validate_authoring(template)
    anchors = _compile_anchors(template)
    derives, derives_by_hole = _compile_derives(template)
    return Plan(
        digest=digest,
        source_kind=source_kind,
        template=template,
        anchors=anchors,
        dynamic_anchors=_compile_dynamic_anchors(template),
        structure_skeletons=_compile_structure_skeletons(template),
        json_carriers=_compile_json_carriers(template),
        volatiles=_compile_volatiles(template),
        derives=derives,
        derives_by_hole=derives_by_hole,
        record_asserts=_compile_record_asserts(template),
        render_ops=_compile_render_ops(template.parts),
    )


def _validate_authoring(template: Template) -> None:
    validate_stored_record_addresses(template)
    if _first_literal_anchor(template) is None and _leading_oneof(template) is None:
        raise ValueError("codec template must contain at least one literal anchor")
    for hole in template.walk_holes():
        _validate_hole_role(hole)
        child = hole.item or hole.body
        if hole.kind == "iter" and child is not None and _leading_literal_anchor(child) is None:
            raise ValueError(f"iterator_unanchored: {hole.field}")
        if hole.kind == "iter":
            minimum = (
                hole.min_count
                if hole.min_count is not None
                else hole.count[0]
                if hole.count is not None
                else 1
            )
            maximum = hole.max_count
            if minimum < 0:
                raise ValueError(f"invalid iterator min_count for {hole.field}: {minimum}")
            if maximum is not None and maximum < 0:
                raise ValueError(f"invalid iterator max_count for {hole.field}: {maximum}")
            if maximum is not None and maximum < minimum:
                raise ValueError(
                    f"iterator max_count must be >= min_count for {hole.field}"
                )
        if (
            hole.kind == "iter"
            and hole.separator is not None
            and _leading_literal_anchor(hole.separator) is None
        ):
            raise ValueError(f"iterator_separator_unanchored: {hole.field}")
        if hole.kind == "opt" and child is not None and _leading_literal_anchor(child) is None:
            raise ValueError(f"optional_unanchored: {hole.field}")
        if hole.kind == "scope" and child is not None and _leading_literal_anchor(child) is None:
            raise ValueError(f"scope_unanchored: {hole.field}")
        if hole.kind == "scope" and hole.assert_depth not in ASSERT_DEPTH_VALUES:
            raise ValueError(
                f"invalid scope assert_depth for {hole.field}: {hole.assert_depth}"
            )
        if hole.kind == "scope" and not isinstance(hole.extract, bool):
            raise ValueError(f"invalid scope extract flag for {hole.field}: {hole.extract}")
        if hole.kind == "oneof":
            if len(hole.arms or ()) < 2:
                raise ValueError(f"oneof_underpopulated: {hole.field}")
            for name, arm in hole.arms:
                if _leading_literal_anchor(arm) is None:
                    raise ValueError(f"oneof_arm_unanchored: {hole.field}.{name}")
                if "form" in stored_record_fields(arm):
                    raise ValueError(
                        "oneof arm field collides with reserved discriminator: "
                        f"{hole.field}.{name}.form"
                    )
    _validate_record_assert_authoring(template)
    _validate_default_authoring(template)
    _validate_embedded_authoring(template)


def _validate_hole_role(hole: Hole) -> None:
    roles = {
        "default": hole.default,
        "derive": hole.derive is not None,
        "embedded": hole.embedded is not None,
        "opaque": hole.opaque,
        "volatile": hole.volatile,
    }
    active = sorted(name for name, enabled in roles.items() if enabled)
    if len(active) > 1:
        raise ValueError(f"hole {hole.field} has conflicting roles: {active}")
    if active and hole.kind != "var":
        raise ValueError(
            f"{active[0]} role is only valid for ordinary holes: {hole.field}"
        )
    if hole.embedded is not None and hole.content_kind != "rich_html":
        raise ValueError(f"embedded hole must carry rich_html: {hole.field}")


def _validate_default_authoring(template: Template) -> None:
    meta = template.meta if isinstance(template.meta, dict) else {}
    defaults = meta.get("defaults")
    if defaults is not None:
        if not isinstance(defaults, dict):
            raise ValueError("defaults must be an object")
        default_fields = {
            hole.field for hole in template.walk_holes() if hole.default
        }
        dangling = sorted(set(defaults) - default_fields)
        if dangling:
            raise ValueError(f"defaults reference fields without default holes: {dangling}")


def _validate_embedded_authoring(template: Template) -> None:
    known_handlers = handler_names()
    for hole in _active_holes(template):
        if hole.embedded is None:
            if hole.embedded_align is not None:
                raise ValueError(
                    f"embedded alignment has no handler for {hole.field}"
                )
            continue
        if hole.embedded not in known_handlers:
            raise ValueError(
                f"unknown embedded handler for {hole.field}: {hole.embedded}"
            )
        try:
            validate_alignment(hole.embedded_align)
        except ValueError as exc:
            raise ValueError(f"invalid embedded alignment for {hole.field}: {exc}") from exc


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
    known_fields = {"source_url", *stored_record_fields(template)}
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


def stored_record_fields(template: Template) -> set[str]:
    """Return fields stored in this template's current record frame."""

    fields: set[str] = set()
    for hole in template.holes():
        if hole.kind == "scope":
            if hole.body is not None and hole.extract and hole.assert_depth == "deep":
                fields.update(stored_record_fields(hole.body))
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
    scoped: list[list[tuple[int, str]]] = []
    partial_tag_tails: set[int] = set()
    _collect_literals(template.parts, literals, scoped, partial_tag_tails)
    literal_by_ident = dict(literals)
    canonical = {
        ident: canon_literal(literal, partial_tag_tail=ident in partial_tag_tails)
        for ident, literal in literal_by_ident.items()
    }
    counts = Counter(value[:64] for value in canonical.values() if value)
    scope_counts: dict[int, Counter[str]] = {}
    for scope_literals in scoped:
        local_counts = Counter(canonical[ident][:64] for ident, _literal in scope_literals if canonical[ident])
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
            None if ident in partial_tag_tails else anchor_pattern(literal_by_ident[ident]),
        )
    return out


def _compile_dynamic_anchors(template: Template) -> dict[int, DynamicAnchorPlan]:
    out: dict[int, DynamicAnchorPlan] = {}

    def visit(current: Template) -> None:
        _compile_dynamic_anchors_in_parts(current.parts, out)
        for hole in current.holes():
            for child in hole.subtemplates():
                visit(child)

    visit(template)
    return out


def _compile_dynamic_anchors_in_parts(parts: list, out: dict[int, DynamicAnchorPlan]) -> None:
    state = (False, "")
    run_start: int | None = None
    for index, part in enumerate(parts):
        if isinstance(part, str):
            state = _tag_fragment_state(part, state)
            if run_start is not None and not state[0]:
                candidate = tuple(parts[run_start:index + 1])
                compiled = _compile_dynamic_anchor(candidate)
                if compiled is not None:
                    out[id(candidate[0])] = compiled
                run_start = None
            continue
        if state[0] and run_start is None and index > 0 and isinstance(parts[index - 1], str):
            run_start = index - 1


def _compile_dynamic_anchor(parts: tuple) -> DynamicAnchorPlan | None:
    if not parts or not isinstance(parts[0], str) or not isinstance(parts[-1], str):
        return None
    holes = tuple(part for part in parts if not isinstance(part, str))
    if not holes or any(not _dynamic_attribute_hole(hole) for hole in holes):
        return None

    literal_text = "".join(part for part in parts if isinstance(part, str))
    marker_prefix = "__wa_attr_hole_"
    while marker_prefix in literal_text:
        marker_prefix = "_" + marker_prefix
    markers = tuple(f"{marker_prefix}{index}__" for index in range(len(holes)))
    marker_to_capture = {marker: index for index, marker in enumerate(markers)}
    source: list[str] = []
    hole_index = 0
    for part in parts:
        if isinstance(part, str):
            source.append(part)
        else:
            source.append(markers[hole_index])
            hole_index += 1
    synthetic = "".join(source)
    pattern = _compile_dynamic_anchor_pattern(synthetic, marker_to_capture)
    if pattern is None:
        return None
    return DynamicAnchorPlan(parts=parts, holes=holes, pattern=pattern)


def _dynamic_attribute_hole(hole: Hole) -> bool:
    return (
        hole.kind == "var"
        and hole.content_kind == "atomic"
        and hole.embedded is None
        and not hole.opaque
        and hole.item is None
        and hole.separator is None
        and hole.body is None
        and not hole.arms
    )


def _compile_dynamic_anchor_pattern(
    source: str,
    marker_to_capture: dict[str, int],
) -> DynamicAnchorPattern | None:
    canon = canonicalize(source)
    text = canon.to_text()
    pattern: list[str | TagAnchor | DynamicTagPattern] = []
    found = [0] * len(marker_to_capture)
    cursor = 0
    for token in canon.depth.tokens:
        raw = source[token.raw_start:token.raw_end]
        if not token.name or not raw.rstrip().endswith(">") or token.attrs is None:
            return None
        if token.canon_start > cursor:
            _append_dynamic_pattern_text(pattern, text[cursor:token.canon_start])
        lexical = tokenize(raw)
        if len(lexical) != 1:
            return None
        attrs = lexical[0].attrs
        if len({name for name, _value, _quote in attrs}) != len(attrs):
            return None
        compiled_attrs: list[DynamicAttributePlan] = []
        dynamic = False
        for name, value, _quote in attrs:
            compiled = _compile_dynamic_attribute(name, value, marker_to_capture, found)
            if compiled is None:
                return None
            compiled_attrs.append(compiled)
            dynamic = dynamic or bool(compiled.captures)
        if dynamic:
            if token.kind not in {"open", "void"}:
                return None
            pattern.append(DynamicTagPattern(token.kind, token.name, tuple(compiled_attrs)))
        else:
            pattern.append(TagAnchor(token.kind, token.name, token.attrs))
        cursor = token.canon_end
    if cursor < len(text):
        _append_dynamic_pattern_text(pattern, text[cursor:])
    if not pattern or any(count != 1 for count in found):
        return None
    return tuple(pattern)


def _compile_dynamic_attribute(
    name: str,
    value: str,
    marker_to_capture: dict[str, int],
    found: list[int],
) -> DynamicAttributePlan | None:
    marker_re = re.compile("|".join(re.escape(marker) for marker in marker_to_capture))
    matches = list(marker_re.finditer(value))
    if not matches:
        return DynamicAttributePlan(name, value, None)
    if any(left.end() == right.start() for left, right in zip(matches, matches[1:])):
        return None
    pieces = [r"\A"]
    captures: list[int] = []
    cursor = 0
    for match in matches:
        pieces.append(re.escape(value[cursor:match.start()]))
        pieces.append("(.*?)")
        capture = marker_to_capture[match.group(0)]
        captures.append(capture)
        found[capture] += 1
        cursor = match.end()
    pieces.append(re.escape(value[cursor:]))
    pieces.append(r"\Z")
    return DynamicAttributePlan(name, None, re.compile("".join(pieces), re.S), tuple(captures))


def _append_dynamic_pattern_text(pattern: list, text: str) -> None:
    if not text:
        return
    if pattern and isinstance(pattern[-1], str):
        pattern[-1] += text
    else:
        pattern.append(text)


def _collect_literals(
    parts: list,
    out: list[tuple[int, str]],
    scoped: list[list[tuple[int, str]]],
    partial_tag_tails: set[int],
    state: tuple[bool, str] = (False, ""),
) -> None:
    local: list[tuple[int, str]] = []
    for part in parts:
        if isinstance(part, str):
            item = (id(part), part)
            out.append(item)
            if state[0]:
                partial_tag_tails.add(id(part))
            if canon_literal(part, partial_tag_tail=state[0]):
                local.append(item)
            state = _tag_fragment_state(part, state)
            continue
        for child in part.subtemplates():
            _collect_literals(child.parts, out, scoped, partial_tag_tails, state)
    scoped.append(local)


def _tag_fragment_state(text: str, state: tuple[bool, str]) -> tuple[bool, str]:
    inside, quote = state
    for char in text:
        if not inside:
            if char == "<":
                inside = True
            continue
        if quote:
            if char == quote:
                quote = ""
        elif char in {'"', "'"}:
            quote = char
        elif char == ">":
            inside = False
    return inside, quote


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
        if not align:
            continue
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
    if specs is not None and not isinstance(specs, dict):
        raise ValueError("volatiles must be an object")
    authored = specs or {}
    fields = _volatile_fields(template)
    dangling = sorted(set(authored) - fields)
    if dangling:
        raise ValueError(f"volatiles reference fields without volatile holes: {dangling}")
    out: dict[str, VolatilePlan] = {}
    for field in sorted(fields):
        raw = authored.get(field)
        if raw is not None and not isinstance(raw, dict):
            raise ValueError(f"volatile specification for {field} must be an object")
        spec = dict(raw or {"type": "string"})
        _validate_volatile_spec(field, spec)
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
    if authored is not None and not isinstance(authored, dict):
        raise ValueError("derives must be an object")
    rules = authored or {}
    holes = list(_active_derive_holes(template))
    fields = {hole.field for hole in holes}
    dangling = sorted(set(rules) - fields)
    if dangling:
        raise ValueError(f"derives reference fields without derive holes: {dangling}")
    for field, rule in rules.items():
        if not isinstance(rule, dict):
            raise ValueError(f"derive rule for {field} must be an object")
        unknown = sorted(set(rule) - _DERIVE_RULE_KEYS)
        if unknown:
            raise ValueError(f"derive rule for {field} has unknown key(s): {unknown}")
        match = str(rule.get("match") or "exact")
        if not _valid_match_mode(match):
            raise ValueError(f"derive match mode for {field} is invalid: {match}")
        policy = str(rule.get("on_fail") or "hard_fail")
        if policy not in _DERIVE_POLICIES:
            raise ValueError(f"derive failure policy for {field} is invalid: {policy}")
    _validate_derive_scopes(template)

    by_field: dict[str, DerivePlan] = {}
    by_hole: dict[int, DerivePlan] = {}
    for hole in holes:
        rule = rules.get(hole.field) if isinstance(rules.get(hole.field), dict) else {}
        if "fn" in rule and rule["fn"] != hole.derive:
            raise ValueError(
                f"derive rule for {hole.field} conflicts with its hole expression"
            )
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


def _validate_derive_scopes(template: Template) -> None:
    available: set[str] = set()
    for hole in template.holes():
        if hole.derive is not None:
            missing = sorted(_derive_field_refs(hole.derive) - available)
            if missing:
                raise ValueError(
                    f"derive for {hole.field} references unavailable earlier fields: {missing}"
                )

        for child in hole.subtemplates():
            _validate_derive_scopes(child)

        if hole.kind == "scope":
            if hole.body is not None and hole.extract and hole.assert_depth == "deep":
                available.update(stored_record_fields(hole.body))
        elif hole.stored and not hole.opaque and not hole.volatile:
            if hole.embedded and isinstance(hole.embedded_align, dict):
                available.update(_embedded_record_fields(hole))
            else:
                available.add(hole.field)


def _derive_field_refs(spec: object) -> set[str]:
    if isinstance(spec, list):
        return {
            field
            for item in spec[1:]
            for field in _derive_field_refs(item)
        }
    if isinstance(spec, dict) and set(spec) == {"field"}:
        return {str(spec["field"])}
    return set()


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
                separator=_compile_render_ops(
                    part.separator.parts if part.separator is not None else []
                ),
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


def _validate_volatile_spec(field: str, spec: dict[str, object]) -> None:
    unknown = sorted(set(spec) - _VOLATILE_SPEC_KEYS)
    if unknown:
        raise ValueError(
            f"volatile specification for {field} has unknown key(s): {unknown}"
        )
    typ = spec.get("type", "string")
    if typ not in _VOLATILE_TYPES:
        raise ValueError(f"volatile type for {field} is invalid: {typ}")

    for key in ("min_len", "max_len", "digits"):
        value = spec.get(key)
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 0
        ):
            raise ValueError(f"volatile {key} for {field} must be a non-negative integer")
    minimum = spec.get("min_len")
    maximum = spec.get("max_len")
    if isinstance(minimum, int) and isinstance(maximum, int) and minimum > maximum:
        raise ValueError(f"volatile min_len for {field} must be <= max_len")

    charset = spec.get("charset")
    if charset is not None and charset not in _VOLATILE_CHARSETS:
        raise ValueError(f"volatile charset for {field} is invalid: {charset}")
    if "range" in spec and "value_range" in spec:
        raise ValueError(f"volatile range for {field} has two spellings")
    value_range = spec.get("range", spec.get("value_range"))
    if value_range is not None:
        if not isinstance(value_range, list) or len(value_range) != 2:
            raise ValueError(f"volatile range for {field} must contain [min, max]")
        low, high = (_number(value) for value in value_range)
        if low is None or high is None or low > high:
            raise ValueError(f"volatile range for {field} must be increasing numbers")

    if typ == "string" and (
        spec.get("digits") is not None or value_range is not None
    ):
        raise ValueError(f"string volatile specification for {field} uses number options")
    if typ == "number" and any(
        spec.get(key) is not None for key in ("charset", "min_len", "max_len")
    ):
        raise ValueError(f"number volatile specification for {field} uses string options")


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
        number = float(str(value).strip())
    except ValueError:
        return None
    return number if math.isfinite(number) else None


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
