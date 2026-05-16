import pytest
from pydantic import ValidationError

from webarchiver.ai.generated_spec import GeneratedSpecV1, compile_generated_spec_to_script_plan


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
        "action_plan": {
            "steps": [
                {"name": "fetch", "capability": "requests_fetch", "description": "Fetch article HTML"},
                {"name": "extract", "capability": "extract_structured", "description": "Extract article fields"},
                {"name": "enqueue", "capability": "emit_discovered_url", "description": "Queue related links"},
            ],
            "fallback_strategy": "python_fallback",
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
        "python_fallback_script": {
            "script_name": "example_news_fallback",
            "reason": "Pagination needs custom handling if declarative routing fails.",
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
        "site": "Example News",
        "domains": ["example.com"],
        "route_count": 1,
        "route_matcher_styles": ["url_patterns"],
        "record_type": "article_record",
        "required_fields": ["url", "title"],
        "requested_capabilities": ["requests_fetch", "extract_structured", "emit_discovered_url"],
        "capability_status": "allowed",
        "fallback_script": "example_news_fallback",
    }


def test_generated_spec_v1_comparable_dict_is_stable_and_excludes_freeform_fallback_reason() -> None:
    first = GeneratedSpecV1.model_validate(_valid_spec_payload()).comparable_dict()
    payload = _valid_spec_payload()
    fallback = payload["python_fallback_script"]
    assert isinstance(fallback, dict)
    fallback["reason"] = "Different prose from a later model run."
    second = GeneratedSpecV1.model_validate(payload).comparable_dict()

    assert first == second
    assert "reason" not in first["python_fallback_script"]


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
        {"name": "click", "capability": "browser_click", "description": "Click a tab before extraction"}
    ]

    with pytest.raises(ValidationError, match="action capability not requested: browser_click"):
        GeneratedSpecV1.model_validate(payload)


def test_generated_spec_v1_rejects_fallback_script_without_reason() -> None:
    payload = _valid_spec_payload()
    payload["python_fallback_script"] = {"script_name": "example_news_fallback"}

    with pytest.raises(ValidationError, match="fallback reason must be non-empty"):
        GeneratedSpecV1.model_validate(payload)


def test_compile_generated_spec_v1_to_legacy_script_plan_for_trial_path() -> None:
    spec = GeneratedSpecV1.model_validate(_valid_spec_payload())

    plan = compile_generated_spec_to_script_plan(spec)

    assert plan["script_name"] == "example_news_fallback"
    assert plan["transport"] == "webarchiver.capture.requests_capture.fetch_url"
    assert plan["script_tables"] == ["example_news_fallback_article_record_records"]
    assert plan["render_label"] == "generated:example_news_fallback"
    assert plan["requested_capabilities"] == [
        "http_get",
        "structured_extraction",
        "schema_declaration",
        "link_discovery",
    ]
    assert plan["extraction_schema"]["record_type"] == "article_record"
    assert plan["template_hints"]["generated_spec_version"] == "generated-spec-v1"
    assert plan["template_hints"]["generated_spec_review_summary"]["record_type"] == "article_record"
    assert plan["template_hints"]["generated_spec_route_matcher_styles"] == ["url_patterns"]
