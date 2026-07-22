from __future__ import annotations

from webarchiver.site_ai.template_tree.model import Template


def derive_codec_meta(template: Template, *, apex_hostname: str | None = None) -> dict:
    """Derive a self-describing, codec-extraction-ready contract meta from a codec's holes (D1)."""
    authored = template.meta or {}
    meta: dict = {
        "contract_version": "site-ai-template-v1",
        "apex_hostname": apex_hostname,
        "record_schema": _record_schema_meta(template, authored.get("record_schema")),
        "record_identity": {"source_url_field": "source_url", "url_to_record_cardinality": "one"},
        "semantic_policy": {"useful_data": sorted(_contract_record_fields(template)) or ["source_url"]},
        "extraction_engine": "codec",
    }
    if isinstance(authored.get("record_identity"), dict):
        meta["record_identity"] = authored["record_identity"]
    if isinstance(authored.get("semantic_policy"), dict) and authored["semantic_policy"].get("useful_data"):
        meta["semantic_policy"] = authored["semantic_policy"]
    if isinstance(authored.get("record_asserts"), list):
        meta["record_asserts"] = authored["record_asserts"]
    if isinstance(authored.get("runtime_enrichment"), dict):
        meta["runtime_enrichment"] = authored["runtime_enrichment"]
    authored_runtime_asserts: object = None
    if isinstance(authored.get("runtime_asserts"), dict):
        authored_runtime_asserts = authored["runtime_asserts"]
    elif isinstance(authored.get("record_asserts"), dict):
        # ``record_asserts`` was the name used by an early contract draft.
        # Keep accepting it, but apply the same default merge as the current
        # spelling instead of allowing Pydantic's model defaults to silently
        # turn a listing into a body-bearing record.
        authored_runtime_asserts = authored["record_asserts"]
    if isinstance(authored_runtime_asserts, dict):
        runtime_asserts = dict(authored_runtime_asserts)
        runtime_asserts.setdefault(
            "body_not_empty",
            _schema_requires_body(meta["record_schema"]),
        )
        meta["runtime_asserts"] = runtime_asserts
    else:
        # Machine-derived asserts must be satisfiable by the induction samples
        # themselves: only require a non-empty body when the derived schema
        # actually stores a required body-like field.
        meta["runtime_asserts"] = {
            "body_not_empty": _schema_requires_body(meta["record_schema"])
        }
    if isinstance(authored.get("failure_policy"), dict):
        meta["failure_policy"] = authored["failure_policy"]
    derives = _derive_meta(template, authored.get("derives") if isinstance(authored.get("derives"), dict) else {})
    if derives:
        meta["derives"] = derives
    volatiles = _volatile_meta(template, authored.get("volatiles") if isinstance(authored.get("volatiles"), dict) else {})
    if volatiles:
        meta["volatiles"] = volatiles
    if isinstance(authored.get("defaults"), dict):
        meta["defaults"] = authored["defaults"]
    if "schema_migration" in authored:
        meta["schema_migration"] = authored["schema_migration"]
    if isinstance(authored.get("change_plan"), dict):
        meta["change_plan"] = authored["change_plan"]
    if isinstance(authored.get("owned_attr_prefixes"), list):
        meta["owned_attr_prefixes"] = authored["owned_attr_prefixes"]
    return meta


def _schema_requires_body(schema: object) -> bool:
    if isinstance(schema, dict) and isinstance(schema.get("oneof_forms"), dict):
        return all(_schema_requires_body(form) for form in schema["oneof_forms"].values())
    required = schema.get("required_fields", []) if isinstance(schema, dict) else []
    return any(field in {"body", "content", "text"} for field in required)


def _codec_record_fields(template: Template) -> set[str]:
    return {field for field, _required in _record_field_items(template)}


def _contract_record_fields(template: Template) -> set[str]:
    oneof = _leading_oneof(template)
    if oneof is None:
        return _codec_record_fields(template)
    return _shared_record_fields(template, oneof) | {
        field
        for _name, arm in oneof.arms or ()
        for field in _codec_record_fields(arm)
    }


