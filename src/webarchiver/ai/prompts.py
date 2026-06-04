from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from webarchiver.ai.generated_spec import GeneratedSpecV1


@dataclass(frozen=True, slots=True)
class PromptVersion:
    key: str
    version: str
    stage: str
    instructions: str
    schema_name: str
    response_schema: dict[str, Any]

    def metadata(self) -> dict[str, object]:
        return {
            "key": self.key,
            "version": self.version,
            "stage": self.stage,
            "schema_name": self.schema_name,
            "instructions": self.instructions,
            "response_schema": self.response_schema,
        }


SITE_PROFILE_PROMPT = PromptVersion(
    key="webarchiver.site_profile",
    version="2026-05-12.1",
    stage="profile",
    instructions=(
        "Analyze these WebArchiver crawler samples. Return only JSON matching the schema. "
        "Use any profile.template_structure evidence (an induced cross-page template tree with a FIXED "
        "skeleton and VARIANT/ITERATOR data slots) to identify DOM patterns, repeated blocks, pagination, forms, "
        "auth-wall risks, page types, URL patterns, list-detail relationships, and a safe script name."
    ),
    schema_name="webarchiver_site_profile",
    response_schema={
        "type": "object",
        "additionalProperties": False,
        "required": [
            "suggested_script_name",
            "page_types",
            "url_patterns",
            "list_detail_relationships",
            "risk_flags",
            "confidence",
        ],
        "properties": {
            "suggested_script_name": {"type": "string"},
            "page_types": {"type": "array", "items": {"type": "string"}},
            "url_patterns": {"type": "array", "items": {"type": "string"}},
            "list_detail_relationships": {"type": "array", "items": {"type": "string"}},
            "risk_flags": {"type": "array", "items": {"type": "string"}},
            "confidence": {"type": "number"},
        },
    },
)

GENERATED_SPEC_PROMPT = PromptVersion(
    key="webarchiver.generated_spec_v1",
    version="2026-05-16.1",
    stage="generate_spec",
    instructions=(
        "Create a WebArchiver Generated Spec v1. Return JSON only. "
        "When the provider exposes tools, you may freely call them before returning the final JSON: query apex URLs, "
        "captures, artifacts, allowed system tables, declared script-owned tables, capture summaries, fetch extra "
        "samples, read/write local or global notes, declare change-plan intents, and declare reviewed "
        "table/global-URL/artifact/capture-artifact/script-file writes. Use paginated/count/summary "
        "tool results rather than asking for raw full-site input. "
        "Set decision to refuse_generation, include refusal_reason, and recommended_action keep_default_capture "
        "when the site has low template repetition and no repeated structured data across URLs; this is a valid outcome, not an error. "
        "Do not return raw Python source. Prefer route_package matcher_style with route_url exact_paths "
        "or path_prefixes when sample URLs show stable path routes. Declare runtime capabilities using "
        "requests_fetch, proxy_fetch, browser_navigate, browser_click, browser_type, browser_wait, browser_scroll, browser_screenshot, "
        "extract_structured, collect_links, emit_capture, emit_discovered_url. For action_plan steps that use "
        "browser_navigate, browser_click, browser_type, browser_wait, browser_scroll, or browser_screenshot, include a "
        "browser_action object whose action is navigate, click, type, wait, scroll, or screenshot and whose target "
        "and acceptance fields are reviewable; include observation when the step should first validate visible page state; "
        "include tool_name as browser.navigate, browser.click, browser.type, "
        "browser.wait, browser.scroll, or browser.screenshot when declaring the concrete browser tool. "
        "Include save_policy with useful_information, template_noise, evidence_requirements, and raw_capture_policy "
        "so reviewers can see what the crawler should save and what template noise it should avoid. "
        "Treat record_view as the durable output for a site-specific crawler: preserve useful facts, full body text "
        "when it is useful data, and required artifact references, but do not preserve repeated page chrome as data. "
        "Variable content is not automatically useful data; classify ads, recommendations, previous/next links, "
        "pagination chrome, login banners, cookie banners, and sidebar trends as template_noise when they are not "
        "part of the user's target information. Prefer raw_capture_policy structured_only unless raw HTML is required "
        "as evidence for this site. "
        "When declaring extraction_spec fields, include field_quality_expectations for fields whose correctness depends "
        "on page evidence, with quality_expectations and evidence_selectors that point to source DOM/content evidence. "
        "When decision is generate, include the complete site_profile, route_spec, extraction_spec, save_policy, action_plan, "
        "capability_policy, and an LLM-authored change_plan with decision, reason, change_type, data_policy, "
        "migration_policy, assert_policy, render_impact, and rollback_plan because Generated Spec v1 compiles "
        "deterministically from the typed spec. For each route, include an extractor file name when separate scripts "
        "would make review clearer, and include required_selectors when a route must prove a page shape. When refusing, "
        "include a refusal change_plan as well."
    ),
    schema_name="webarchiver_generated_spec_v1",
    response_schema=GeneratedSpecV1.model_json_schema(mode="validation"),
)

