from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


PackageStatus = Literal["draft", "staging", "candidate", "approved", "finalized", "frozen", "autonomous", "refused"]
Decision = Literal["generate", "rewrite", "refuse", "refuse_generation", "migrate", "hold_for_human"]

# Package statuses whose script serves live production traffic (vs trial/staging).
PRODUCTION_PACKAGE_STATUSES = ("approved", "autonomous", "finalized")


class StoragePolicy(BaseModel):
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
    def _dedupe_strings(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)

    @model_validator(mode="after")
    def validate_custom_tables(self) -> "StoragePolicy":
        if self.use_custom_tables and not self.custom_tables:
            raise ValueError("custom_tables must be declared when use_custom_tables is true")
        return self


class AutonomyPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    daemon_entrypoint: str | None = None
    owns_queue: bool = False
    owns_scheduler: bool = False
    requires_review_before_start: bool = True
    db_schema: str | None = None
    db_role: str | None = None
    connection_limit: int = Field(default=1, ge=1)
    statement_timeout_ms: int = Field(default=5000, ge=100)
    max_schema_bytes: int = Field(default=1_073_741_824, ge=1)
    allowed_network_hosts: list[str] = Field(default_factory=list)

    @field_validator("allowed_network_hosts")
    @classmethod
    def _normalize_hosts(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)

    @model_validator(mode="after")
    def validate_daemon(self) -> "AutonomyPolicy":
        if self.enabled and not _non_empty(self.daemon_entrypoint):
            raise ValueError("daemon_entrypoint is required when autonomy is enabled")
        return self


class SiteAiPackageManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manifest_version: int = 1
    package_kind: Literal["site_ai_apex_package"] = "site_ai_apex_package"
    apex_hostname: str
    apex_domain_id: int | None = None
    script_id: int | None = None
    package_version: str = "draft"
    status: PackageStatus = "staging"
    entrypoints: dict[str, str] = Field(
        default_factory=lambda: {
            "router": "router.py",
        }
    )
    capabilities: list[str] = Field(
        default_factory=lambda: [
            "route_url",
            "capture_url",
            "get_record_by_url",
            "render_url",
            "record_view",
        ]
    )
    storage_policy: StoragePolicy = Field(default_factory=StoragePolicy)
    autonomy: AutonomyPolicy = Field(default_factory=AutonomyPolicy)
    trial_policy: dict[str, int] = Field(default_factory=lambda: {"required_consecutive_successes": 10, "max_rewrites": 5})
    review_policy: dict[str, object] = Field(
        default_factory=lambda: {
            "production_finalize_threshold": 10,
            "production_review_mode": "single_finalize_gate",
            "review_input": "compressed_summary_only",
            "raw_html_included": False,
        }
    )

    @field_validator("apex_hostname")
    @classmethod
    def _normalize_apex(cls, value: str) -> str:
        text = str(value or "").strip().lower().strip(".")
        if not text:
            raise ValueError("apex_hostname is required")
        if "/" in text or "\\" in text or ".." in text:
            raise ValueError("apex_hostname must be a hostname, not a path")
        return text

    @field_validator("capabilities")
    @classmethod
    def _normalize_capabilities(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)

    @model_validator(mode="after")
    def validate_entrypoints(self) -> "SiteAiPackageManifest":
        if not _non_empty(self.entrypoints.get("router")):
            raise ValueError("entrypoints.router is required")
        if self.manifest_version != 1:
            raise ValueError("manifest_version must be 1")
        return self


class RecordSchemaContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_type: str
    required_fields: list[str]
    optional_fields: list[str] = Field(default_factory=list)
    key_fields: list[str]

    @field_validator("record_type")
    @classmethod
    def _strip_record_type(cls, value: str) -> str:
        return _required_text(value)

    @field_validator("required_fields", "optional_fields", "key_fields")
    @classmethod
    def _normalize_fields(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)

    @model_validator(mode="after")
    def validate_fields(self) -> "RecordSchemaContract":
        if not self.required_fields:
            raise ValueError("record_schema.required_fields must not be empty")
        if not self.key_fields:
            raise ValueError("record_schema.key_fields must not be empty")
        known_fields = {*self.required_fields, *self.optional_fields}
        missing = [field for field in self.key_fields if field not in known_fields]
        if missing:
            raise ValueError(f"record_schema.key_fields reference unknown fields: {', '.join(missing)}")
        return self


class RecordIdentityContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_url_field: str = "source_url"
    render_key: str = "source_url"
    url_to_record_cardinality: Literal["one", "many", "none"] = "one"
    upsert_policy: Literal["replace_latest", "keep_versions", "merge_fields", "llm_decides"] = "llm_decides"

    @field_validator("source_url_field", "render_key")
    @classmethod
    def _strip_identity_field(cls, value: str) -> str:
        return _required_text(value)


class SemanticPolicyContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    useful_data: list[str]
    noise_even_if_variable: list[str] = Field(default_factory=list)
    llm_decides_borderline_cases: bool = True

    @field_validator("useful_data", "noise_even_if_variable")
    @classmethod
    def _normalize_policy_items(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)

    @model_validator(mode="after")
    def validate_useful_data(self) -> "SemanticPolicyContract":
        if not self.useful_data:
            raise ValueError("semantic_policy.useful_data must not be empty")
        return self


class FieldSourceAssert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    required: bool = True
    allowed_tags: list[str] = Field(default_factory=list)
    allowed_ancestors: list[str] = Field(default_factory=list)
    forbidden_ancestors: list[str] = Field(default_factory=list)
    min_text_length: int | None = Field(default=None, ge=0)
    max_link_density: float | None = Field(default=None, ge=0.0, le=1.0)
    required_nearby_context: list[str] = Field(default_factory=list)

    @field_validator("allowed_tags", "allowed_ancestors", "forbidden_ancestors", "required_nearby_context")
    @classmethod
    def _normalize_items(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)


class HtmlStructureAsserts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_required_selectors: list[str] = Field(default_factory=list)
    field_asserts: dict[str, FieldSourceAssert] = Field(default_factory=dict)

    @field_validator("page_required_selectors")
    @classmethod
    def _normalize_selectors(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)


class RecordAsserts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body_not_empty: bool = True
    body_min_chars: int = Field(default=0, ge=0)
    title_min_chars: int = Field(default=0, ge=0)
    artifact_refs_must_exist: bool = True
    render_must_include: list[str] = Field(default_factory=list)

    @field_validator("render_must_include")
    @classmethod
    def _normalize_render_fields(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)


class FailurePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on_unknown_route: Literal["freeze_apex_and_request_llm_rewrite", "hold_for_human"] = "freeze_apex_and_request_llm_rewrite"
    on_structure_assert_fail: Literal["freeze_apex_and_request_llm_rewrite", "hold_for_human"] = "freeze_apex_and_request_llm_rewrite"
    on_record_assert_fail: Literal["freeze_apex_and_request_llm_rewrite", "hold_for_human"] = "freeze_apex_and_request_llm_rewrite"
    on_render_assert_fail: Literal["freeze_apex_and_request_llm_rewrite", "hold_for_human"] = "freeze_apex_and_request_llm_rewrite"


class TemplateContractMeta(BaseModel):
    """The dissolved extraction contract carried inside a Template's ``meta`` block."""

    model_config = ConfigDict(extra="forbid")

    contract_version: Literal["site-ai-template-v1"] = "site-ai-template-v1"
    apex_hostname: str | None = None
    page_required_selectors: list[str] = Field(default_factory=list)
    record_schema: RecordSchemaContract
    record_identity: RecordIdentityContract = Field(default_factory=RecordIdentityContract)
    semantic_policy: SemanticPolicyContract
    record_asserts: RecordAsserts = Field(default_factory=RecordAsserts)
    failure_policy: FailurePolicy = Field(default_factory=FailurePolicy)
    # D1: which engine builds the record. "codec" → the template_tree codec engine
    # (assert_extract over the package codec) is the extractor + structural asserter;
    # "imperative" → legacy readability + CSS selectors.
    extraction_engine: Literal["imperative", "codec"] = "imperative"

    @field_validator("page_required_selectors")
    @classmethod
    def _normalize_selectors(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)


