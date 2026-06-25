from __future__ import annotations

from pydantic import ValidationError

from webarchiver.site_ai.codec_governance_meta import (
    _active_derive_holes,
    _active_holes,
    _codec_record_fields,
    _derive_field_refs,
    _derives_are_active_inside,
    _json_volatile_fields,
    derive_codec_meta,
)
from webarchiver.site_ai.contracts import TemplateContractMeta, contract_meta_payload
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.template_tree.canon import canon_literal
from webarchiver.site_ai.template_tree.derive import validate_spec as validate_derive_spec
from webarchiver.site_ai.template_tree.model import ASSERT_DEPTH_VALUES, Template


def prepare_codec_template(template: Template, *, apex_hostname: str | None) -> Template:
    _validate_embedded_align(template)
    template.meta = derive_codec_meta(template, apex_hostname=apex_hostname or template.meta.get("apex_hostname"))
    try:
        meta = TemplateContractMeta.model_validate(contract_meta_payload(template.meta))
    except ValidationError as exc:
        raise SitePackageError(f"invalid codec contract meta: {exc}") from exc
    _validate_codec_governance(template, meta)
    return template


def _validate_codec_governance(template: Template, meta: TemplateContractMeta) -> None:
    stored_fields = _codec_record_fields(template)
    derived_fields = {h.field for h in _active_derive_holes(template)}
    known_fields = {"source_url", *stored_fields}
    schema_fields = set(meta.record_schema.required_fields) | set(meta.record_schema.optional_fields)
    missing_schema = sorted(schema_fields - known_fields)
    if missing_schema:
        raise SitePackageError(f"record_schema references unknown codec fields: {missing_schema}")
    _validate_contract_references(meta, known_fields)
    _validate_record_asserts(meta, known_fields)
    _validate_derives(template, meta, derived_fields)
    _validate_volatiles(template, meta)
    _validate_defaults(template, meta)
    _validate_embedded_align(template)
    _validate_root_anchors(template)
    _validate_scopes(template)
    _validate_optionals(template)
    _validate_iterators(template)


def _validate_contract_references(meta: TemplateContractMeta, known_fields: set[str]) -> None:
    identity_fields = {
        meta.record_identity.source_url_field,
        meta.record_identity.render_key,
    }
    missing_identity = sorted(field for field in identity_fields if field not in known_fields)
    if missing_identity:
        raise SitePackageError(f"record_identity references unknown codec fields: {missing_identity}")


def _validate_record_asserts(meta: TemplateContractMeta, known_fields: set[str]) -> None:
    for spec in meta.record_asserts:
        missing = [field for field in spec.fields if field not in known_fields]
        if missing:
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
        child = hole.item or hole.body
        if child is not None and _derives_are_active_inside(hole):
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


def _validate_root_anchors(template: Template) -> None:
    if _first_literal_anchor(template) is None:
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
