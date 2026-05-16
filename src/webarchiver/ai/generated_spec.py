from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from webarchiver.extract.schemas import ExtractionSchema
from webarchiver.generated_policy import validate_generated_script_name

_DEFAULT_REQUESTS_TRANSPORT = "webarchiver.capture.requests_capture.fetch_url"
_RUNTIME_TO_LEGACY_CAPABILITY = {
    "requests_fetch": "http_get",
    "browser_navigate": "render_view",
    "extract_structured": "structured_extraction",
    "collect_links": "link_discovery",
    "emit_discovered_url": "link_discovery",
}


GeneratedSpecCapability = Literal[
    "requests_fetch",
    "browser_navigate",
    "browser_click",
    "browser_wait",
    "browser_scroll",
    "extract_structured",
    "collect_links",
    "emit_capture",
    "emit_discovered_url",
]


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


class ExtractionSpec(ExtractionSchema):
    quality_expectations: list[str] = Field(default_factory=list)

    @field_validator("quality_expectations")
    @classmethod
    def _normalize_quality_expectations(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)


class ActionPlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    capability: GeneratedSpecCapability
    description: str

    @field_validator("name", "description")
    @classmethod
    def _strip_required_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("value must be non-empty")
        return text


class ActionPlanSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[ActionPlanStep]
    fallback_strategy: Literal["none", "python_fallback", "manual_review"] = "none"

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


class PythonFallbackScriptSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script_name: str
    reason: str = Field(default="", validate_default=True)

    @field_validator("script_name")
    @classmethod
    def _validate_script_name(cls, value: str) -> str:
        return validate_generated_script_name(value)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("fallback reason must be non-empty")
        return text


class GeneratedSpecV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec_version: Literal["generated-spec-v1"] = "generated-spec-v1"
    site_profile: SiteProfileSpec
    route_spec: RouteSpec
    extraction_spec: ExtractionSpec
    action_plan: ActionPlanSpec
    capability_policy: CapabilityPolicySpec
    python_fallback_script: PythonFallbackScriptSpec | None = None

    @model_validator(mode="after")
    def validate_cross_references(self) -> "GeneratedSpecV1":
        route_targets = {route.extraction_target for route in self.route_spec.routes}
        if self.extraction_spec.record_type not in route_targets:
            raise ValueError(f"extraction record_type is not targeted by any route: {self.extraction_spec.record_type}")
        for step in self.action_plan.steps:
            if step.capability not in self.capability_policy.requested_capabilities:
                raise ValueError(f"action capability not requested: {step.capability}")
        if self.action_plan.fallback_strategy == "python_fallback" and self.python_fallback_script is None:
            raise ValueError("python_fallback strategy requires python_fallback_script")
        return self

    def review_summary(self) -> dict[str, object]:
        required_fields = [field.name for field in self.extraction_spec.fields if field.required]
        return {
            "spec_version": self.spec_version,
            "site": self.site_profile.site_name,
            "domains": self.site_profile.domains,
            "route_count": len(self.route_spec.routes),
            "route_matcher_styles": _dedupe_non_empty([route.matcher_style for route in self.route_spec.routes]),
            "record_type": self.extraction_spec.record_type,
            "required_fields": required_fields,
            "requested_capabilities": self.capability_policy.requested_capabilities,
            "capability_status": self.capability_policy.status,
            "fallback_script": self.python_fallback_script.script_name if self.python_fallback_script else None,
        }

    def comparable_dict(self) -> dict[str, object]:
        payload = self.model_dump(mode="json", exclude_none=True)
        fallback = payload.get("python_fallback_script")
        if isinstance(fallback, dict):
            payload["python_fallback_script"] = {"script_name": fallback["script_name"]}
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
    script_name = (
        spec.python_fallback_script.script_name
        if spec.python_fallback_script is not None
        else f"generated_{spec.extraction_spec.record_type}"
    )
    requested_capabilities = _legacy_capabilities_for_spec(spec)
    extraction_schema = spec.extraction_spec.model_dump(mode="json", exclude_none=False)
    return {
        "script_name": script_name,
        "transport": _DEFAULT_REQUESTS_TRANSPORT,
        "script_tables": [f"{script_name}_{spec.extraction_spec.record_type}_records"],
        "render_label": f"generated:{script_name}",
        "template_hints": {
            "generated_spec_version": spec.spec_version,
            "generated_spec_review_summary": spec.review_summary(),
            "generated_spec_route_matcher_styles": spec.review_summary()["route_matcher_styles"],
        },
        "validation_notes": ["compiled from GeneratedSpecV1 for trial fallback path"],
        "requested_capabilities": requested_capabilities,
        "extraction_schema": extraction_schema,
    }


def _legacy_capabilities_for_spec(spec: GeneratedSpecV1) -> list[str]:
    legacy: list[str] = []
    for capability in spec.capability_policy.requested_capabilities:
        mapped = _RUNTIME_TO_LEGACY_CAPABILITY.get(capability)
        if mapped and mapped not in legacy:
            legacy.append(mapped)
    if spec.extraction_spec.fields:
        for capability in ("structured_extraction", "schema_declaration"):
            if capability not in legacy:
                legacy.append(capability)
    order = ["http_get", "structured_extraction", "schema_declaration", "link_discovery", "render_view"]
    return sorted(legacy, key=lambda item: order.index(item) if item in order else len(order))