class TemplateContract:
    """Runtime read-view bridging a Template's ``meta`` + per-hole asserts to the assert interface.

    Routes are NOT part of the contract anymore — ``router.py`` owns routing. Page-shape and
    field asserts live in the template (meta + per-hole ``field_assert``), so this is the single
    source the runtime asserts read.
    """

    def __init__(self, *, meta: TemplateContractMeta, field_asserts: dict[str, dict] | None = None) -> None:
        self.meta = meta
        self._field_asserts = field_asserts or {}

    @classmethod
    def from_template(cls, template) -> "TemplateContract":
        return cls(meta=TemplateContractMeta.model_validate(template.meta), field_asserts=template.field_asserts)

    @property
    def apex_hostname(self) -> str | None:
        return self.meta.apex_hostname

    @property
    def record_schema(self) -> RecordSchemaContract:
        return self.meta.record_schema

    @property
    def record_identity(self) -> RecordIdentityContract:
        return self.meta.record_identity

    @property
    def semantic_policy(self) -> SemanticPolicyContract:
        return self.meta.semantic_policy

    @property
    def record_asserts(self) -> RecordAsserts:
        return self.meta.record_asserts

    @property
    def failure_policy(self) -> FailurePolicy:
        return self.meta.failure_policy

    @property
    def html_structure_asserts(self) -> HtmlStructureAsserts:
        return HtmlStructureAsserts(
            page_required_selectors=self.meta.page_required_selectors,
            field_asserts={field: FieldSourceAssert.model_validate(spec) for field, spec in self._field_asserts.items()},
        )


class MigrationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    production_data_action: Literal["none", "copy", "overwrite", "migrate", "llm_review_needed"] = "none"
    recrawl_needed: bool = False


class AssertPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_asserts: list[str] = Field(default_factory=list)
    failure_freeze_scope: Literal["apex", "route", "none"] = "apex"

    @field_validator("new_asserts")
    @classmethod
    def _normalize_asserts(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)


class ChangePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Decision
    reason: str
    change_type: str
    data_policy: StoragePolicy = Field(default_factory=StoragePolicy)
    migration_policy: MigrationPolicy = Field(default_factory=MigrationPolicy)
    assert_policy: AssertPolicy = Field(default_factory=AssertPolicy)
    render_impact: str = ""
    rollback_plan: str = ""

    @field_validator("reason", "change_type")
    @classmethod
    def _strip_required_text(cls, value: str) -> str:
        return _required_text(value)


class RecordSummary(BaseModel):
    model_config = ConfigDict(extra="allow")

    record_key: str
    record_type: str
    source_url: str | None = None
    title: str | None = None
    fields: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)

    @field_validator("record_key", "record_type")
    @classmethod
    def _strip_record_text(cls, value: str) -> str:
        return _required_text(value)


class RenderResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    html: str
    record_keys: list[str] = Field(default_factory=list)
    record_type: str | None = None
    script_version: str | None = None
    template_version: str | None = None
    warnings: list[str] = Field(default_factory=list)

    @field_validator("html")
    @classmethod
    def _html_must_not_be_empty(cls, value: str) -> str:
        text = str(value or "")
        if not text.strip():
            raise ValueError("html must not be empty")
        return text

    @field_validator("record_keys", "warnings")
    @classmethod
    def _normalize_strings(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)


def _required_text(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("value must be non-empty")
    return text


def _non_empty(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _dedupe_non_empty(values: list[str]) -> list[str]:
    normalized: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in normalized:
            normalized.append(text)
    return normalized
