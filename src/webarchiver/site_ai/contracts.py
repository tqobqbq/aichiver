from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)


PackageStatus = Literal["draft", "staging", "candidate", "approved", "finalized", "frozen", "refused"]
Decision = Literal["generate", "rewrite", "refuse", "refuse_generation", "migrate", "hold_for_human"]
_MATCH_MODES = {"exact", "normalized", "numeric", "regex"}
_LIVE_CHECK_PROVENANCE_FIELDS = frozenset(
    {
        "source_url",
        "source_capture_id",
        "url",
        "record_key",
        "crawl_time",
        "crawl_timestamp",
        "captured_at",
        "fetched_at",
        "created_at",
        "updated_at",
    }
)
_MEDIA_FIELD_HINTS = frozenset(
    {"asset", "audio", "cover", "download", "file", "image", "illustration", "media", "manga", "thumbnail", "video"}
)

# Package statuses whose script serves live production traffic (vs trial/staging).
PRODUCTION_PACKAGE_STATUSES = ("approved", "finalized")
ACTIVE_CRAWL_TEXT_MAX_CHARS = 500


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


class ActiveCrawlAssessment(BaseModel):
    """Explicit evidence-based decision about periodic active crawling."""

    model_config = ConfigDict(extra="forbid")

    worthwhile: StrictBool
    evidence: str | None = Field(
        default=None,
        min_length=1,
        max_length=ACTIVE_CRAWL_TEXT_MAX_CHARS,
    )
    reason: str | None = Field(
        default=None,
        min_length=1,
        max_length=ACTIVE_CRAWL_TEXT_MAX_CHARS,
    )

    @field_validator("evidence", "reason", mode="before")
    @classmethod
    def _normalize_explanation(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _validate_branch(self) -> "ActiveCrawlAssessment":
        if self.worthwhile:
            if self.evidence is None:
                raise ValueError(
                    "active_crawl worthwhile=true requires non-empty evidence"
                )
            if self.reason is not None:
                raise ValueError(
                    "active_crawl worthwhile=true must not declare reason"
                )
            return self
        if self.reason is None:
            raise ValueError(
                "active_crawl worthwhile=false requires a non-empty reason"
            )
        if self.evidence is not None:
            raise ValueError(
                "active_crawl worthwhile=false must not declare evidence"
            )
        return self


class PlanRegistration(BaseModel):
    """One active-crawl entrypoint this package registers with the scheduler.

    ``entry`` names a package-local module function ("plans.py:incremental");
    ``interval_seconds`` is the period, None for a one-shot (full crawl).
    Promotion upserts these into the crawl_plans table; freeze/rewrite pauses
    them. The plan's own cursor lives in the package's custom tables.
    """

    model_config = ConfigDict(extra="forbid")

    entry: str
    interval_seconds: int | None = Field(default=None, ge=1)
    # Optional watchdog overrides authored by the plan generator.  The
    # platform supervisor validates them against its configured min/max before
    # starting a child process; omitted values use platform defaults.
    max_run_seconds: float | None = Field(default=None, gt=0)
    no_progress_seconds: float | None = Field(default=None, gt=0)

    @field_validator("entry")
    @classmethod
    def _validate_entry(cls, value: str) -> str:
        from webarchiver.application.crawl_plans import PlanEntrypointError, parse_entrypoint

        try:
            module_file, _function = parse_entrypoint(value)
        except PlanEntrypointError as exc:
            raise ValueError(str(exc)) from exc
        if module_file != "plans.py":
            raise ValueError("plan entrypoints must target package-local plans.py")
        return str(value).strip()


class DiscoveryLink(BaseModel):
    """One listing field that yields URLs for a declared detail flow."""

    model_config = ConfigDict(extra="forbid")

    field: str
    target_crawler: str
    target_page_type: str
    min_urls: int = Field(default=1, ge=1)

    @field_validator("field", "target_crawler", "target_page_type")
    @classmethod
    def _normalize_text(cls, value: str) -> str:
        return _required_text(value)

    @field_validator("min_urls", mode="before")
    @classmethod
    def _validate_min_urls(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("min_urls must be an integer greater than zero")
        return value


class NextUrlPagination(BaseModel):
    """Pagination proven by a next URL emitted by the listing record."""

    model_config = ConfigDict(extra="forbid")

    next_url_field: str
    target_crawler: str

    @field_validator("next_url_field", "target_crawler")
    @classmethod
    def _normalize_text(cls, value: str) -> str:
        return _required_text(value)


class CompleteCountPagination(BaseModel):
    """Pagination proven complete by collected and advertised total counts."""

    model_config = ConfigDict(extra="forbid")

    collected_count_field: str
    total_count_field: str

    @field_validator("collected_count_field", "total_count_field")
    @classmethod
    def _normalize_text(cls, value: str) -> str:
        return _required_text(value)


class TerminalPagination(BaseModel):
    """Pagination proven by an explicit terminal-state field."""

    model_config = ConfigDict(extra="forbid")

    terminal_field: str

    @field_validator("terminal_field")
    @classmethod
    def _normalize_text(cls, value: str) -> str:
        return _required_text(value)


PaginationContract = NextUrlPagination | CompleteCountPagination | TerminalPagination


class LiveCheck(BaseModel):
    """One evidence-backed URL the staged package must execute successfully.

    The author declares representative checks instead of leaving the harness to
    guess from capture order. Expectations stay compact and site-neutral so the
    same contract works for HTML pages, JSON-backed pages, and media-bearing
    records without encoding one site's schema in the platform.
    """

    model_config = ConfigDict(extra="forbid")

    url: str
    page_type: str
    page_role: Literal["listing", "detail", "other"] = "other"
    crawler: str
    source_capture_ids: list[int] = Field(min_length=1)
    record_types: list[str] = Field(min_length=1)
    required_fields: list[str] = Field(min_length=1)
    primary_content_fields: list[str] = Field(default_factory=list)
    min_records: int = Field(default=1, ge=1)
    expect_media: bool = False
    media_fields: list[str] = Field(default_factory=list)
    expected_media_count_field: str | None = None
    discovery_links: list[DiscoveryLink] | None = Field(default=None, min_length=1)
    inline_entity_fields: list[str] | None = Field(default=None, min_length=1)
    pagination: PaginationContract | None = None
    reason: str = ""

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        text = str(value or "").strip()
        parsed = urlsplit(text)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("live check url must be an absolute HTTP(S) URL")
        return text

    @field_validator("page_type")
    @classmethod
    def _validate_page_type(cls, value: str) -> str:
        return _required_text(value)

    @field_validator("record_types", "required_fields")
    @classmethod
    def _normalize_required_expectations(cls, value: list[str]) -> list[str]:
        normalized = _dedupe_non_empty(value)
        if not normalized:
            raise ValueError("live check expectations must contain a non-empty value")
        return normalized

    @field_validator("media_fields", "primary_content_fields")
    @classmethod
    def _normalize_optional_fields(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)

    @field_validator("expected_media_count_field")
    @classmethod
    def _normalize_expected_media_count_field(
        cls,
        value: str | None,
    ) -> str | None:
        if value is None:
            return None
        return _required_text(value)

    @field_validator("inline_entity_fields")
    @classmethod
    def _normalize_inline_entity_fields(
        cls,
        value: list[str] | None,
    ) -> list[str] | None:
        if value is None:
            return None
        normalized = _dedupe_non_empty(value)
        if not normalized:
            raise ValueError("inline_entity_fields must contain a non-empty value")
        return normalized

    @field_validator("source_capture_ids")
    @classmethod
    def _normalize_capture_ids(cls, value: list[int]) -> list[int]:
        out: list[int] = []
        for item in value:
            if isinstance(item, bool) or int(item) <= 0:
                raise ValueError("source_capture_ids must contain positive integers")
            if int(item) not in out:
                out.append(int(item))
        return out

    @model_validator(mode="after")
    def _require_listing_flow_contract(self) -> "LiveCheck":
        listing_fields_present = any(
            value is not None
            for value in (
                self.discovery_links,
                self.inline_entity_fields,
                self.pagination,
            )
        )
        if self.page_role != "listing":
            if listing_fields_present:
                raise ValueError(
                    "discovery_links, inline_entity_fields, and pagination are "
                    "allowed only for listing live checks"
                )
            return self

        if self.pagination is None:
            raise ValueError("listing live checks must declare pagination")
        if not self.discovery_links and not self.inline_entity_fields:
            raise ValueError(
                "listing live checks must declare discovery_links or "
                "inline_entity_fields"
            )

        evidence_fields = set(self.inline_entity_fields or ())
        evidence_fields.update(
            link.field for link in (self.discovery_links or ())
        )
        if isinstance(self.pagination, NextUrlPagination):
            evidence_fields.add(self.pagination.next_url_field)
        elif isinstance(self.pagination, CompleteCountPagination):
            evidence_fields.update(
                {
                    self.pagination.collected_count_field,
                    self.pagination.total_count_field,
                }
            )
        else:
            evidence_fields.add(self.pagination.terminal_field)
        missing = sorted(evidence_fields - set(self.required_fields))
        if missing:
            raise ValueError(
                "listing flow evidence fields must also be declared in "
                f"required_fields: {missing}"
            )
        return self

    @model_validator(mode="after")
    def _require_meaningful_output(self) -> "LiveCheck":
        meaningful = [
            field
            for field in self.required_fields
            if field.rsplit(".", 1)[-1].strip().casefold()
            not in _LIVE_CHECK_PROVENANCE_FIELDS
        ]
        if self.expect_media and not self.media_fields:
            raise ValueError("live checks with expect_media must declare media_fields")
        if self.expected_media_count_field is not None:
            if not self.expect_media:
                raise ValueError(
                    "expected_media_count_field requires expect_media=true"
                )
            if self.expected_media_count_field not in self.required_fields:
                raise ValueError(
                    "expected_media_count_field must also be declared in "
                    "required_fields"
                )
        declared_output_fields = {*self.required_fields, *self.media_fields}
        unknown_primary = sorted(
            set(self.primary_content_fields) - declared_output_fields
        )
        if unknown_primary:
            raise ValueError(
                "primary_content_fields must also be declared in required_fields "
                f"or media_fields: {unknown_primary}"
            )
        url_primary = [
            field
            for field in self.primary_content_fields
            if _looks_like_media_url_field(field)
        ]
        if url_primary and (
            not self.expect_media
            or any(field not in self.media_fields for field in url_primary)
        ):
            raise ValueError(
                "media URL fields cannot prove detail primary content without "
                "expect_media=true and matching media_fields: "
                f"{url_primary}"
            )
        if self.page_role == "detail" and not self.primary_content_fields:
            raise ValueError(
                "detail live checks must declare primary_content_fields; title, "
                "summary, and document metadata alone do not prove detail completeness"
            )
        if not meaningful and not self.media_fields:
            raise ValueError(
                "live check must require at least one content/metadata field "
                "beyond provenance fields, or declare media_fields"
            )
        return self

    @field_validator("crawler")
    @classmethod
    def _normalize_crawler(cls, value: str) -> str:
        return _required_text(value)

    @field_validator("min_records", mode="before")
    @classmethod
    def _validate_min_records(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("min_records must be an integer greater than zero")
        return value

    @field_validator("reason")
    @classmethod
    def _normalize_reason(cls, value: str) -> str:
        return str(value or "").strip()


class CrawlerArtifactManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script_id: int
    script: str
    codec: str
    supersedes: int | None = None
    active: bool = True


class SiteAiPackageManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manifest_version: int = 1
    package_kind: Literal["site_ai_apex_package"] = "site_ai_apex_package"
    apex_hostname: str
    apex_domain_id: int | None = None
    script_id: int | None = None
    crawlers: list[CrawlerArtifactManifest] = Field(default_factory=list)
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
    # Historical manifests predate the explicit decision. New materialization
    # paths require and persist it; keeping this optional is read compatibility
    # only, not permission to omit it while authoring a new package.
    active_crawl: ActiveCrawlAssessment | None = None
    plans: list[PlanRegistration] = Field(default_factory=list)
    live_checks: list[LiveCheck] = Field(default_factory=list)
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
        entries = [plan.entry for plan in self.plans]
        if len(entries) != len(set(entries)):
            raise ValueError("plans entries must be unique per package")
        if self.active_crawl is not None:
            periodic_entries = [
                plan.entry
                for plan in self.plans
                if plan.interval_seconds is not None
            ]
            if self.active_crawl.worthwhile and not periodic_entries:
                raise ValueError(
                    "active_crawl worthwhile=true requires at least one plan "
                    "with positive interval_seconds"
                )
            if not self.active_crawl.worthwhile and self.plans:
                raise ValueError(
                    "active_crawl worthwhile=false requires plans to be empty"
                )
        urls = [check.url for check in self.live_checks]
        if len(urls) != len(set(urls)):
            raise ValueError("live check urls must be unique per package")
        script_names = {crawler.script for crawler in self.crawlers}
        checked_crawlers = {check.crawler for check in self.live_checks}
        unknown = sorted(
            check.crawler
            for check in self.live_checks
            if check.crawler not in script_names
        )
        if unknown:
            raise ValueError(f"live checks reference unknown crawler(s): {unknown}")
        if self.live_checks:
            uncovered = sorted(script_names - checked_crawlers)
            if uncovered:
                raise ValueError(
                    f"live checks do not cover package crawler(s): {uncovered}"
                )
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


class OneOfRecordSchemaContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    oneof_forms: dict[str, RecordSchemaContract]

    @field_validator("oneof_forms")
    @classmethod
    def _validate_forms(cls, value: dict[str, RecordSchemaContract]) -> dict[str, RecordSchemaContract]:
        if len(value) < 2:
            raise ValueError("record_schema.oneof_forms must declare at least two forms")
        invalid = [name for name in value if not str(name).strip() or name != str(name).strip()]
        if invalid:
            raise ValueError("record_schema.oneof_forms names must be non-empty")
        return value

    def schema_for(self, form: str) -> RecordSchemaContract:
        schema = self.oneof_forms.get(form)
        if schema is None:
            raise ValueError(f"record form {form!r} is not declared in record_schema.oneof_forms")
        return schema

    @model_validator(mode="after")
    def validate_reserved_fields(self) -> "OneOfRecordSchemaContract":
        conflicts = [
            name
            for name, schema in self.oneof_forms.items()
            if "form" in {*schema.required_fields, *schema.optional_fields}
        ]
        if conflicts:
            raise ValueError(f"record_schema.oneof_forms reserve the discriminator field 'form': {conflicts}")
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


class RuntimeRecordAsserts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body_not_empty: bool = True
    body_min_chars: int = Field(default=0, ge=0)
    title_min_chars: int = Field(default=0, ge=0)
    artifact_refs_must_exist: Literal[True] = True
    render_must_include: list[str] = Field(default_factory=list)

    @field_validator("render_must_include")
    @classmethod
    def _normalize_render_fields(cls, value: list[str]) -> list[str]:
        return _dedupe_non_empty(value)


class RuntimeEnrichmentContract(BaseModel):
    """Fields supplied by deterministic crawler/API work instead of the HTML codec.

    Codec fields remain authoritative. Declaring a field here only permits the
    record schema to require it from the runtime record; it never lets runtime
    code replace a same-named codec extraction.
    """

    model_config = ConfigDict(extra="forbid")

    fields: list[str] = Field(default_factory=list)

    @field_validator("fields")
    @classmethod
    def _normalize_fields(cls, value: list[str]) -> list[str]:
        fields = _dedupe_non_empty(value)
        reserved = sorted(
            field
            for field in fields
            if field in {"source_url", "form"} or field.startswith("_")
        )
        if reserved:
            raise ValueError(
                "runtime_enrichment.fields contains reserved fields: "
                + ", ".join(reserved)
            )
        return fields


class RecordRelationAssert(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    assertion: Literal["equal"] = Field(default="equal", alias="assert")
    fields: list[str]
    tol: str = "exact"

    @field_validator("fields")
    @classmethod
    def _normalize_relation_fields(cls, value: list[str]) -> list[str]:
        fields = _dedupe_non_empty(value)
        if len(fields) < 2:
            raise ValueError("record_asserts.equal requires at least two fields")
        return fields

    @field_validator("tol")
    @classmethod
    def _validate_tol(cls, value: str) -> str:
        return _match_mode(value, field="record_asserts.tol")


class DeriveRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fn: list[Any]
    match: str = "exact"
    on_fail: Literal["hard_fail", "fallback_store", "warn", "re_derive"] = "hard_fail"

    @field_validator("fn")
    @classmethod
    def _validate_fn(cls, value: list[Any]) -> list[Any]:
        from webarchiver.site_ai.template_tree.derive import validate_spec

        try:
            validate_spec(value)
        except ValueError as exc:
            raise ValueError(f"invalid derive fn: {exc}") from exc
        return value

    @field_validator("match")
    @classmethod
    def _validate_match(cls, value: str) -> str:
        return _match_mode(value, field="derives.match")


class VolatileSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    type: Literal["string", "number"] = "string"
    charset: str | None = None
    min_len: int | None = Field(default=None, ge=0)
    max_len: int | None = Field(default=None, ge=0)
    digits: int | None = Field(default=None, ge=0)
    value_range: list[float] | None = Field(default=None, alias="range")

    @model_validator(mode="after")
    def validate_lengths(self) -> "VolatileSpec":
        if self.min_len is not None and self.max_len is not None and self.min_len > self.max_len:
            raise ValueError("volatile min_len must be <= max_len")
        if self.value_range is not None and len(self.value_range) != 2:
            raise ValueError("volatile range must contain [min, max]")
        return self


class SchemaMigration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    renamed: dict[str, str] = Field(default_factory=dict)
    removed: list[str] = Field(default_factory=list)
    added: list[str] = Field(default_factory=list)
    key_migration: dict[str, Any] = Field(default_factory=dict)

    @field_validator("removed", "added")
    @classmethod
    def _normalize_schema_fields(cls, value: list[str]) -> list[str]:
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
    record_schema: RecordSchemaContract | OneOfRecordSchemaContract
    record_identity: RecordIdentityContract = Field(default_factory=RecordIdentityContract)
    semantic_policy: SemanticPolicyContract
    record_asserts: list[RecordRelationAssert] = Field(default_factory=list)
    runtime_enrichment: RuntimeEnrichmentContract = Field(
        default_factory=RuntimeEnrichmentContract
    )
    runtime_asserts: RuntimeRecordAsserts = Field(default_factory=RuntimeRecordAsserts)
    failure_policy: FailurePolicy = Field(default_factory=FailurePolicy)
    derives: dict[str, DeriveRule] = Field(default_factory=dict)
    volatiles: dict[str, VolatileSpec] = Field(default_factory=dict)
    defaults: dict[str, Any] = Field(default_factory=dict)
    schema_migration: SchemaMigration | None = None
    # D1: the template_tree codec engine (assert_extract over the routed package
    # codec) is the extractor + structural asserter.
    extraction_engine: Literal["codec"] = "codec"


class TemplateContract:
    """Runtime read-view bridging a Template's ``meta`` + per-hole asserts to the assert interface.

    Routes are NOT part of the contract anymore — ``router.py`` owns routing. Page-shape
    assertions are the codec's literal anchors and are executed by ``assert_extract``.
    """

    def __init__(
        self,
        *,
        meta: TemplateContractMeta,
        oneof_field: str | None = None,
        oneof_forms: tuple[str, ...] = (),
    ) -> None:
        self.meta = meta
        self._oneof_field = oneof_field
        self._oneof_forms = oneof_forms

    @classmethod
    def from_template(cls, template) -> "TemplateContract":
        root = getattr(template, "template", template)
        meta = TemplateContractMeta.model_validate(contract_meta_payload(template.meta))
        oneof = _record_root_oneof(root)
        arm_names = tuple(
            str(name) for name, _arm in getattr(oneof, "arms", ()) or ()
        )
        if isinstance(meta.record_schema, OneOfRecordSchemaContract):
            if oneof is None:
                raise ValueError("record_schema.oneof_forms requires exactly one top-level record oneof")
            arm_name_set = set(arm_names)
            schema_names = set(meta.record_schema.oneof_forms)
            if arm_name_set != schema_names:
                raise ValueError(
                    "record_schema.oneof_forms must match top-level record oneof forms: "
                    f"missing={sorted(arm_name_set - schema_names)}, extra={sorted(schema_names - arm_name_set)}"
                )
        return cls(
            meta=meta,
            oneof_field=str(oneof.field) if oneof is not None else None,
            oneof_forms=arm_names,
        )

    @property
    def apex_hostname(self) -> str | None:
        return self.meta.apex_hostname

    @property
    def record_schema(self) -> RecordSchemaContract | OneOfRecordSchemaContract:
        return self.meta.record_schema

    def resolve_record(self, record: dict[str, Any]) -> tuple[RecordSchemaContract, dict[str, Any]]:
        schema = self.record_schema
        if self._oneof_field is None:
            if isinstance(schema, OneOfRecordSchemaContract):
                raise ValueError(
                    "record_schema.oneof_forms requires exactly one top-level record oneof"
                )
            return schema, record

        candidates: list[tuple[str, dict[str, Any]]] = []
        direct_form = record.get("form")
        if isinstance(direct_form, str) and direct_form.strip():
            candidates.append((direct_form.strip(), record))
        nested = record.get(self._oneof_field) if self._oneof_field else None
        if isinstance(nested, dict):
            nested_form = nested.get("form")
            if isinstance(nested_form, str) and nested_form.strip():
                if self._oneof_field in nested:
                    raise ValueError(
                        f"root-oneof payload contains reserved container field {self._oneof_field!r}"
                    )
                payload = {**record, **nested}
                payload.pop(self._oneof_field, None)
                candidates.append((nested_form.strip(), payload))
        if not candidates:
            raise ValueError("root-oneof record requires an explicit record form")
        if len(candidates) != 1:
            raise ValueError("record form is ambiguous between top-level and root-oneof payloads")
        form, payload = candidates[0]
        if form not in self._oneof_forms:
            raise ValueError(f"record form {form!r} is not declared by the root oneof")
        selected = schema.schema_for(form) if isinstance(schema, OneOfRecordSchemaContract) else schema
        if self._oneof_field and self._oneof_field in {*selected.required_fields, *selected.optional_fields}:
            raise ValueError(f"record form {form!r} reserves root-oneof container field {self._oneof_field!r}")
        return selected, payload

    def codec_render_record(self, record: dict[str, Any]) -> dict[str, Any]:
        """Adapt a public record to the codec's root-oneof render shape.

        Public record views flatten a root oneof so persistence and runtime
        assertions have one stable shape.  The codec renderer still selects an
        arm from the original nested container.  Rebuild only that direct root
        boundary; nested region oneofs keep their normal representation.
        """

        _schema, payload = self.resolve_record(record)
        if self._oneof_field is None:
            return payload
        arm_payload = dict(payload)
        arm_payload.pop(self._oneof_field, None)
        return {**arm_payload, self._oneof_field: arm_payload}

    def record_schema_for(self, record: dict[str, Any]) -> RecordSchemaContract:
        schema, _payload = self.resolve_record(record)
        return schema

    @property
    def record_identity(self) -> RecordIdentityContract:
        return self.meta.record_identity

    @property
    def semantic_policy(self) -> SemanticPolicyContract:
        return self.meta.semantic_policy

    @property
    def record_asserts(self) -> list[RecordRelationAssert]:
        return self.meta.record_asserts

    @property
    def runtime_enrichment(self) -> RuntimeEnrichmentContract:
        return self.meta.runtime_enrichment

    @property
    def runtime_asserts(self) -> RuntimeRecordAsserts:
        return self.meta.runtime_asserts

    @property
    def failure_policy(self) -> FailurePolicy:
        return self.meta.failure_policy


def contract_meta_payload(meta: dict[str, Any]) -> dict[str, Any]:
    """Return only fields that belong to TemplateContractMeta.

    Codec files may also carry governance-only metadata such as ``change_plan``.
    The contract model stays strict; callers validate only the extraction contract
    slice and keep governance fields in their owning package layer.
    """
    if not isinstance(meta, dict):
        return {}
    return {key: meta[key] for key in TemplateContractMeta.model_fields if key in meta}


def _leading_oneof_field(template: object) -> str | None:
    oneof = _record_root_oneof(template)
    return str(oneof.field) if oneof is not None else None


def _record_root_oneof(template: object) -> object | None:
    oneofs = [
        part
        for part in getattr(template, "parts", ())
        if not isinstance(part, str) and getattr(part, "kind", None) == "oneof"
    ]
    return oneofs[0] if len(oneofs) == 1 else None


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


def _looks_like_media_url_field(value: object) -> bool:
    text = str(value or "").strip().casefold()
    if not text or text in _LIVE_CHECK_PROVENANCE_FIELDS:
        return False
    parts = [part for part in text.replace("-", "_").replace(".", "_").split("_") if part]
    if not parts or parts[-1] not in {"href", "src", "url", "urls"}:
        return False
    return bool(set(parts[:-1]) & _MEDIA_FIELD_HINTS)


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


def _match_mode(value: str, *, field: str) -> str:
    text = str(value or "").strip()
    if text in _MATCH_MODES:
        return text
    for prefix in ("numeric±", "numeric+/-", "numeric+-"):
        if text.startswith(prefix):
            raw_eps = text[len(prefix):].strip()
            try:
                eps = float(raw_eps)
            except ValueError as exc:
                raise ValueError(f"{field} numeric epsilon must be a number") from exc
            if eps < 0:
                raise ValueError(f"{field} numeric epsilon must be >= 0")
            return text
    raise ValueError(f"{field} must be exact, normalized, numeric, numeric±epsilon, or regex")
