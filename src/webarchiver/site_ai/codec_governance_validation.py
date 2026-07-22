from __future__ import annotations

from pydantic import ValidationError

from webarchiver.site_ai.codec_governance_meta import (
    _active_derive_holes,
    _active_holes,
    _codec_record_fields,
    _contract_record_fields,
    _derive_field_refs,
    _derives_are_active_inside,
    _form_record_fields,
    _json_volatile_fields,
    _leading_oneof,
    _shared_record_fields,
    derive_codec_meta,
)
from webarchiver.site_ai.contracts import (
    OneOfRecordSchemaContract,
    RecordSchemaContract,
    TemplateContractMeta,
    contract_meta_payload,
)
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.template_tree.canon import canon_literal
from webarchiver.site_ai.template_tree.derive import validate_spec as validate_derive_spec
from webarchiver.site_ai.template_tree.model import ASSERT_DEPTH_VALUES, Template
from webarchiver.site_ai.template_tree.record_addresses import (
    StoredAddressCollisionError,
    validate_stored_record_addresses,
)


def prepare_codec_template(template: Template, *, apex_hostname: str | None) -> Template:
    _validate_oneofs(template)
    _validate_authored_oneof_forms(template)
    _validate_embedded_align(template)
    try:
        validate_stored_record_addresses(template)
    except StoredAddressCollisionError as exc:
        raise SitePackageError(str(exc)) from exc
    template.meta = derive_codec_meta(template, apex_hostname=apex_hostname or template.meta.get("apex_hostname"))
    try:
        meta = TemplateContractMeta.model_validate(contract_meta_payload(template.meta))
    except ValidationError as exc:
        raise SitePackageError(f"invalid codec contract meta: {exc}") from exc
    _validate_codec_governance(template, meta)
    return template


def _validate_codec_governance(template: Template, meta: TemplateContractMeta) -> None:
    derived_fields = {h.field for h in _active_derive_holes(template)}
    runtime_fields = set(meta.runtime_enrichment.fields)
    _validate_runtime_enrichment(template, meta)
    _validate_record_schema(
        template,
        meta.record_schema,
        runtime_fields=runtime_fields,
    )
    _validate_contract_references(
        meta,
        _common_record_fields(template) | runtime_fields,
    )
    _validate_record_asserts(template, meta)
    _validate_derives(template, meta, derived_fields)
    _validate_volatiles(template, meta)
    _validate_defaults(template, meta)
    _validate_embedded_align(template)
    _validate_root_anchors(template)
    _validate_oneofs(template)
    _validate_scopes(template)
    _validate_optionals(template)
    _validate_iterators(template)


def _validate_record_schema(
    template: Template,
    schema: RecordSchemaContract | OneOfRecordSchemaContract,
    *,
    runtime_fields: set[str],
) -> None:
    if isinstance(schema, RecordSchemaContract):
        _validate_schema_fields(
            schema,
            {"source_url", *_contract_record_fields(template), *runtime_fields},
            "record_schema",
        )
        oneof = _leading_oneof(template)
        if oneof is not None:
            required = set(schema.required_fields) - runtime_fields
            for name, arm in oneof.arms or ():
                missing = sorted(required - {"source_url", *_form_record_fields(template, oneof, arm)})
                if missing:
                    raise SitePackageError(f"record_schema required fields are absent from form {name}: {missing}")
        return

    oneof = _leading_oneof(template)
    if oneof is None:
        raise SitePackageError("record_schema.oneof_forms requires exactly one top-level record oneof")
    arms = dict(oneof.arms or ())
    missing = sorted(set(arms) - set(schema.oneof_forms))
    extra = sorted(set(schema.oneof_forms) - set(arms))
    if missing or extra:
        raise SitePackageError(f"record_schema.oneof_forms must match root oneof forms: missing={missing}, extra={extra}")
    for name, arm in arms.items():
        _validate_schema_fields(
            schema.oneof_forms[name],
            {
                "source_url",
                *_form_record_fields(template, oneof, arm),
                *runtime_fields,
            },
            f"record_schema.oneof_forms.{name}",
        )


def _validate_runtime_enrichment(
    template: Template,
    meta: TemplateContractMeta,
) -> None:
    runtime_fields = set(meta.runtime_enrichment.fields)
    if not runtime_fields:
        return
    codec_fields = _contract_record_fields(template)
    overlap = sorted(runtime_fields & codec_fields)
    if overlap:
        raise SitePackageError(
            "runtime_enrichment fields overlap codec-owned fields: "
            f"{overlap}; make each field owned by exactly one source"
        )
    schemas = (
        list(meta.record_schema.oneof_forms.values())
        if isinstance(meta.record_schema, OneOfRecordSchemaContract)
        else [meta.record_schema]
    )
    declared = {
        field
        for schema in schemas
        for field in (*schema.required_fields, *schema.optional_fields)
    }
    missing = sorted(runtime_fields - declared)
    if missing:
        raise SitePackageError(
            "runtime_enrichment fields are absent from record_schema: "
            f"{missing}"
        )


