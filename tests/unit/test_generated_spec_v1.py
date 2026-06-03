import pytest
from pydantic import ValidationError

from webarchiver.ai.generated_spec import (
    GeneratedSpecV1,
    compile_generated_spec_to_script_plan,
    generated_spec_validation_feedback,
)


def _valid_spec_payload() -> dict[str, object]:
    return {
        "site_profile": {
            "site_name": "Example News",
            "domains": [" Example.com ", "example.com"],
            "site_type": "news",
            "page_types": ["list", "article"],
            "risk_flags": ["pagination_variance"],
            "capture_goals": ["Save article facts and source evidence"],
            "confidence": 0.84,
        },
        "route_spec": {
            "routes": [
                {
                    "name": "article",
                    "url_patterns": ["https://example.com/articles/*"],
                    "page_type": "article",
                    "extraction_target": "article_record",
                }
            ],
            "default_route": "article",
        },
        "extraction_spec": {
            "record_type": "article_record",
            "fields": [
                {"name": "url", "field_type": "url", "required": True, "description": "Canonical URL"},
                {"name": "title", "field_type": "string", "required": True, "description": "Headline"},
            ],
            "key_fields": ["url"],
            "quality_expectations": ["title should be non-empty"],
        },
        "save_policy": {
            "useful_information": ["article title", "canonical URL"],
            "template_noise": ["navigation", "footer"],
            "evidence_requirements": ["source URL"],
            "raw_capture_policy": "optional",
        },
        "action_plan": {
            "steps": [
                {"name": "fetch", "capability": "requests_fetch", "description": "Fetch article HTML"},
                {"name": "extract", "capability": "extract_structured", "description": "Extract article fields"},
                {"name": "enqueue", "capability": "emit_discovered_url", "description": "Queue related links"},
            ]
        },
        "capability_policy": {
            "requested_capabilities": [
                "requests_fetch",
                "extract_structured",
                "emit_discovered_url",
                "requests_fetch",
            ],
            "allowed_capabilities": [
                "requests_fetch",
                "extract_structured",
                "emit_discovered_url",
            ],
        },
        "change_plan": {
            "decision": "generate",
            "reason": "Generate an article crawler for repeated structured article pages.",
            "change_type": "initial_site_package",
            "data_policy": {
                "store_record_view": True,
                "store_body": False,
                "store_artifacts": [],
                "use_global_url_table": True,
                "use_global_capture_artifact_path": False,
                "use_custom_tables": False,
                "custom_tables": [],
                "url_storage_strategy": "llm_decides",
            },
            "migration_policy": {"production_data_action": "none", "recrawl_needed": False},
            "assert_policy": {"new_asserts": ["record", "render"], "failure_freeze_scope": "apex"},
            "render_impact": "Render article record_view through the routed numbered script.",
            "rollback_plan": "Reject candidate or restore the previous approved package tag.",
        },
    }


def test_generated_spec_v1_normalizes_policy_and_produces_review_summary() -> None:
    spec = GeneratedSpecV1.model_validate(_valid_spec_payload())

    assert spec.spec_version == "generated-spec-v1"
    assert spec.site_profile.domains == ["example.com"]
    assert spec.capability_policy.status == "allowed"
    assert spec.capability_policy.requested_capabilities == [
        "requests_fetch",
        "extract_structured",
        "emit_discovered_url",
    ]

    assert spec.review_summary() == {
        "spec_version": "generated-spec-v1",
        "decision": "generate",
        "site": "Example News",
        "domains": ["example.com"],
        "route_count": 1,
        "route_matcher_styles": ["url_patterns"],
        "record_type": "article_record",
        "required_fields": ["url", "title"],
        "save_policy": {
            "useful_information_count": 2,
            "template_noise_count": 2,
            "raw_capture_policy": "optional",
        },
        "requested_capabilities": ["requests_fetch", "extract_structured", "emit_discovered_url"],
        "capability_status": "allowed",
        "browser_action_count": 0,
        "workflow_graph": {
            "step_count": 3,
            "fetch_step_count": 1,
            "browser_step_count": 0,
            "extraction_step_count": 1,
            "link_step_count": 0,
            "emit_step_count": 1,
        },
        "change_plan": _valid_spec_payload()["change_plan"],
    }