def _shared_record_fields(template: Template, oneof: object) -> set[str]:
    return {
        field
        for field, _required in _record_field_items(template, exclude=oneof)
    }


def _form_record_fields(template: Template, oneof: object, arm: Template) -> set[str]:
    return {field for field, _required in _form_record_field_items(template, oneof, arm)}


def _record_field_items(template: Template, *, exclude: object | None = None) -> list[tuple[str, bool]]:
    """Top-level record fields emitted by assert_extract for this template."""
    out: list[tuple[str, bool]] = []
    for hole in template.holes():
        if hole is exclude:
            continue
        out.extend(_hole_record_field_items(hole))
    return out


def _form_record_field_items(template: Template, oneof: object, arm: Template) -> list[tuple[str, bool]]:
    out: list[tuple[str, bool]] = []
    for hole in template.holes():
        if hole is oneof:
            out.extend(_record_field_items(arm))
        else:
            out.extend(_hole_record_field_items(hole))
    return out


def _hole_record_field_items(hole: object) -> list[tuple[str, bool]]:
    if hole.kind == "scope":
        if hole.body is not None and hole.extract and hole.assert_depth == "deep":
            return _record_field_items(hole.body)
        return []
    fields = _stored_record_fields_for_hole(hole)
    if hole.embedded and isinstance(hole.embedded_align, dict):
        # Carrier presence proves the carrier, not each projected JSON path:
        # live sessions drop individual paths (A/B flags, tokens), so machine
        # projections are never runtime-required.
        return [(field, False) for field in fields]
    required = hole.kind == "var" and hole.presence >= 1.0
    return [(field, required) for field in fields]


def _stored_record_fields_for_hole(hole: object) -> list[str]:
    if hole.kind == "scope" or not hole.stored or hole.opaque or hole.volatile:
        return []
    if hole.embedded and isinstance(hole.embedded_align, dict):
        return sorted(_embedded_record_fields(hole))
    return [hole.field]


def _embedded_record_fields(hole: object) -> set[str]:
    align = hole.embedded_align if isinstance(hole.embedded_align, dict) else {}
    fields: set[str] = set()
    path_fields = align.get("path_fields") if isinstance(align.get("path_fields"), dict) else {}
    string_parts = align.get("string_parts") if isinstance(align.get("string_parts"), dict) else {}
    for path in align.get("data_paths", ()) or ():
        text = str(path)
        spec = string_parts.get(text)
        if isinstance(spec, dict):
            fields.update(_json_string_part_fields(spec))
        else:
            fields.add(str(path_fields.get(text) or f"{hole.field}.{text}"))
    return fields


def _json_string_part_fields(spec: dict) -> set[str]:
    fields: set[str] = set()
    chunks = spec.get("chunks")
    if not isinstance(chunks, list):
        return fields
    for chunk in chunks:
        if isinstance(chunk, dict) and chunk.get("field"):
            fields.add(str(chunk["field"]))
    return fields


def _derive_field_refs(spec) -> set[str]:
    refs: set[str] = set()
    if isinstance(spec, list):
        for item in spec[1:]:
            refs.update(_derive_field_refs(item))
    elif isinstance(spec, dict) and "field" in spec:
        refs.add(str(spec["field"]))
    return refs


def _active_derive_holes(template: Template):
    for hole in _active_holes(template):
        if hole.derive is not None:
            yield hole


def _active_holes(template: Template):
    for hole in template.holes():
        yield hole
        if _derives_are_active_inside(hole):
            for child in hole.subtemplates():
                yield from _active_holes(child)


def _derives_are_active_inside(hole: object) -> bool:
    return hole.kind != "scope" or hole.assert_depth == "deep"


def _json_volatile_fields(template: Template) -> set[str]:
    return _json_volatile_fields_from_holes(_active_holes(template))


def _json_volatile_fields_all(template: Template) -> set[str]:
    return _json_volatile_fields_from_holes(template.walk_holes())


