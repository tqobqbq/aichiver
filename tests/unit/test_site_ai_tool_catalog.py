from __future__ import annotations

from collections.abc import Mapping

from jsonschema import Draft202012Validator
from pydantic import BaseModel

from webarchiver.site_ai.contracts import (
    FailurePolicy,
    OneOfRecordSchemaContract,
    RecordIdentityContract,
    RecordRelationAssert,
    RecordSchemaContract,
    RuntimeEnrichmentContract,
    RuntimeRecordAsserts,
    SemanticPolicyContract,
    VolatileSpec,
)
from webarchiver.site_ai.tool_catalog import site_ai_tool_definitions


def _edit_codec_parameters() -> Mapping[str, object]:
    definition = next(
        item
        for item in site_ai_tool_definitions()
        if item["name"] == "edit_codec_contract"
    )
    return definition["parameters"]


def _tool_parameters(name: str) -> Mapping[str, object]:
    definition = next(
        item for item in site_ai_tool_definitions() if item["name"] == name
    )
    return definition["parameters"]


def _matches_action_shape(branch: Mapping[str, object], payload: Mapping[str, object]) -> bool:
    properties = branch["properties"]
    required = set(branch["required"])
    action = properties["action"]
    return (
        required <= set(payload) <= set(properties)
        and payload.get("action") in action["enum"]
    )


def _serialized_model_fields(model: type[BaseModel]) -> set[str]:
    return {
        str(field.alias or name)
        for name, field in model.model_fields.items()
    }


def test_edit_codec_field_actions_have_exact_action_specific_shapes() -> None:
    parameters = _edit_codec_parameters()
    actions = parameters["properties"]["field_actions"]
    assert actions["minItems"] == 1
    branches = actions["items"]["oneOf"]
    by_action = {
        branch["properties"]["action"]["enum"][0]: branch
        for branch in branches
    }

    assert set(by_action) == {
        "rename",
        "opaque",
        "unopaque",
        "noextract",
        "volatile",
        "derive_identity",
        "assert_scope",
        "project_embedded",
    }
    expected_extras = {
        "rename": {"new_field"},
        "derive_identity": {"source_field"},
        "assert_scope": {"assert_depth"},
        "project_embedded": {"mode", "path_prefixes"},
    }
    for action, branch in by_action.items():
        extras = expected_extras.get(action, set())
        assert branch["additionalProperties"] is False
        assert set(branch["properties"]) == {"action", "field", *extras}
        assert set(branch["required"]) == {"action", "field", *extras}

    assert not any(
        _matches_action_shape(branch, {"action": "rename", "field": "title"})
        for branch in branches
    )
    assert not any(
        _matches_action_shape(
            branch,
            {
                "action": "derive_identity",
                "field": "copy",
                "new_field": "source",
            },
        )
        for branch in branches
    )
    assert sum(
        _matches_action_shape(
            branch,
            {
                "action": "assert_scope",
                "field": "main/article",
                "assert_depth": "deep",
            },
        )
        for branch in branches
    ) == 1
    assert "Exact hole path" in by_action["rename"]["properties"]["field"][
        "description"
    ]
    projection = by_action["project_embedded"]["properties"]
    assert projection["mode"]["enum"] == ["retain", "ignore"]
    assert projection["path_prefixes"]["minItems"] == 1
    assert projection["path_prefixes"]["maxItems"] == 16
    assert projection["path_prefixes"]["items"]["maxLength"] == 256


def test_edit_codec_contract_schema_matches_public_editable_sections() -> None:
    parameters = _edit_codec_parameters()
    contract = parameters["properties"]["contract"]
    properties = contract["properties"]

    assert parameters["required"] == ["codec_path"]
    assert {
        tuple(branch["required"])
        for branch in parameters["anyOf"]
    } == {
        ("page_type",),
        ("url_patterns",),
        ("contract",),
        ("field_actions",),
        ("equal_relations",),
    }
    assert parameters["properties"]["equal_relations"]["minItems"] == 1
    assert parameters["dependentRequired"] == {
        "equal_relations": ["capture_ids"]
    }
    relation_fields = parameters["properties"]["equal_relations"]["items"][
        "properties"
    ]
    assert "executable record scope" in relation_fields["source_field"][
        "description"
    ]
    assert contract["additionalProperties"] is False
    assert contract["minProperties"] == 1
    assert set(properties) == {
        "record_schema",
        "record_identity",
        "semantic_policy",
        "record_asserts",
        "runtime_enrichment",
        "runtime_asserts",
        "failure_policy",
        "defaults",
        "volatiles",
    }

    record_schema, oneof_schema = properties["record_schema"]["oneOf"]
    assert record_schema["additionalProperties"] is False
    assert set(record_schema["properties"]) == _serialized_model_fields(
        RecordSchemaContract
    )
    assert set(record_schema["required"]) == {
        "record_type",
        "required_fields",
        "key_fields",
    }
    assert oneof_schema["additionalProperties"] is False
    assert set(oneof_schema["properties"]) == _serialized_model_fields(
        OneOfRecordSchemaContract
    )
    forms = oneof_schema["properties"]["oneof_forms"]
    assert forms["minProperties"] == 2
    assert forms["additionalProperties"] == record_schema

    semantic_policy = properties["semantic_policy"]
    assert semantic_policy["additionalProperties"] is False
    assert set(semantic_policy["properties"]) == _serialized_model_fields(
        SemanticPolicyContract
    )
    assert "opaque_data" not in semantic_policy["properties"]

    failure_policy = properties["failure_policy"]
    assert failure_policy["additionalProperties"] is False
    assert set(failure_policy["properties"]) == _serialized_model_fields(FailurePolicy)
    assert "bogus" not in failure_policy["properties"]

    exact_models = {
        "record_identity": RecordIdentityContract,
        "runtime_enrichment": RuntimeEnrichmentContract,
        "runtime_asserts": RuntimeRecordAsserts,
    }
    for name, model in exact_models.items():
        assert properties[name]["additionalProperties"] is False
        assert set(properties[name]["properties"]) == _serialized_model_fields(model)
    record_assert = properties["record_asserts"]["items"]
    assert record_assert["additionalProperties"] is False
    assert set(record_assert["properties"]) == _serialized_model_fields(
        RecordRelationAssert
    )
    volatile_spec = properties["volatiles"]["additionalProperties"]
    assert volatile_spec["additionalProperties"] is False
    assert set(volatile_spec["properties"]) == _serialized_model_fields(VolatileSpec)
    assert properties["defaults"]["additionalProperties"] is True