def _validate_schema_fields(schema: RecordSchemaContract, known_fields: set[str], label: str) -> None:
    schema_fields = set(schema.required_fields) | set(schema.optional_fields)
    missing = sorted(schema_fields - known_fields)
    if missing:
        raise SitePackageError(f"{label} references unknown codec fields: {missing}")


def _validate_contract_references(meta: TemplateContractMeta, known_fields: set[str]) -> None:
    identity_fields = {
        meta.record_identity.source_url_field,
        meta.record_identity.render_key,
    }
    missing_identity = sorted(field for field in identity_fields if field not in known_fields)
    if missing_identity:
        raise SitePackageError(f"record_identity references unknown codec fields: {missing_identity}")
    render_fields = set(meta.runtime_asserts.render_must_include)
    schema_fields = _common_schema_fields(meta.record_schema)
    missing_render = sorted(render_fields - schema_fields)
    if missing_render:
        raise SitePackageError(
            "runtime_asserts.render_must_include references fields unavailable "
            f"to every record form: {missing_render}"
        )


def _common_schema_fields(
    schema: RecordSchemaContract | OneOfRecordSchemaContract,
) -> set[str]:
    if isinstance(schema, RecordSchemaContract):
        return set(schema.required_fields) | set(schema.optional_fields)
    forms = [
        set(form.required_fields) | set(form.optional_fields)
        for form in schema.oneof_forms.values()
    ]
    return set.intersection(*forms) if forms else set()


def _common_record_fields(template: Template) -> set[str]:
    oneof = _leading_oneof(template)
    if oneof is None:
        return {"source_url", *_codec_record_fields(template)}
    shared = {"source_url", *_shared_record_fields(template, oneof)}
    arm_fields = [_codec_record_fields(arm) for _name, arm in oneof.arms or ()]
    return shared | (set.intersection(*arm_fields) if arm_fields else set())


def _validate_record_asserts(template: Template, meta: TemplateContractMeta) -> None:
    oneof = _leading_oneof(template)
    if oneof is None:
        known_fields = {"source_url", *_codec_record_fields(template)}
    else:
        known_fields = _shared_record_fields(template, oneof)
    for spec in meta.record_asserts:
        missing = [field for field in spec.fields if field not in known_fields]
        if missing:
            if oneof is not None:
                raise SitePackageError(
                    f"root oneof record_asserts must reference shared root fields; unavailable: {missing}"
                )
            raise SitePackageError(f"record_asserts reference unknown fields: {missing}")


def _validate_derives(template: Template, meta: TemplateContractMeta, derived_fields: set[str]) -> None:
    for target, rule in meta.derives.items():
        if target not in derived_fields:
            raise SitePackageError(f"derive target is not a derived codec hole: {target}")
        try:
            validate_derive_spec(rule.fn)
        except ValueError as exc:
            raise SitePackageError(f"invalid derive for {target}: {exc}") from exc
    _validate_derive_scope(template, meta)


def _validate_derive_scope(template: Template, meta: TemplateContractMeta) -> None:
    stored_fields = _codec_record_fields(template)
    for hole in template.holes():
        if hole.derive is not None:
            rule = meta.derives.get(hole.field)
            if rule is None:
                raise SitePackageError(f"derive target lacks meta rule: {hole.field}")
            try:
                validate_derive_spec(hole.derive)
            except ValueError as exc:
                raise SitePackageError(f"invalid derive for {hole.field}: {exc}") from exc
            refs = _derive_field_refs(hole.derive)
            missing = sorted(refs - stored_fields)
            if missing:
                raise SitePackageError(f"derive for {hole.field} references fields that are not stored codec fields: {missing}")
        if _derives_are_active_inside(hole):
            for child in hole.subtemplates():
                _validate_derive_scope(child, meta)


def _validate_volatiles(template: Template, meta: TemplateContractMeta) -> None:
    volatile_fields = {h.field for h in _active_holes(template) if h.volatile}
    volatile_fields.update(_json_volatile_fields(template))
    missing = sorted(set(meta.volatiles) - volatile_fields)
    if missing:
        raise SitePackageError(f"volatiles reference fields that are not volatile holes: {missing}")