def test_generated_spec_v1_accepts_field_quality_expectations_for_declared_fields() -> None:
    payload = _valid_spec_payload()
    extraction_spec = payload["extraction_spec"]
    assert isinstance(extraction_spec, dict)
    extraction_spec["field_quality_expectations"] = [
        {
            "field": "title",
            "quality_expectations": ["non-empty after trimming", "not a navigation label", "non-empty after trimming"],
            "evidence_selectors": ["h1", "article [data-title]", "h1"],
        }
    ]

    spec = GeneratedSpecV1.model_validate(payload)
    plan = compile_generated_spec_to_script_plan(spec)

    expected_expectations = [
        {
            "field": "title",
            "quality_expectations": ["non-empty after trimming", "not a navigation label"],
            "evidence_selectors": ["h1", "article [data-title]"],
            "evidence_required": True,
        }
    ]
    assert spec.review_summary()["field_quality_expectations"] == [
        {
            "field": "title",
            "quality_expectation_count": 2,
            "evidence_selector_count": 2,
            "evidence_required": True,
        }
    ]
    assert plan["extraction_schema"]["field_quality_expectations"] == expected_expectations
    assert plan["template_hints"]["generated_spec_field_quality_expectations"] == expected_expectations


def test_generated_spec_v1_accepts_selector_artifacts_for_declared_fields() -> None:
    payload = _valid_spec_payload()
    extraction_spec = payload["extraction_spec"]
    assert isinstance(extraction_spec, dict)
    extraction_spec["selector_artifacts"] = [
        {
            "field": "title",
            "primary_selector": " h1.article-title ",
            "fallback_selectors": ["article h1", "meta[property='og:title']", "article h1"],
            "dom_region": "main",
            "selector_fingerprint": " selector-hash-title ",
            "confidence_threshold": 0.72,
            "relocation_strategy": "adaptive",
        }
    ]

    spec = GeneratedSpecV1.model_validate(payload)
    plan = compile_generated_spec_to_script_plan(spec)

    expected = [
        {
            "field": "title",
            "primary_selector": "h1.article-title",
            "fallback_selectors": ["article h1", "meta[property='og:title']"],
            "dom_region": "main",
            "selector_fingerprint": "selector-hash-title",
            "confidence_threshold": 0.72,
            "relocation_strategy": "adaptive",
        }
    ]
    assert spec.review_summary()["selector_artifacts"] == {
        "selector_artifact_count": 1,
        "fields": ["title"],
        "relocation_strategies": ["adaptive"],
        "average_confidence_threshold": 0.72,
    }
    assert plan["extraction_schema"]["selector_artifacts"] == expected
    assert plan["template_hints"]["generated_spec_selector_artifacts"] == expected


def test_generated_spec_v1_rejects_selector_artifact_for_unknown_field() -> None:
    payload = _valid_spec_payload()
    extraction_spec = payload["extraction_spec"]
    assert isinstance(extraction_spec, dict)
    extraction_spec["selector_artifacts"] = [
        {
            "field": "author",
            "primary_selector": ".byline",
            "dom_region": "main",
            "selector_fingerprint": "selector-hash-author",
            "confidence_threshold": 0.8,
        }
    ]

    with pytest.raises(ValidationError, match="selector_artifact references unknown field: author"):
        GeneratedSpecV1.model_validate(payload)


def test_generated_spec_v1_exposes_incremental_cursor_for_review_and_compilation() -> None:
    payload = _valid_spec_payload()
    extraction_spec = payload["extraction_spec"]
    assert isinstance(extraction_spec, dict)
    fields = extraction_spec["fields"]
    assert isinstance(fields, list)
    fields.append({"name": "updated_at", "field_type": "datetime", "required": True})
    extraction_spec["incremental_cursor_field"] = " updated_at "

    spec = GeneratedSpecV1.model_validate(payload)
    plan = compile_generated_spec_to_script_plan(spec)

    assert spec.extraction_spec.incremental_cursor_field == "updated_at"
    assert spec.review_summary()["record_identity"] == {
        "key_fields": ["url"],
        "incremental_cursor_field": "updated_at",
    }
    assert plan["extraction_schema"]["incremental_cursor_field"] == "updated_at"
    assert plan["template_hints"]["generated_spec_review_summary"]["record_identity"] == {
        "key_fields": ["url"],
        "incremental_cursor_field": "updated_at",
    }


def test_generated_spec_v1_rejects_unknown_incremental_cursor_field() -> None:
    payload = _valid_spec_payload()
    extraction_spec = payload["extraction_spec"]
    assert isinstance(extraction_spec, dict)
    extraction_spec["incremental_cursor_field"] = "updated_at"

    with pytest.raises(ValidationError, match="incremental_cursor_field not defined in fields: updated_at"):
        GeneratedSpecV1.model_validate(payload)