def test_live_check_schema_declares_site_neutral_listing_flow_contract() -> None:
    validate = _tool_parameters("validate_draft")
    check = validate["properties"]["artifacts"]["properties"]["live_checks"][
        "items"
    ]
    properties = check["properties"]

    assert check["additionalProperties"] is False
    assert {"discovery_links", "inline_entity_fields", "pagination"} <= set(
        properties
    )
    discovery = properties["discovery_links"]
    assert discovery["minItems"] == 1
    assert discovery["items"]["additionalProperties"] is False
    assert set(discovery["items"]["properties"]) == {
        "field",
        "target_crawler",
        "target_page_type",
        "min_urls",
    }
    assert discovery["items"]["properties"]["min_urls"]["minimum"] == 1

    variants = properties["pagination"]["oneOf"]
    assert len(variants) == 3
    assert all(branch["additionalProperties"] is False for branch in variants)
    assert {tuple(branch["required"]) for branch in variants} == {
        ("next_url_field", "target_crawler"),
        ("collected_count_field", "total_count_field"),
        ("terminal_field",),
    }

    listing = {
        "url": "https://example.com/items",
        "page_type": "item-listing",
        "page_role": "listing",
        "crawler": "0.py",
        "source_capture_ids": [1],
        "record_types": ["item-listing"],
        "required_fields": ["source_url", "entities", "is_terminal"],
        "inline_entity_fields": ["entities"],
        "pagination": {"terminal_field": "is_terminal"},
        "reason": "representative listing",
    }
    assert list(Draft202012Validator(check).iter_errors(listing)) == []
    non_listing_with_flow = {**listing, "page_role": "other"}
    assert list(Draft202012Validator(check).iter_errors(non_listing_with_flow))


def test_validate_draft_schema_requires_strict_active_crawl_assessment() -> None:
    validate = _tool_parameters("validate_draft")
    artifacts = validate["properties"]["artifacts"]
    assessment = artifacts["properties"]["active_crawl"]

    assert "active_crawl" in artifacts["required"]
    assert len(assessment["oneOf"]) == 2
    worthwhile, declined = assessment["oneOf"]
    assert worthwhile["additionalProperties"] is False
    assert worthwhile["required"] == ["worthwhile", "evidence"]
    assert worthwhile["properties"]["worthwhile"] == {
        "type": "boolean",
        "const": True,
    }
    assert declined["additionalProperties"] is False
    assert declined["required"] == ["worthwhile", "reason"]
    assert declined["properties"]["worthwhile"] == {
        "type": "boolean",
        "const": False,
    }

    validator = Draft202012Validator(assessment)
    assert list(
        validator.iter_errors(
            {"worthwhile": True, "evidence": "stable freshness boundary"}
        )
    ) == []
    assert list(
        validator.iter_errors(
            {"worthwhile": False, "reason": "no repeatable new entities"}
        )
    ) == []
    for invalid in (
        {"worthwhile": True},
        {"worthwhile": False},
        {"worthwhile": 1, "evidence": "coerced boolean"},
        {"worthwhile": True, "evidence": "ok", "reason": "ambiguous"},
    ):
        assert list(validator.iter_errors(invalid))


def test_execute_live_check_schema_accepts_one_nonempty_batch() -> None:
    definition = next(
        item
        for item in site_ai_tool_definitions()
        if item["name"] == "execute_live_check"
    )
    execute = definition["parameters"]

    assert "must pass" in definition["description"]
    assert "Decide whether" not in definition["description"]
    assert execute["additionalProperties"] is False
    assert execute["required"] == ["checks"]
    checks = execute["properties"]["checks"]
    assert checks["type"] == "array"
    assert checks["minItems"] == 1
    assert checks["items"]["additionalProperties"] is False
    assert "without dropping checks" in checks["description"]


def test_execute_plan_check_schema_accepts_one_nonempty_mapping() -> None:
    execute = _tool_parameters("execute_plan_check")

    assert execute["additionalProperties"] is False
    assert execute["required"] == ["plans"]
    plans = execute["properties"]["plans"]
    assert plans["type"] == "object"
    assert plans["minProperties"] == 1
    assert "without dropping entries" in plans["description"]
    assert list(Draft202012Validator(execute).iter_errors({"plans": {}}))
    assert list(
        Draft202012Validator(execute).iter_errors(
            {"plans": {"plans.py:incremental": 900}}
        )
    ) == []