def _validate_defaults(template: Template, meta: TemplateContractMeta) -> None:
    default_fields = {h.field for h in template.walk_holes() if h.default}
    missing = sorted(set(meta.defaults) - default_fields)
    if missing:
        raise SitePackageError(f"defaults reference fields that are not default holes: {missing}")


def _validate_embedded_align(template: Template) -> None:
    for hole in _active_holes(template):
        align = hole.embedded_align
        if hole.embedded and not isinstance(align, dict):
            raise SitePackageError(f"embedded JSON carrier lacks structural align plan: {hole.field}")
        if not align:
            continue
        if not isinstance(align, dict):
            raise SitePackageError(f"embedded_align for {hole.field} must be an object")
        data_paths = _align_string_list(align, "data_paths", hole.field)
        decode = set(_align_string_list(align, "decode", hole.field))
        constants = _align_string_map(align, "constant", hole.field, values="any")
        path_fields = _align_string_map(align, "path_fields", hole.field)
        string_parts = _align_string_map(align, "string_parts", hole.field, values="object")
        volatile_paths = _align_string_map(align, "volatile_paths", hole.field)
        data_path_set = set(data_paths)
        unused_path_fields = sorted(set(path_fields) - data_path_set)
        if unused_path_fields:
            raise SitePackageError(f"embedded_align path_fields reference unprojected data_paths for {hole.field}: {unused_path_fields}")
        unused_string_parts = sorted(set(string_parts) - data_path_set)
        if unused_string_parts:
            raise SitePackageError(f"embedded_align string_parts reference unprojected data_paths for {hole.field}: {unused_string_parts}")
        for path, spec in string_parts.items():
            _validate_string_part_spec(hole.field, path, spec)
        for path in decode:
            if "~" in path:
                raise SitePackageError(f"embedded_align decode chain exceeds supported depth for {hole.field}: {path}")
        for path in _embedded_aligned_paths_from_validated(
            data_paths=data_paths,
            constants=constants,
            path_fields=path_fields,
            string_parts=string_parts,
            volatile_paths=volatile_paths,
        ):
            if path.count("~") > 1:
                raise SitePackageError(f"embedded_align decode chain exceeds supported depth for {hole.field}: {path}")
            if "~" in path:
                base, inner = path.split("~", 1)
                if not base or not inner or base not in decode:
                    raise SitePackageError(f"embedded_align decoded path lacks matching decode base for {hole.field}: {path}")


def _align_string_list(align: dict, key: str, field: str) -> list[str]:
    value = align.get(key, [])
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise SitePackageError(f"embedded_align {key} for {field} must be a list of strings")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise SitePackageError(f"embedded_align {key} for {field} must be a list of non-empty strings")
        out.append(item)
    return out


def _align_string_map(align: dict, key: str, field: str, *, values: str = "string") -> dict[str, object]:
    value = align.get(key, {})
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise SitePackageError(f"embedded_align {key} for {field} must be an object")
    out: dict[str, object] = {}
    for raw_key, raw_value in value.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise SitePackageError(f"embedded_align {key} for {field} must have non-empty string keys")
        if values == "string" and (not isinstance(raw_value, str) or not raw_value.strip()):
            raise SitePackageError(f"embedded_align {key} for {field} must map to non-empty strings")
        if values == "object" and not isinstance(raw_value, dict):
            raise SitePackageError(f"embedded_align {key} for {field} must map to objects")
        out[raw_key] = raw_value
    return out


def _validate_string_part_spec(field: str, path: str, spec: object) -> None:
    chunks = spec.get("chunks") if isinstance(spec, dict) else None
    if not isinstance(chunks, list) or not chunks:
        raise SitePackageError(f"embedded_align string_parts for {field}.{path} must contain chunks")
    has_field = False
    for chunk in chunks:
        if not isinstance(chunk, dict):
            raise SitePackageError(f"embedded_align string_parts for {field}.{path} chunks must be objects")
        keys = set(chunk)
        if keys == {"lit"}:
            if not isinstance(chunk["lit"], str):
                raise SitePackageError(f"embedded_align string_parts for {field}.{path} lit chunks must be strings")
            continue
        if keys == {"field"}:
            if not isinstance(chunk["field"], str) or not chunk["field"].strip():
                raise SitePackageError(f"embedded_align string_parts for {field}.{path} field chunks must name a field")
            has_field = True
            continue
        raise SitePackageError(f"embedded_align string_parts for {field}.{path} chunks must contain exactly lit or field")
    if not has_field:
        raise SitePackageError(f"embedded_align string_parts for {field}.{path} must extract at least one field")