def test_generated_spec_v1_rejects_field_quality_expectations_for_unknown_fields() -> None:
    payload = _valid_spec_payload()
    extraction_spec = payload["extraction_spec"]
    assert isinstance(extraction_spec, dict)
    extraction_spec["field_quality_expectations"] = [
        {
            "field": "author",
            "quality_expectations": ["must appear in article byline"],
            "evidence_selectors": ["[rel='author']"],
        }
    ]

    with pytest.raises(ValidationError, match="field_quality_expectation references unknown field: author"):
        GeneratedSpecV1.model_validate(payload)


def test_generated_spec_validation_feedback_groups_paths_and_repair_instructions() -> None:
    payload = _valid_spec_payload()
    payload["save_policy"] = {
        "useful_information": [],
        "template_noise": ["navigation"],
        "evidence_requirements": [],
        "raw_capture_policy": "optional",
    }
    payload["action_plan"] = {
        "steps": [
            {
                "name": "open-listing",
                "capability": "browser_navigate",
                "description": "Open the listing page",
            }
        ]
    }
    payload["capability_policy"] = {
        "requested_capabilities": ["browser_navigate"],
        "allowed_capabilities": ["browser_navigate"],
    }
    with pytest.raises(ValidationError) as exc:
        GeneratedSpecV1.model_validate(payload)

    feedback = generated_spec_validation_feedback(exc.value)

    assert feedback["status"] == "invalid"
    assert feedback["error_count"] == 2
    assert feedback["errors"] == [
        {
            "path": "save_policy",
            "message": "Value error, save_policy useful_information must include at least one item",
            "type": "value_error",
        },
        {
            "path": "action_plan.steps.0",
            "message": "Value error, browser capability step requires browser_action",
            "type": "value_error",
        },
    ]
    assert feedback["repair_instructions"] == [
        "Add save_policy.useful_information with the target facts to preserve.",
        "Add browser_action with tool_name/action/target/acceptance for each browser capability step.",
    ]


def test_generated_spec_v1_comparable_dict_is_stable_for_semantically_same_payload() -> None:
    first = GeneratedSpecV1.model_validate(_valid_spec_payload()).comparable_dict()
    payload = _valid_spec_payload()
    site_profile = payload["site_profile"]
    assert isinstance(site_profile, dict)
    site_profile["domains"] = [" example.com ", "example.com"]
    second = GeneratedSpecV1.model_validate(payload).comparable_dict()

    assert first == second


def test_generated_spec_v1_accepts_route_package_style_matcher_payload() -> None:
    payload = _valid_spec_payload()
    route_spec = payload["route_spec"]
    assert isinstance(route_spec, dict)
    route_spec["routes"] = [
        {
            "name": "article",
            "matcher_style": "route_package",
            "matcher": {
                "entrypoint": "route_url",
                "path_prefixes": ["/article/", "/post/", "/article/"],
            },
            "page_type": "article",
            "extraction_target": "article_record",
        },
        {
            "name": "listing",
            "matcher_style": "route_package",
            "matcher": {
                "entrypoint": "route_url",
                "exact_paths": ["/"],
                "path_prefixes": ["/archive/"],
            },
            "page_type": "list",
            "extraction_target": "article_record",
        },
    ]

    spec = GeneratedSpecV1.model_validate(payload)

    assert spec.route_spec.routes[0].matcher_style == "route_package"
    assert spec.route_spec.routes[0].matcher is not None
    assert spec.route_spec.routes[0].matcher.path_prefixes == ["/article/", "/post/"]
    assert spec.review_summary()["route_matcher_styles"] == ["route_package"]
    comparable = spec.comparable_dict()
    routes = comparable["route_spec"]["routes"]
    assert routes[0]["matcher_style"] == "route_package"
    assert routes[0]["matcher"] == {
        "entrypoint": "route_url",
        "path_prefixes": ["/article/", "/post/"],
    }


def test_generated_spec_v1_rejects_route_package_matcher_without_path_rules() -> None:
    payload = _valid_spec_payload()
    route_spec = payload["route_spec"]
    assert isinstance(route_spec, dict)
    route_spec["routes"] = [
        {
            "name": "article",
            "matcher_style": "route_package",
            "matcher": {"entrypoint": "route_url"},
            "page_type": "article",
            "extraction_target": "article_record",
        }
    ]

    with pytest.raises(ValidationError, match="route package matcher must include at least one exact path or path prefix"):
        GeneratedSpecV1.model_validate(payload)