def _json_volatile_fields_from_holes(holes) -> set[str]:
    fields: set[str] = set()
    for hole in holes:
        align = hole.embedded_align if isinstance(hole.embedded_align, dict) else {}
        volatile_paths = align.get("volatile_paths") if isinstance(align.get("volatile_paths"), dict) else {}
        fields.update(str(field) for field in volatile_paths.values() if str(field))
    return fields


def _complete_record_schema(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    return all(key in value for key in ("record_type", "required_fields", "key_fields"))


def _record_schema_meta(template: Template, authored: object) -> dict:
    oneof = _leading_oneof(template)
    if oneof is None or _complete_record_schema(authored):
        return dict(authored) if _complete_record_schema(authored) else _derived_record_schema(template)

    authored_forms = authored.get("oneof_forms") if isinstance(authored, dict) else None
    authored_forms = authored_forms if isinstance(authored_forms, dict) else {}
    forms: dict[str, dict] = {}
    for name, arm in oneof.arms or ():
        derived = _derived_record_schema(
            arm,
            record_type=name,
            field_items=_form_record_field_items(template, oneof, arm),
        )
        form = authored_forms.get(name)
        forms[name] = (
            dict(form)
            if _complete_record_schema(form)
            else {**derived, **(form if isinstance(form, dict) else {})}
        )
    for name, form in authored_forms.items():
        if name not in forms and isinstance(form, dict):
            forms[name] = dict(form)
    return {"oneof_forms": forms}


def _derived_record_schema(
    template: Template,
    *,
    record_type: str | None = None,
    field_items: list[tuple[str, bool]] | None = None,
) -> dict:
    fields: dict[str, bool] = {}
    for field, is_required in field_items if field_items is not None else _record_field_items(template):
        fields[field] = fields.get(field, False) or is_required
    required = ["source_url", *(field for field, is_required in fields.items() if is_required)]
    optional = [field for field, is_required in fields.items() if not is_required]
    return {
        "record_type": record_type or template.page_type or "record",
        "required_fields": required,
        "optional_fields": optional,
        "key_fields": ["source_url"],
    }


def _leading_oneof(template: Template):
    """The unique direct top-level oneof that selects the record form.

    Shared literals and ordinary shared fields may surround it. Nested oneofs
    are regional choices, and multiple top-level oneofs are ambiguous, so
    neither shape is allowed to masquerade as the record discriminator.
    """
    oneofs = [
        part
        for part in template.parts
        if not isinstance(part, str) and part.kind == "oneof"
    ]
    return oneofs[0] if len(oneofs) == 1 else None


def _derive_meta(template: Template, authored: dict) -> dict[str, dict[str, object]]:
    active = list(_active_derive_holes(template))
    inactive_only = {h.field for h in template.walk_holes() if h.derive is not None} - {h.field for h in active}
    out = {str(k): dict(v) for k, v in authored.items() if isinstance(v, dict) and str(k) not in inactive_only}
    for hole in active:
        spec = dict(out.get(hole.field) or {})
        spec["fn"] = hole.derive
        spec.setdefault("match", "exact")
        spec.setdefault("on_fail", "hard_fail")
        out[hole.field] = spec
    return out


def _volatile_meta(template: Template, authored: dict) -> dict[str, dict[str, object]]:
    active_fields = {h.field for h in _active_holes(template) if h.volatile}
    active_fields.update(_json_volatile_fields(template))
    all_fields = {h.field for h in template.walk_holes() if h.volatile}
    all_fields.update(_json_volatile_fields_all(template))
    inactive_only = all_fields - active_fields
    out = {str(k): dict(v) for k, v in authored.items() if isinstance(v, dict) and str(k) not in inactive_only}
    for hole in _active_holes(template):
        if hole.volatile:
            out.setdefault(hole.field, {"type": "string"})
    for field in _json_volatile_fields(template):
        out.setdefault(field, {"type": "string"})
    return out


__all__ = ["derive_codec_meta"]