def _embedded_aligned_paths_from_validated(
    *,
    data_paths: list[str],
    constants: dict[str, object],
    path_fields: dict[str, object],
    string_parts: dict[str, object],
    volatile_paths: dict[str, object],
) -> list[str]:
    paths: list[str] = []
    paths.extend(data_paths)
    paths.extend(constants)
    paths.extend(path_fields)
    paths.extend(string_parts)
    paths.extend(volatile_paths)
    return paths


def _validate_iterators(template: Template) -> None:
    for hole in template.walk_holes():
        if hole.kind != "iter":
            continue
        if hole.item is not None and not _leading_literal_anchor(hole.item):
            raise SitePackageError(f"iterator_unanchored: {hole.field}")
        minimum = hole.min_count if hole.min_count is not None else (hole.count[0] if hole.count else 1)
        maximum = hole.max_count
        if minimum < 0:
            raise SitePackageError(f"invalid iterator min_count for {hole.field}: {minimum}")
        if maximum is not None and maximum < 0:
            raise SitePackageError(f"invalid iterator max_count for {hole.field}: {maximum}")
        if maximum is not None and maximum < minimum:
            raise SitePackageError(f"iterator max_count must be >= min_count for {hole.field}")


def _validate_optionals(template: Template) -> None:
    for hole in template.walk_holes():
        if hole.kind == "opt" and hole.body is not None and not _leading_literal_anchor(hole.body):
            raise SitePackageError(f"optional_unanchored: {hole.field}")


def _validate_scopes(template: Template) -> None:
    for hole in template.walk_holes():
        if hole.kind != "scope":
            continue
        if hole.assert_depth not in ASSERT_DEPTH_VALUES:
            raise SitePackageError(f"invalid scope assert_depth for {hole.field}: {hole.assert_depth}")
        if not isinstance(hole.extract, bool):
            raise SitePackageError(f"invalid scope extract flag for {hole.field}: {hole.extract}")
        if hole.body is not None and not _leading_literal_anchor(hole.body):
            raise SitePackageError(f"scope_unanchored: {hole.field}")


def _validate_oneofs(template: Template) -> None:
    root = _leading_oneof(template)
    for hole in template.walk_holes():
        if hole.kind != "oneof":
            continue
        arms = hole.arms or ()
        if len(arms) < 2:
            raise SitePackageError(f"oneof_underpopulated: {hole.field}")
        names = [name for name, _arm in arms]
        if len(names) != len(set(names)):
            raise SitePackageError(f"oneof forms must be unique: {hole.field}")
        for name, arm in arms:
            if not _leading_literal_anchor(arm):
                raise SitePackageError(f"oneof_arm_unanchored: {hole.field}.{name}")
            fields = _codec_record_fields(arm)
            if "form" in fields:
                raise SitePackageError(
                    f"oneof arm field collides with reserved discriminator: {hole.field}.{name}.form"
                )
            if hole is root and hole.field in fields:
                raise SitePackageError(
                    f"root oneof arm field collides with root oneof container: {hole.field}.{name}.{hole.field}"
                )


def _validate_authored_oneof_forms(template: Template) -> None:
    schema = template.meta.get("record_schema") if isinstance(template.meta, dict) else None
    if not isinstance(schema, dict) or "oneof_forms" not in schema:
        return
    forms = schema["oneof_forms"]
    if not isinstance(forms, dict) or any(not isinstance(form, dict) for form in forms.values()):
        raise SitePackageError("record_schema.oneof_forms must map form names to schema objects")
    oneof = _leading_oneof(template)
    if oneof is None:
        raise SitePackageError("record_schema.oneof_forms requires exactly one top-level record oneof")
    arm_names = {name for name, _arm in oneof.arms or ()}
    extra = sorted(set(forms) - arm_names)
    if extra:
        raise SitePackageError(f"record_schema.oneof_forms references unknown root oneof forms: {extra}")


def _validate_root_anchors(template: Template) -> None:
    if _first_literal_anchor(template) is None and _leading_oneof(template) is None:
        raise SitePackageError("codec template must contain at least one literal anchor")


def _first_literal_anchor(template: Template) -> str | None:
    for part in template.parts:
        if isinstance(part, str):
            lit = canon_literal(part)
            if lit:
                return lit
    return None


def _leading_literal_anchor(template: Template) -> str | None:
    if not template.parts or not isinstance(template.parts[0], str):
        return None
    return canon_literal(template.parts[0]) or None


__all__ = ["prepare_codec_template"]