def test_generated_spec_v1_blocks_undeclared_action_capability() -> None:
    payload = _valid_spec_payload()
    action_plan = payload["action_plan"]
    assert isinstance(action_plan, dict)
    action_plan["steps"] = [
        {
            "name": "click",
            "capability": "browser_click",
            "description": "Click a tab before extraction",
            "browser_action": {
                "action": "click",
                "target": "button[data-tab='latest']",
                "acceptance": "Latest tab is selected",
            },
        }
    ]

    with pytest.raises(ValidationError, match="action capability not requested: browser_click"):
        GeneratedSpecV1.model_validate(payload)


def test_generated_spec_v1_accepts_proxy_fetch_without_browser_action() -> None:
    payload = _valid_spec_payload()
    payload["action_plan"] = {
        "steps": [
            {"name": "fetch-through-platform-proxy", "capability": "proxy_fetch", "description": "Fetch via platform proxy"},
            {"name": "extract", "capability": "extract_structured", "description": "Extract article fields"},
        ]
    }
    payload["capability_policy"] = {
        "requested_capabilities": ["proxy_fetch", "extract_structured"],
        "allowed_capabilities": ["proxy_fetch", "extract_structured"],
    }
    plan = compile_generated_spec_to_script_plan(GeneratedSpecV1.model_validate(payload))

    assert plan["template_hints"]["generated_spec_review_summary"]["requested_capabilities"] == [
        "proxy_fetch",
        "extract_structured",
    ]
    assert "requests_fetch" in plan["requested_capabilities"]


def test_generated_spec_v1_accepts_matching_browser_action_tool_name() -> None:
    payload = _valid_spec_payload()
    payload["action_plan"] = {
        "steps": [
            {
                "name": "open-latest-tab",
                "capability": "browser_click",
                "description": "Click the latest tab before extraction",
                "browser_action": {
                    "tool_name": "browser.click",
                    "action": "click",
                    "target": "button[data-tab='latest']",
                    "acceptance": "Latest articles are visible",
                },
            }
        ]
    }
    payload["capability_policy"] = {
        "requested_capabilities": ["browser_click"],
        "allowed_capabilities": ["browser_click"],
    }
    plan = compile_generated_spec_to_script_plan(GeneratedSpecV1.model_validate(payload))

    assert plan["template_hints"]["generated_spec_browser_action_plan"] == [
        {
            "step": "open-latest-tab",
            "capability": "browser_click",
            "tool_name": "browser.click",
            "action": "click",
            "target": "button[data-tab='latest']",
            "acceptance": "Latest articles are visible",
        }
    ]


def test_generated_spec_v1_compiles_browser_action_observation_instruction() -> None:
    payload = _valid_spec_payload()
    payload["action_plan"] = {
        "steps": [
            {
                "name": "open-latest-tab",
                "capability": "browser_click",
                "description": "Click the latest tab before extraction",
                "browser_action": {
                    "tool_name": "browser.click",
                    "action": "click",
                    "target": "button[data-tab='latest']",
                    "observation": "Find and validate the latest tab button before clicking it",
                    "acceptance": "Latest articles are visible",
                },
            }
        ]
    }
    payload["capability_policy"] = {
        "requested_capabilities": ["browser_click"],
        "allowed_capabilities": ["browser_click"],
    }
    plan = compile_generated_spec_to_script_plan(GeneratedSpecV1.model_validate(payload))

    assert plan["template_hints"]["generated_spec_browser_action_plan"] == [
        {
            "step": "open-latest-tab",
            "capability": "browser_click",
            "tool_name": "browser.click",
            "action": "click",
            "target": "button[data-tab='latest']",
            "observation": "Find and validate the latest tab button before clicking it",
            "acceptance": "Latest articles are visible",
        }
    ]
    assert plan["template_hints"]["generated_spec_review_summary"]["browser_observation_count"] == 1


def test_generated_spec_v1_rejects_mismatched_browser_action_tool_name() -> None:
    payload = _valid_spec_payload()
    payload["action_plan"] = {
        "steps": [
            {
                "name": "open-latest-tab",
                "capability": "browser_click",
                "description": "Click the latest tab before extraction",
                "browser_action": {
                    "tool_name": "browser.navigate",
                    "action": "click",
                    "target": "button[data-tab='latest']",
                    "acceptance": "Latest articles are visible",
                },
            }
        ]
    }
    payload["capability_policy"] = {
        "requested_capabilities": ["browser_click"],
        "allowed_capabilities": ["browser_click"],
    }
    with pytest.raises(ValidationError, match="browser_action.tool_name must be browser.click for browser_click"):
        GeneratedSpecV1.model_validate(payload)


