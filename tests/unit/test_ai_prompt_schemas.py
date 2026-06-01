from collections.abc import Mapping

from webarchiver.site_ai.prompts import PAGE_SUMMARY_PROMPT, SCRIPT_GENERATION_PROMPT, SITE_PROFILE_PROMPT


def test_prompt_response_schemas_are_strict_json_schema_compatible() -> None:
    for prompt in (SITE_PROFILE_PROMPT, SCRIPT_GENERATION_PROMPT, PAGE_SUMMARY_PROMPT):
        _assert_strict_object_schema(prompt.response_schema)


def _assert_strict_object_schema(schema: Mapping[str, object]) -> None:
    if schema.get("type") == "object":
        assert schema.get("additionalProperties") is False
        properties = schema.get("properties")
        assert isinstance(properties, Mapping)
        assert set(schema.get("required", [])) == set(properties)
        for property_schema in properties.values():
            assert isinstance(property_schema, Mapping)
            _assert_strict_object_schema(property_schema)
        return

    if schema.get("type") == "array":
        items = schema.get("items")
        assert isinstance(items, Mapping)
        _assert_strict_object_schema(items)
