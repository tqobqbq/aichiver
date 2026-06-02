from __future__ import annotations

import re
from typing import Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from webarchiver.extract.schemas import ExtractionSchema

_DEFAULT_REQUESTS_TRANSPORT = "webarchiver.capture.requests_capture.fetch_url"
_DEFAULT_TRANSPORT_CAPABILITY = "requests_fetch"
_T = TypeVar("_T")


GeneratedSpecCapability = Literal[
    "requests_fetch",
    "proxy_fetch",
    "browser_navigate",
    "browser_click",
    "browser_type",
    "browser_wait",
    "browser_scroll",
    "browser_screenshot",
    "extract_structured",
    "collect_links",
    "emit_capture",
    "emit_discovered_url",
]


class BrowserActionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_name: Literal[
        "browser.navigate",
        "browser.click",
        "browser.type",
        "browser.wait",
        "browser.scroll",
        "browser.screenshot",
    ] | None = None
    action: Literal["navigate", "click", "type", "wait", "scroll", "screenshot"]
    target: str
    observation: str | None = None
    acceptance: str

    @field_validator("target", "observation", "acceptance")
    @classmethod
    def _strip_action_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            raise ValueError("value must be non-empty")
        return text


class SiteProfileSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_name: str
    domains: list[str]
    site_type: str
    page_types: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)
    capture_goals: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)

    @field_validator("site_name", "site_type")
    @classmethod
    def _strip_required_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("value must be non-empty")
        return text

    @field_validator("domains")
    @classmethod
    def _normalize_domains(cls, value: list[str]) -> list[str]:
        domains = _dedupe_non_empty(value, lower=True)
        if not domains:
            raise ValueError("domains must include at least one domain")
        return domains

    @field_validator("page_types", "risk_flags", "capture_goals")
    @classmethod
    def _normalize_text_list(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)


class RoutePackageMatcherSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entrypoint: Literal["route_url"] = "route_url"
    exact_paths: list[str] = Field(default_factory=list)
    path_prefixes: list[str] = Field(default_factory=list)

    @field_validator("exact_paths", "path_prefixes")
    @classmethod
    def _normalize_paths(cls, value: list[str]) -> list[str]:
        paths = _dedupe_non_empty(value)
        invalid = [path for path in paths if not path.startswith("/")]
        if invalid:
            raise ValueError("route package matcher paths must start with /")
        return paths

    @model_validator(mode="after")
    def validate_path_rules(self) -> "RoutePackageMatcherSpec":
        if not self.exact_paths and not self.path_prefixes:
            raise ValueError("route package matcher must include at least one exact path or path prefix")
        return self


class RouteSpecRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    matcher_style: Literal["url_patterns", "route_package"] = "url_patterns"
    url_patterns: list[str] = Field(default_factory=list)
    matcher: RoutePackageMatcherSpec | None = None
    page_type: str
    extraction_target: str
    extractor: str | None = None
    required_selectors: list[str] = Field(default_factory=list)

    @field_validator("name", "page_type", "extraction_target")
    @classmethod
    def _strip_required_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("value must be non-empty")
        return text

    @field_validator("url_patterns")
    @classmethod
    def _normalize_patterns(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)

    @field_validator("required_selectors")
    @classmethod
    def _normalize_required_selectors(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)

    @field_validator("extractor")
    @classmethod
    def _normalize_extractor(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        if text.startswith("/") or ".." in text.replace("\\", "/").split("/"):
            raise ValueError("route extractor must stay inside the package scripts directory")
        if not text.endswith(".py"):
            raise ValueError("route extractor must be a Python file")
        return text

    @model_validator(mode="after")
    def validate_matcher_shape(self) -> "RouteSpecRule":
        if self.matcher_style == "url_patterns":
            if not self.url_patterns:
                raise ValueError("route url_patterns must include at least one pattern")
            if self.matcher is not None:
                raise ValueError("url_patterns route matcher must not include route package matcher payload")
        elif self.matcher is None:
            raise ValueError("route_package matcher_style requires matcher payload")
        return self


class RouteSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    routes: list[RouteSpecRule]
    default_route: str | None = None

    @model_validator(mode="after")
    def validate_default_route(self) -> "RouteSpec":
        if not self.routes:
            raise ValueError("route_spec must include at least one route")
        if self.default_route is not None:
            self.default_route = self.default_route.strip()
            route_names = {route.name for route in self.routes}
            if self.default_route not in route_names:
                raise ValueError(f"default_route not defined in routes: {self.default_route}")
        return self


class FieldQualityExpectationSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    quality_expectations: list[str]
    evidence_selectors: list[str] = Field(default_factory=list)
    evidence_required: bool = True

    @field_validator("field")
    @classmethod
    def _strip_field(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("field quality expectation field must be non-empty")
        return text

    @field_validator("quality_expectations", "evidence_selectors")
    @classmethod
    def _normalize_quality_list(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)

    @model_validator(mode="after")
    def validate_quality_rules(self) -> "FieldQualityExpectationSpec":
        if not self.quality_expectations:
            raise ValueError("field_quality_expectation quality_expectations must include at least one item")
        if self.evidence_required and not self.evidence_selectors:
            raise ValueError("field_quality_expectation evidence_selectors are required when evidence_required is true")
        return self


class SelectorArtifactSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    primary_selector: str
    fallback_selectors: list[str] = Field(default_factory=list)
    dom_region: Literal["main", "article", "list", "nav", "aside", "footer", "header", "unknown"] = "unknown"
    selector_fingerprint: str
    confidence_threshold: float = Field(default=0.8, ge=0.0, le=1.0)
    relocation_strategy: Literal["none", "adaptive", "manual_review"] = "manual_review"

    @field_validator("field", "primary_selector", "selector_fingerprint")
    @classmethod
    def _strip_required_selector_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("selector artifact value must be non-empty")
        return text

    @field_validator("fallback_selectors")
    @classmethod
    def _normalize_fallback_selectors(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)


class ExtractionSpec(ExtractionSchema):
    quality_expectations: list[str] = Field(default_factory=list)
    field_quality_expectations: list[FieldQualityExpectationSpec] = Field(default_factory=list)
    selector_artifacts: list[SelectorArtifactSpec] = Field(default_factory=list)
    incremental_cursor_field: str | None = None

    @field_validator("quality_expectations")
    @classmethod
    def _normalize_quality_expectations(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)

    @field_validator("incremental_cursor_field")
    @classmethod
    def _normalize_incremental_cursor_field(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        return text or None

    @model_validator(mode="after")
    def validate_field_quality_expectations(self) -> "ExtractionSpec":
        field_names = {field.name for field in self.fields}
        for expectation in self.field_quality_expectations:
            if expectation.field not in field_names:
                raise ValueError(f"field_quality_expectation references unknown field: {expectation.field}")
        for artifact in self.selector_artifacts:
            if artifact.field not in field_names:
                raise ValueError(f"selector_artifact references unknown field: {artifact.field}")
        if self.incremental_cursor_field is not None and self.incremental_cursor_field not in field_names:
            raise ValueError(f"incremental_cursor_field not defined in fields: {self.incremental_cursor_field}")
        return self


class SavePolicySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    useful_information: list[str]
    template_noise: list[str] = Field(default_factory=list)
    evidence_requirements: list[str] = Field(default_factory=list)
    raw_capture_policy: Literal["required", "optional", "structured_only"] = "optional"

    @field_validator("useful_information", "template_noise", "evidence_requirements")
    @classmethod
    def _normalize_policy_list(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)

    @model_validator(mode="after")
    def validate_useful_information(self) -> "SavePolicySpec":
        if not self.useful_information:
            raise ValueError("save_policy useful_information must include at least one item")
        if not self.evidence_requirements:
            raise ValueError("save_policy evidence_requirements must include at least one item")
        return self


class GeneratedStoragePolicySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    store_record_view: bool = True
    store_body: bool = False
    store_artifacts: list[str] = Field(default_factory=list)
    use_global_url_table: bool = True
    use_global_capture_artifact_path: bool = False
    use_custom_tables: bool = False
    custom_tables: list[str] = Field(default_factory=list)
    url_storage_strategy: Literal["global_url_table", "custom_table", "both", "none", "llm_decides"] = "llm_decides"

    @field_validator("store_artifacts", "custom_tables")
    @classmethod
    def _normalize_items(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)


class GeneratedMigrationPolicySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    production_data_action: Literal["none", "copy", "overwrite", "migrate", "llm_review_needed"] = "none"
    recrawl_needed: bool = False


class GeneratedAssertPolicySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_asserts: list[str] = Field(default_factory=list)
    failure_freeze_scope: Literal["apex", "route", "none"] = "apex"

    @field_validator("new_asserts")
    @classmethod
    def _normalize_asserts(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)


class GeneratedChangePlanSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["generate", "rewrite", "refuse", "refuse_generation", "migrate", "hold_for_human"]
    reason: str
    change_type: str
    data_policy: GeneratedStoragePolicySpec = Field(default_factory=GeneratedStoragePolicySpec)
    migration_policy: GeneratedMigrationPolicySpec = Field(default_factory=GeneratedMigrationPolicySpec)
    assert_policy: GeneratedAssertPolicySpec = Field(default_factory=GeneratedAssertPolicySpec)
    render_impact: str = ""
    rollback_plan: str = ""

    @field_validator("reason", "change_type")
    @classmethod
    def _strip_required_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("value must be non-empty")
        return text


class ActionPlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    capability: GeneratedSpecCapability
    description: str
    browser_action: BrowserActionSpec | None = None

    @field_validator("name", "description")
    @classmethod
    def _strip_required_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("value must be non-empty")
        return text

    @model_validator(mode="after")
    def validate_browser_action(self) -> "ActionPlanStep":
        expected_action = _browser_action_for_capability(self.capability)
        if expected_action is None:
            if self.browser_action is not None:
                raise ValueError("non-browser capability step must not include browser_action")
            return self
        if self.browser_action is None:
            raise ValueError("browser capability step requires browser_action")
        if self.browser_action.action != expected_action:
            raise ValueError(f"browser_action.action must be {expected_action} for {self.capability}")
        expected_tool = _browser_tool_for_capability(self.capability)
        if self.browser_action.tool_name is not None and self.browser_action.tool_name != expected_tool:
            raise ValueError(f"browser_action.tool_name must be {expected_tool} for {self.capability}")
        return self


class ActionPlanSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[ActionPlanStep]

    @model_validator(mode="after")
    def validate_steps(self) -> "ActionPlanSpec":
        if not self.steps:
            raise ValueError("action_plan must include at least one step")
        return self


class CapabilityPolicySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requested_capabilities: list[GeneratedSpecCapability]
    allowed_capabilities: list[GeneratedSpecCapability]
    status: Literal["allowed", "blocked"] = "allowed"
    blocked_capabilities: list[GeneratedSpecCapability] = Field(default_factory=list)

    @field_validator("requested_capabilities", "allowed_capabilities", "blocked_capabilities")
    @classmethod
    def _normalize_capabilities(cls, value: list[GeneratedSpecCapability]) -> list[GeneratedSpecCapability]:
        return _dedupe_non_empty(value)

    @model_validator(mode="after")
    def validate_policy(self) -> "CapabilityPolicySpec":
        missing = [capability for capability in self.requested_capabilities if capability not in self.allowed_capabilities]
        if missing:
            self.status = "blocked"
            self.blocked_capabilities = _dedupe_non_empty([*self.blocked_capabilities, *missing])
        elif self.status == "blocked" and not self.blocked_capabilities:
            raise ValueError("blocked capability policy must explain blocked_capabilities")
        return self


class GeneratedSpecV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec_version: Literal["generated-spec-v1"] = "generated-spec-v1"
    decision: Literal["generate", "refuse_generation"] = "generate"
    refusal_reason: str | None = None
    recommended_action: Literal["keep_default_capture", "hold_for_human"] | None = None
    site_profile: SiteProfileSpec | None = None
    route_spec: RouteSpec | None = None
    extraction_spec: ExtractionSpec | None = None
    save_policy: SavePolicySpec | None = None
    action_plan: ActionPlanSpec | None = None
    capability_policy: CapabilityPolicySpec | None = None
    change_plan: GeneratedChangePlanSpec | None = None

    @field_validator("refusal_reason")
    @classmethod
    def _strip_refusal_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            raise ValueError("refusal_reason must be non-empty")
        return text

    @model_validator(mode="after")
    def validate_cross_references(self) -> "GeneratedSpecV1":
        if self.decision == "refuse_generation":
            if not self.refusal_reason:
                raise ValueError("refusal_reason is required when decision is refuse_generation")
            if self.recommended_action is None:
                raise ValueError("recommended_action is required when decision is refuse_generation")
            if self.change_plan is None:
                raise ValueError("change_plan is required when decision is refuse_generation")
            if self.change_plan.decision not in {"refuse", "refuse_generation"}:
                raise ValueError("refuse_generation decision requires refusal change_plan")
            return self
        missing = [
            name
            for name, value in (
                ("site_profile", self.site_profile),
                ("route_spec", self.route_spec),
                ("extraction_spec", self.extraction_spec),
                ("save_policy", self.save_policy),
                ("action_plan", self.action_plan),
                ("capability_policy", self.capability_policy),
                ("change_plan", self.change_plan),
            )
            if value is None
        ]
        if missing:
            raise ValueError(f"generate decision requires: {', '.join(missing)}")
        route_spec = _require(self.route_spec)
        extraction_spec = _require(self.extraction_spec)
        capability_policy = _require(self.capability_policy)
        route_targets = {route.extraction_target for route in route_spec.routes}
        if extraction_spec.record_type not in route_targets:
            raise ValueError(f"extraction record_type is not targeted by any route: {extraction_spec.record_type}")
        for step in _require(self.action_plan).steps:
            if step.capability not in capability_policy.requested_capabilities:
                raise ValueError(f"action capability not requested: {step.capability}")
        return self

    def review_summary(self) -> dict[str, object]:
        if self.decision == "refuse_generation":
            return {
                "spec_version": self.spec_version,
                "decision": self.decision,
                "refusal_reason": self.refusal_reason,
                "recommended_action": self.recommended_action,
                "change_plan": _require(self.change_plan).model_dump(mode="json", exclude_none=True),
            }
        site_profile = _require(self.site_profile)
        route_spec = _require(self.route_spec)
        extraction_spec = _require(self.extraction_spec)
        save_policy = _require(self.save_policy)
        capability_policy = _require(self.capability_policy)
        required_fields = [field.name for field in extraction_spec.fields if field.required]
        summary: dict[str, object] = {
            "spec_version": self.spec_version,
            "decision": self.decision,
            "site": site_profile.site_name,
            "domains": site_profile.domains,
            "route_count": len(route_spec.routes),
            "route_matcher_styles": _dedupe_non_empty([route.matcher_style for route in route_spec.routes]),
            "record_type": extraction_spec.record_type,
            "required_fields": required_fields,
            "save_policy": {
                "useful_information_count": len(save_policy.useful_information),
                "template_noise_count": len(save_policy.template_noise),
                "raw_capture_policy": save_policy.raw_capture_policy,
            },
            "requested_capabilities": capability_policy.requested_capabilities,
            "capability_status": capability_policy.status,
            "browser_action_count": len(_browser_action_plan_steps(self)),
            "workflow_graph": _workflow_graph_summary(self),
            "change_plan": _require(self.change_plan).model_dump(mode="json", exclude_none=True),
        }
        browser_observation_count = len(
            [
                step
                for step in self.action_plan.steps
                if step.browser_action is not None and step.browser_action.observation is not None
            ]
        )
        if browser_observation_count:
            summary["browser_observation_count"] = browser_observation_count
        if extraction_spec.incremental_cursor_field is not None:
            summary["record_identity"] = {
                "key_fields": list(extraction_spec.key_fields),
                "incremental_cursor_field": extraction_spec.incremental_cursor_field,
            }
        field_quality_expectations = _field_quality_expectation_summary(self)
        if field_quality_expectations:
            summary["field_quality_expectations"] = field_quality_expectations
        selector_artifacts = _selector_artifact_summary(self)
        if selector_artifacts is not None:
            summary["selector_artifacts"] = selector_artifacts
        return summary

    def comparable_dict(self) -> dict[str, object]:
        payload = self.model_dump(mode="json", exclude_none=True)
        _drop_empty_route_matcher_lists(payload)
        return payload


def _dedupe_non_empty(values: list[str], *, lower: bool = False) -> list[str]:
    normalized: list[str] = []
    for value in values:
        text = str(value).strip()
        if lower:
            text = text.lower()
        if text and text not in normalized:
            normalized.append(text)
    return normalized


def _require(value: _T | None) -> _T:
    if value is None:
        raise ValueError("generated spec is missing fields for generate decision")
    return value


def _drop_empty_route_matcher_lists(payload: dict[str, object]) -> None:
    route_spec = payload.get("route_spec")
    if not isinstance(route_spec, dict):
        return
    routes = route_spec.get("routes")
    if not isinstance(routes, list):
        return
    for route in routes:
        if not isinstance(route, dict):
            continue
        matcher = route.get("matcher")
        if not isinstance(matcher, dict):
            continue
        for key in ("exact_paths", "path_prefixes"):
            if matcher.get(key) == []:
                matcher.pop(key)


def compile_generated_spec_to_script_plan(spec: GeneratedSpecV1) -> dict[str, object]:
    if spec.decision != "generate":
        raise ValueError("refused generated spec cannot be compiled to a script plan")
    extraction_spec = _require(spec.extraction_spec)
    save_policy = _require(spec.save_policy)
    script_name = f"generated_{extraction_spec.record_type}"
    requested_capabilities = _capabilities_for_compiled_plan(spec)
    extraction_schema = extraction_spec.model_dump(mode="json", exclude_none=False)
    route_scripts = _route_scripts_for_spec(spec)
    return {
        "script_name": script_name,
        "transport": _DEFAULT_REQUESTS_TRANSPORT,
        "script_tables": [f"{script_name}_{extraction_spec.record_type}_records"],
        "route_scripts": route_scripts,
        "render_label": f"generated:{script_name}",
        "template_hints": {
            "generated_spec_version": spec.spec_version,
            "extraction_schema": extraction_schema,
            "generated_spec_review_summary": spec.review_summary(),
            "generated_spec_route_matcher_styles": spec.review_summary()["route_matcher_styles"],
            "generated_spec_save_policy": save_policy.model_dump(mode="json", exclude_none=True),
            "generated_spec_change_plan": _require(spec.change_plan).model_dump(mode="json", exclude_none=True),
            "generated_spec_browser_action_plan": _browser_action_plan_steps(spec),
            "generated_spec_field_quality_expectations": _field_quality_expectation_payload(spec),
            "generated_spec_selector_artifacts": _selector_artifact_payload(spec),
        },
        "validation_notes": [
            "compiled from GeneratedSpecV1 for trial script generation",
            "review save_policy useful_information/template_noise before promotion",
        ],
        "requested_capabilities": requested_capabilities,
        "extraction_schema": extraction_schema,
        "change_plan": _require(spec.change_plan).model_dump(mode="json", exclude_none=True),
    }


def generated_spec_validation_feedback(exc: ValidationError) -> dict[str, object]:
    errors = [
        {
            "path": _validation_error_path(error.get("loc", ())),
            "message": str(error.get("msg", "")),
            "type": str(error.get("type", "")),
        }
        for error in exc.errors()
    ]
    return {
        "status": "invalid",
        "error_count": len(errors),
        "errors": errors,
        "repair_instructions": _generated_spec_repair_instructions(errors),
    }


def _validation_error_path(loc: object) -> str:
    if not isinstance(loc, tuple):
        return "root"
    parts = [str(item) for item in loc if str(item)]
    return ".".join(parts) if parts else "root"


def _generated_spec_repair_instructions(errors: list[dict[str, object]]) -> list[str]:
    instructions: list[str] = []
    for error in errors:
        message = str(error.get("message", ""))
        path = str(error.get("path", ""))
        if "save_policy useful_information" in message:
            _append_unique(instructions, "Add save_policy.useful_information with the target facts to preserve.")
        if "save_policy evidence_requirements" in message:
            _append_unique(
                instructions,
                "Add save_policy.evidence_requirements with source evidence required for review.",
            )
        if "browser capability step requires browser_action" in message or path.startswith("action_plan.steps."):
            _append_unique(
                instructions,
                "Add browser_action with tool_name/action/target/acceptance for each browser capability step.",
            )
        if "field_quality_expectation references unknown field" in message:
            _append_unique(
                instructions,
                "Reference only fields declared in extraction_spec.fields from field_quality_expectations.",
            )
        if "selector_artifact references unknown field" in message:
            _append_unique(
                instructions,
                "Reference only fields declared in extraction_spec.fields from selector_artifacts.",
            )
        if "route package matcher must include" in message:
            _append_unique(
                instructions,
                "Add route_package matcher exact_paths or path_prefixes starting with /.",
            )
        if "action capability not requested" in message:
            _append_unique(
                instructions,
                "Add every action_plan capability to capability_policy.requested_capabilities.",
            )
    if not instructions:
        instructions.append("Return JSON that matches the GeneratedSpecV1 schema and fixes the listed paths.")
    return instructions


def _append_unique(values: list[str], value: str) -> None:
    if value not in values:
        values.append(value)


def _field_quality_expectation_payload(spec: GeneratedSpecV1) -> list[dict[str, object]]:
    extraction_spec = _require(spec.extraction_spec)
    return [
        expectation.model_dump(mode="json", exclude_none=True)
        for expectation in extraction_spec.field_quality_expectations
    ]


def _field_quality_expectation_summary(spec: GeneratedSpecV1) -> list[dict[str, object]]:
    extraction_spec = _require(spec.extraction_spec)
    return [
        {
            "field": expectation.field,
            "quality_expectation_count": len(expectation.quality_expectations),
            "evidence_selector_count": len(expectation.evidence_selectors),
            "evidence_required": expectation.evidence_required,
        }
        for expectation in extraction_spec.field_quality_expectations
    ]


def _selector_artifact_payload(spec: GeneratedSpecV1) -> list[dict[str, object]]:
    extraction_spec = _require(spec.extraction_spec)
    return [
        artifact.model_dump(mode="json", exclude_none=True)
        for artifact in extraction_spec.selector_artifacts
    ]


def _selector_artifact_summary(spec: GeneratedSpecV1) -> dict[str, object] | None:
    artifacts = _require(spec.extraction_spec).selector_artifacts
    if not artifacts:
        return None
    return {
        "selector_artifact_count": len(artifacts),
        "fields": _dedupe_non_empty([artifact.field for artifact in artifacts]),
        "relocation_strategies": _dedupe_non_empty([artifact.relocation_strategy for artifact in artifacts]),
        "average_confidence_threshold": round(
            sum(artifact.confidence_threshold for artifact in artifacts) / len(artifacts),
            2,
        ),
    }


def _workflow_graph_summary(spec: GeneratedSpecV1) -> dict[str, object]:
    capabilities = [step.capability for step in _require(spec.action_plan).steps]
    browser_capabilities = {
        "browser_navigate",
        "browser_click",
        "browser_type",
        "browser_wait",
        "browser_scroll",
        "browser_screenshot",
    }
    return {
        "step_count": len(capabilities),
        "fetch_step_count": len(
            [capability for capability in capabilities if capability in {"requests_fetch", "proxy_fetch"}]
        ),
        "browser_step_count": len([capability for capability in capabilities if capability in browser_capabilities]),
        "extraction_step_count": len([capability for capability in capabilities if capability == "extract_structured"]),
        "link_step_count": len([capability for capability in capabilities if capability == "collect_links"]),
        "emit_step_count": len(
            [capability for capability in capabilities if capability in {"emit_capture", "emit_discovered_url"}]
        ),
    }


def _browser_action_plan_steps(spec: GeneratedSpecV1) -> list[dict[str, object]]:
    steps = []
    for step in _require(spec.action_plan).steps:
        if step.browser_action is None:
            continue
        tool_name = step.browser_action.tool_name or _browser_tool_for_capability(step.capability)
        payload = {
            "step": step.name,
            "capability": step.capability,
            "tool_name": tool_name,
            "action": step.browser_action.action,
            "target": step.browser_action.target,
            "acceptance": step.browser_action.acceptance,
        }
        if step.browser_action.observation is not None:
            payload["observation"] = step.browser_action.observation
        steps.append(payload)
    return steps


def _browser_action_for_capability(capability: GeneratedSpecCapability) -> str | None:
    return {
        "browser_navigate": "navigate",
        "browser_click": "click",
        "browser_type": "type",
        "browser_wait": "wait",
        "browser_scroll": "scroll",
        "browser_screenshot": "screenshot",
    }.get(capability)


def _browser_tool_for_capability(capability: GeneratedSpecCapability) -> str | None:
    action = _browser_action_for_capability(capability)
    if action is None:
        return None
    return f"browser.{action}"


def _capabilities_for_compiled_plan(spec: GeneratedSpecV1) -> list[str]:
    capabilities: list[str] = []

    if _DEFAULT_TRANSPORT_CAPABILITY not in capabilities:
        capabilities.append(_DEFAULT_TRANSPORT_CAPABILITY)

    for capability in _require(spec.capability_policy).requested_capabilities:
        if capability not in capabilities:
            capabilities.append(capability)

    if _require(spec.extraction_spec).fields:
        for capability in ("extract_structured", "schema_declaration"):
            if capability not in capabilities:
                capabilities.append(capability)

    order = [
        "requests_fetch",
        "proxy_fetch",
        "extract_structured",
        "schema_declaration",
        "collect_links",
        "emit_capture",
        "emit_discovered_url",
        "browser_navigate",
        "browser_click",
        "browser_type",
        "browser_wait",
        "browser_scroll",
        "browser_screenshot",
    ]
    return sorted(capabilities, key=lambda item: order.index(item) if item in order else len(order))


def _route_scripts_for_spec(spec: GeneratedSpecV1) -> list[dict[str, str]]:
    scripts: list[dict[str, str]] = []
    seen_paths: set[str] = set()
    for route in _require(spec.route_spec).routes:
        path = _route_script_path(route)
        if path in seen_paths:
            continue
        seen_paths.add(path)
        scripts.append({"route_name": route.name, "script_path": path})
    return scripts


def _route_script_path(route: RouteSpecRule) -> str:
    if route.extractor is not None:
        text = route.extractor.replace("\\", "/")
        if text.startswith("scripts/"):
            return text
        return f"scripts/{text}"
    slug = re.sub(r"[^A-Za-z0-9_]+", "_", route.name.strip().lower()).strip("_") or "default"
    if slug[0].isdigit():
        slug = f"route_{slug}"
    return f"scripts/{slug}.py"