def test_generated_spec_v1_rejects_browser_capability_without_browser_action() -> None:
    payload = _valid_spec_payload()
    payload["action_plan"] = {
        "steps": [
            {
                "name": "open-listing",
                "capability": "browser_navigate",
                "description": "Open the listing page in a browser session",
            }
        ]
    }
    payload["capability_policy"] = {
        "requested_capabilities": ["browser_navigate"],
        "allowed_capabilities": ["browser_navigate"],
    }
    with pytest.raises(ValidationError, match="browser capability step requires browser_action"):
        GeneratedSpecV1.model_validate(payload)


def test_compile_generated_spec_preserves_browser_screenshot_runtime_capability() -> None:
    payload = _valid_spec_payload()
    payload["action_plan"] = {
        "steps": [
            {
                "name": "capture-proof",
                "capability": "browser_screenshot",
                "description": "Capture a screenshot for trial evidence",
                "browser_action": {
                    "action": "screenshot",
                    "target": "main.article",
                    "acceptance": "Screenshot shows the article body",
                },
            },
            {"name": "extract", "capability": "extract_structured", "description": "Extract article fields"},
        ]
    }
    payload["capability_policy"] = {
        "requested_capabilities": ["browser_screenshot", "extract_structured"],
        "allowed_capabilities": ["browser_screenshot", "extract_structured"],
    }
    plan = compile_generated_spec_to_script_plan(GeneratedSpecV1.model_validate(payload))

    assert "browser_screenshot" in plan["requested_capabilities"]


def test_compile_generated_spec_preserves_browser_type_runtime_capability() -> None:
    payload = _valid_spec_payload()
    payload["action_plan"] = {
        "steps": [
            {
                "name": "search-topic",
                "capability": "browser_type",
                "description": "Type a topic query into the search box",
                "browser_action": {
                    "action": "type",
                    "target": "input[name='q']",
                    "acceptance": "Search box contains the topic query",
                },
            },
            {"name": "extract", "capability": "extract_structured", "description": "Extract article fields"},
        ]
    }
    payload["capability_policy"] = {
        "requested_capabilities": ["browser_type", "extract_structured"],
        "allowed_capabilities": ["browser_type", "extract_structured"],
    }
    plan = compile_generated_spec_to_script_plan(GeneratedSpecV1.model_validate(payload))

    assert "browser_type" in plan["requested_capabilities"]


def test_generated_spec_v1_rejects_save_policy_without_useful_information() -> None:
    payload = _valid_spec_payload()
    payload["save_policy"] = {
        "useful_information": [],
        "template_noise": ["navigation"],
        "evidence_requirements": ["source URL"],
        "raw_capture_policy": "optional",
    }

    with pytest.raises(ValidationError, match="save_policy useful_information must include at least one item"):
        GeneratedSpecV1.model_validate(payload)


def test_generated_spec_v1_rejects_save_policy_without_evidence_requirements() -> None:
    payload = _valid_spec_payload()
    payload["save_policy"] = {
        "useful_information": ["article title"],
        "template_noise": ["navigation"],
        "evidence_requirements": [],
        "raw_capture_policy": "optional",
    }

    with pytest.raises(ValidationError, match="save_policy evidence_requirements must include at least one item"):
        GeneratedSpecV1.model_validate(payload)


def test_generated_spec_v1_accepts_refuse_generation_decision() -> None:
    spec = GeneratedSpecV1.model_validate(
        {
            "decision": "refuse_generation",
            "refusal_reason": "low template repetition",
            "recommended_action": "keep_default_capture",
            "change_plan": {
                "decision": "refuse_generation",
                "reason": "low template repetition",
                "change_type": "refusal",
                "render_impact": "No site AI renderer will be promoted.",
                "rollback_plan": "Continue default capture.",
            },
        }
    )

    assert spec.review_summary() == {
        "spec_version": "generated-spec-v1",
        "decision": "refuse_generation",
        "refusal_reason": "low template repetition",
        "recommended_action": "keep_default_capture",
        "change_plan": {
            "decision": "refuse_generation",
            "reason": "low template repetition",
            "change_type": "refusal",
            "data_policy": {
                "store_record_view": True,
                "store_body": False,
                "store_artifacts": [],
                "use_global_url_table": True,
                "use_global_capture_artifact_path": False,
                "use_custom_tables": False,
                "custom_tables": [],
                "url_storage_strategy": "llm_decides",
            },
            "migration_policy": {"production_data_action": "none", "recrawl_needed": False},
            "assert_policy": {"new_asserts": [], "failure_freeze_scope": "apex"},
            "render_impact": "No site AI renderer will be promoted.",
            "rollback_plan": "Continue default capture.",
        },
    }
    with pytest.raises(ValueError):
        compile_generated_spec_to_script_plan(spec)