SCRIPT_GENERATION_PROMPT = PromptVersion(
    key="webarchiver.script_generation_plan",
    version="2026-05-29.1",
    stage="generate",
    instructions=(
        "Create a constrained WebArchiver generated-script plan. Return JSON only. "
        "Do not return raw Python source. The runtime will write the script through its template writer. "
        "Use profile.template_structure evidence (the induced template tree: FIXED skeleton selectors plus "
        "VARIANT/ITERATOR data slots with learned envelopes) when choosing transport, template hints, traversal "
        "assumptions, and extraction fields. "
        "Declare requested_capabilities using only these runtime capabilities: requests_fetch, proxy_fetch, "
        "browser_navigate, browser_click, browser_type, browser_wait, browser_scroll, browser_screenshot, "
        "extract_structured, collect_links, emit_capture, emit_discovered_url; schema_declaration may be included "
        "as non-runtime schema evidence. "
        "Use transport webarchiver.capture.requests_capture.fetch_url unless a later policy allows another transport. "
        "When samples show stable structured records, include an extraction_schema with record_type, fields, "
        "and key_fields so trial evaluation can score required extracted fields, and include extract_structured "
        "in requested_capabilities."
    ),
    schema_name="webarchiver_script_generation_plan",
    response_schema={
        "type": "object",
        "additionalProperties": False,
        "required": [
            "script_name",
            "transport",
            "script_tables",
            "render_label",
            "template_hints",
            "validation_notes",
            "requested_capabilities",
            "extraction_schema",
        ],
        "properties": {
            "script_name": {"type": "string"},
            "transport": {"type": "string"},
            "script_tables": {"type": "array", "items": {"type": "string"}},
            "render_label": {"type": "string"},
            "template_hints": {"type": "object", "additionalProperties": False, "properties": {}, "required": []},
            "validation_notes": {"type": "array", "items": {"type": "string"}},
            "requested_capabilities": {"type": "array", "items": {"type": "string"}},
            "extraction_schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["record_type", "fields", "key_fields"],
                "properties": {
                    "record_type": {"type": "string"},
                    "fields": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["name", "field_type", "required", "description"],
                            "properties": {
                                "name": {"type": "string"},
                                "field_type": {
                                    "type": "string",
                                    "enum": [
                                        "string",
                                        "number",
                                        "integer",
                                        "boolean",
                                        "datetime",
                                        "url",
                                        "text",
                                        "object",
                                        "array",
                                    ],
                                },
                                "required": {"type": "boolean"},
                                "description": {"type": "string"},
                            },
                        },
                    },
                    "key_fields": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
)

PAGE_SUMMARY_PROMPT = PromptVersion(
    key="webarchiver.page_summary",
    version="2026-05-12.1",
    stage="summarize_page",
    instructions=(
        "Summarize this WebArchiver page snapshot for operator review and downstream extraction. "
        "Return JSON only. Keep the summary factual, avoid inventing facts not present in the snapshot, "
        "use profile.template_structure evidence when present, and flag content risks that may affect extraction quality or trust."
    ),
    schema_name="webarchiver_page_summary",
    response_schema={
        "type": "object",
        "additionalProperties": False,
        "required": [
            "summary",
            "content_type",
            "language",
            "topics",
            "risk_flags",
            "confidence",
        ],
        "properties": {
            "summary": {"type": "string"},
            "content_type": {"type": "string"},
            "language": {"type": "string"},
            "topics": {"type": "array", "items": {"type": "string"}},
            "risk_flags": {"type": "array", "items": {"type": "string"}},
            "confidence": {"type": "number"},
        },
    },
)


SITE_AI_PRODUCTION_REVIEW_PROMPT = PromptVersion(
    key="webarchiver.siteai_production_review",
    version="2026-06-02.1",
    stage="site_ai_production_review",
    instructions=(
        "Review a production site AI crawler from compressed record, contract, failure, change_plan, notes hash, "
        "and Git evidence. Return JSON only. Do not request or assume raw HTML. Choose decision continue, "
        "freeze_and_rewrite, request_human_review, or update_notes. Use freeze_and_rewrite for route, structure, "
        "record, render, approved-tag, or data-quality failures that can corrupt production records."
    ),
    schema_name="webarchiver_site_ai_production_review",
    response_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["decision", "reason", "note"],
        "properties": {
            "decision": {
                "type": "string",
                "enum": ["continue", "freeze_and_rewrite", "request_human_review", "update_notes"],
            },
            "reason": {"type": "string"},
            "note": {"type": "string"},
            "note_updates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["scope", "key", "content"],
                    "properties": {
                        "scope": {"type": "string", "enum": ["local", "global"]},
                        "key": {"type": "string"},
                        "content": {"type": "string"},
                    },
                },
            },
        },
    },
)
