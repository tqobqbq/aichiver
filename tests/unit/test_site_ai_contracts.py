import pytest
from pydantic import ValidationError

from webarchiver.site_ai.contracts import (
    ACTIVE_CRAWL_TEXT_MAX_CHARS,
    ActiveCrawlAssessment,
    ChangePlan,
    CrawlerArtifactManifest,
    LiveCheck,
    PlanRegistration,
    RecordSchemaContract,
    RuntimeRecordAsserts,
    RuntimeEnrichmentContract,
    SemanticPolicyContract,
    SiteAiPackageManifest,
    StoragePolicy,
    TemplateContract,
    TemplateContractMeta,
)
from webarchiver.site_ai.runtime_assertions import (
    SiteAiAssertionError,
    UnknownRoute,
    assert_record_view,
    assert_render_contains_record,
    assert_render_result,
    freeze_decision_for_failure,
    project_record_view,
)


def _contract() -> TemplateContract:
    meta = TemplateContractMeta(
        apex_hostname="example.com",
        record_schema=RecordSchemaContract(
            record_type="article",
            required_fields=["source_url", "title", "body"],
            optional_fields=["author"],
            key_fields=["source_url"],
        ),
        semantic_policy=SemanticPolicyContract(
            useful_data=["title", "body", "inline article images"],
            noise_even_if_variable=["ads", "previous/next links", "recommendations"],
        ),
    )
    return TemplateContract(meta=meta)


def test_active_crawl_assessment_has_two_strict_compact_forms() -> None:
    worthwhile = ActiveCrawlAssessment(
        worthwhile=True,
        evidence="  stable freshness ordering and identifiers were observed  ",
    )
    declined = ActiveCrawlAssessment(
        worthwhile=False,
        reason="  no repeatable source of new entities was observed  ",
    )

    assert worthwhile.model_dump(exclude_none=True) == {
        "worthwhile": True,
        "evidence": "stable freshness ordering and identifiers were observed",
    }
    assert declined.model_dump(exclude_none=True) == {
        "worthwhile": False,
        "reason": "no repeatable source of new entities was observed",
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"worthwhile": 1, "evidence": "observed"},
        {"worthwhile": True},
        {"worthwhile": True, "evidence": " ", "reason": "conflict"},
        {"worthwhile": True, "evidence": "observed", "reason": "conflict"},
        {"worthwhile": False},
        {"worthwhile": False, "reason": " ", "evidence": "conflict"},
        {"worthwhile": False, "reason": "not useful", "evidence": "conflict"},
        {"worthwhile": False, "reason": "not useful", "extra": True},
        {
            "worthwhile": True,
            "evidence": "x" * (ACTIVE_CRAWL_TEXT_MAX_CHARS + 1),
        },
    ],
)
def test_active_crawl_assessment_rejects_ambiguous_or_unbounded_forms(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        ActiveCrawlAssessment.model_validate(payload)


def test_artifact_reference_existence_cannot_be_disabled_by_contract() -> None:
    with pytest.raises(ValidationError, match="artifact_refs_must_exist"):
        RuntimeRecordAsserts(artifact_refs_must_exist=False)


def test_site_ai_manifest_declares_package_freedom() -> None:
    manifest = SiteAiPackageManifest(
        apex_hostname="Example.COM",
        script_id=9,
        storage_policy=StoragePolicy(
            use_global_url_table=False,
            use_global_capture_artifact_path=False,
            use_custom_tables=True,
            custom_tables=["example_queue", "example_records"],
            url_storage_strategy="custom_table",
        ),
    )

    assert manifest.apex_hostname == "example.com"
    assert manifest.package_kind == "site_ai_apex_package"
    assert manifest.entrypoints == {"router": "router.py"}
    assert manifest.storage_policy.use_custom_tables is True
    assert manifest.storage_policy.use_global_url_table is False


def test_live_check_requires_executable_evidence_and_record_expectations() -> None:
    check = LiveCheck(
        url="https://example.com/items/1",
        page_type="item",
        crawler="0.py",
        source_capture_ids=[7, 7],
        record_types=["item", "item"],
        required_fields=["source_url", "title"],
    )

    assert check.crawler == "0.py"
    assert check.source_capture_ids == [7]
    assert check.record_types == ["item"]
    assert check.min_records == 1
    assert check.page_role == "other"
    assert check.primary_content_fields == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("crawler", ""),
        ("source_capture_ids", []),
        ("record_types", []),
        ("record_types", [" "]),
        ("required_fields", []),
        ("required_fields", [" "]),
        ("min_records", 0),
        ("min_records", True),
    ],
)
def test_live_check_rejects_empty_author_contract_fields(field: str, value: object) -> None:
    payload = {
        "url": "https://example.com/items/1",
        "page_type": "item",
        "crawler": "0.py",
        "source_capture_ids": [7],
        "record_types": ["item"],
        "required_fields": ["source_url", "title"],
        field: value,
    }

    with pytest.raises(ValidationError):
        LiveCheck(**payload)


@pytest.mark.parametrize(
    "missing",
    ["crawler", "source_capture_ids", "record_types", "required_fields"],
)
def test_live_check_requires_author_contract_fields(missing: str) -> None:
    payload = {
        "url": "https://example.com/items/1",
        "page_type": "item",
        "crawler": "0.py",
        "source_capture_ids": [7],
        "record_types": ["item"],
        "required_fields": ["source_url", "title"],
    }
    payload.pop(missing)

    with pytest.raises(ValidationError):
        LiveCheck(**payload)


def test_live_check_requires_meaningful_data_or_declared_media_fields() -> None:
    base = {
        "url": "https://example.com/items/1",
        "page_type": "item",
        "crawler": "0.py",
        "source_capture_ids": [7],
        "record_types": ["item"],
        "required_fields": ["source_url"],
    }

    with pytest.raises(ValidationError, match="content/metadata field"):
        LiveCheck(**base)
    with pytest.raises(ValidationError, match="content/metadata field"):
        LiveCheck(**{**base, "required_fields": ["source_url", "source_capture_id"]})
    with pytest.raises(ValidationError, match="must declare media_fields"):
        LiveCheck(**base, expect_media=True)

    media = LiveCheck(
        **base,
        expect_media=True,
        media_fields=["media.original"],
    )
    assert media.media_fields == ["media.original"]


def test_live_check_media_count_requires_media_and_a_required_field() -> None:
    base = {
        "url": "https://example.com/items/1",
        "page_type": "item",
        "crawler": "0.py",
        "source_capture_ids": [7],
        "record_types": ["item"],
        "required_fields": ["source_url", "media_count"],
        "media_fields": ["media_items"],
    }

    with pytest.raises(ValidationError, match="requires expect_media=true"):
        LiveCheck(**base, expected_media_count_field="media_count")
    with pytest.raises(ValidationError, match="required_fields"):
        LiveCheck(
            **{**base, "required_fields": ["source_url", "title"]},
            expect_media=True,
            expected_media_count_field="media_count",
        )

    check = LiveCheck(
        **base,
        expect_media=True,
        expected_media_count_field=" media_count ",
    )
    assert check.expected_media_count_field == "media_count"


def test_detail_live_check_requires_declared_primary_content() -> None:
    base = {
        "url": "https://example.com/items/1",
        "page_type": "item-detail",
        "page_role": "detail",
        "crawler": "0.py",
        "source_capture_ids": [7],
        "record_types": ["item"],
        "required_fields": ["source_url", "title", "body"],
    }

    with pytest.raises(ValidationError, match="must declare primary_content_fields"):
        LiveCheck(**base)
    with pytest.raises(ValidationError, match="required_fields or media_fields"):
        LiveCheck(**base, primary_content_fields=["undeclared_body"])

    check = LiveCheck(**base, primary_content_fields=["body"])
    assert check.page_role == "detail"
    assert check.primary_content_fields == ["body"]


def _listing_live_check(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "url": "https://example.com/items",
        "page_type": "item-listing",
        "page_role": "listing",
        "crawler": "0.py",
        "source_capture_ids": [7],
        "record_types": ["item-listing"],
        "required_fields": ["source_url", "detail_urls", "next_url"],
        "discovery_links": [
            {
                "field": "detail_urls",
                "target_crawler": "1.py",
                "target_page_type": "item-detail",
                "min_urls": 2,
            }
        ],
        "pagination": {
            "next_url_field": "next_url",
            "target_crawler": "0.py",
        },
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize(
    ("pagination", "required_fields"),
    [
        (
            {"next_url_field": "next_url", "target_crawler": "0.py"},
            ["source_url", "entities", "next_url"],
        ),
        (
            {
                "collected_count_field": "collected_count",
                "total_count_field": "total_count",
            },
            ["source_url", "entities", "collected_count", "total_count"],
        ),
        (
            {"terminal_field": "is_terminal"},
            ["source_url", "entities", "is_terminal"],
        ),
    ],
)
def test_listing_live_check_accepts_each_strict_pagination_proof(
    pagination: dict[str, object],
    required_fields: list[str],
) -> None:
    check = LiveCheck.model_validate(
        _listing_live_check(
            required_fields=required_fields,
            discovery_links=None,
            inline_entity_fields=["entities"],
            pagination=pagination,
        )
    )

    assert check.inline_entity_fields == ["entities"]
    assert check.pagination is not None


def test_listing_live_check_requires_flow_and_required_evidence_fields() -> None:
    with pytest.raises(ValidationError, match="must declare pagination"):
        LiveCheck.model_validate(_listing_live_check(pagination=None))
    with pytest.raises(ValidationError, match="discovery_links or inline_entity_fields"):
        LiveCheck.model_validate(
            _listing_live_check(discovery_links=None, inline_entity_fields=None)
        )
    with pytest.raises(ValidationError, match="evidence fields"):
        LiveCheck.model_validate(
            _listing_live_check(required_fields=["source_url", "title"])
        )


def test_listing_flow_shapes_forbid_extra_and_mixed_pagination_fields() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        LiveCheck.model_validate(
            _listing_live_check(
                discovery_links=[
                    {
                        "field": "detail_urls",
                        "target_crawler": "1.py",
                        "target_page_type": "item-detail",
                        "site_hint": "forbidden",
                    }
                ]
            )
        )
    with pytest.raises(ValidationError):
        LiveCheck.model_validate(
            _listing_live_check(
                pagination={
                    "next_url_field": "next_url",
                    "target_crawler": "0.py",
                    "terminal_field": "is_terminal",
                }
            )
        )


def test_non_listing_live_check_forbids_listing_flow_fields() -> None:
    for field, value in (
        ("discovery_links", _listing_live_check()["discovery_links"]),
        ("inline_entity_fields", ["entities"]),
        ("pagination", {"terminal_field": "is_terminal"}),
    ):
        with pytest.raises(ValidationError, match="allowed only for listing"):
            LiveCheck.model_validate(
                {
                    "url": "https://example.com/items/1",
                    "page_type": "item-detail",
                    "page_role": "detail",
                    "crawler": "1.py",
                    "source_capture_ids": [8],
                    "record_types": ["item"],
                    "required_fields": ["source_url", "body", "is_terminal"],
                    "primary_content_fields": ["body"],
                    field: value,
                }
            )


def test_manifest_keeps_legacy_empty_live_checks_valid() -> None:
    crawler = CrawlerArtifactManifest(
        script_id=1,
        script="0.py",
        codec="0.codec.html",
    )
    omitted = SiteAiPackageManifest(apex_hostname="example.com", crawlers=[crawler])
    explicit = SiteAiPackageManifest.model_validate(
        {
            "apex_hostname": "example.com",
            "crawlers": [crawler.model_dump(mode="json")],
            "live_checks": [],
        }
    )

    assert omitted.live_checks == []
    assert explicit.live_checks == []


def test_manifest_active_crawl_is_optional_only_for_legacy_payloads() -> None:
    legacy = SiteAiPackageManifest(apex_hostname="example.com")
    assert legacy.active_crawl is None

    declined = SiteAiPackageManifest(
        apex_hostname="example.com",
        active_crawl={
            "worthwhile": False,
            "reason": "no evidence-backed periodic discovery value",
        },
    )
    assert declined.model_dump(mode="json", exclude_none=True)["active_crawl"] == {
        "worthwhile": False,
        "reason": "no evidence-backed periodic discovery value",
    }

    periodic = SiteAiPackageManifest(
        apex_hostname="example.com",
        active_crawl={
            "worthwhile": True,
            "evidence": "stable incremental discovery supports periodic crawling",
        },
        plans=[{"entry": "plans.py:incremental", "interval_seconds": 3600}],
    )
    assert periodic.active_crawl is not None
    assert periodic.active_crawl.worthwhile is True

    with pytest.raises(ValidationError, match="at least one plan"):
        SiteAiPackageManifest(
            apex_hostname="example.com",
            active_crawl={"worthwhile": True, "evidence": "observed"},
        )
    with pytest.raises(ValidationError, match="plans to be empty"):
        SiteAiPackageManifest(
            apex_hostname="example.com",
            active_crawl={"worthwhile": False, "reason": "not worthwhile"},
            plans=[{"entry": "plans.py:full"}],
        )


def test_nonempty_manifest_live_checks_cover_every_crawler() -> None:
    crawlers = [
        CrawlerArtifactManifest(script_id=1, script="0.py", codec="0.codec.html"),
        CrawlerArtifactManifest(script_id=2, script="1.py", codec="1.codec.html"),
    ]
    check = {
        "url": "https://example.com/items/1",
        "page_type": "item",
        "crawler": "0.py",
        "source_capture_ids": [7],
        "record_types": ["item"],
        "required_fields": ["source_url", "title"],
        "min_records": 1,
    }

    with pytest.raises(ValidationError, match="do not cover package crawler"):
        SiteAiPackageManifest(
            apex_hostname="example.com",
            crawlers=crawlers,
            live_checks=[check],
        )

    manifest = SiteAiPackageManifest(
        apex_hostname="example.com",
        crawlers=crawlers,
        live_checks=[
            check,
            {
                **check,
                "url": "https://example.com/articles/1",
                "page_type": "article",
                "crawler": "1.py",
                "record_types": ["article"],
            },
        ],
    )
    assert {item.crawler for item in manifest.live_checks} == {"0.py", "1.py"}


def test_plan_registration_accepts_entry_and_optional_interval() -> None:
    once = PlanRegistration(entry="plans.py:full")
    periodic = PlanRegistration(entry="plans.py:incremental", interval_seconds=86400)

    assert once.interval_seconds is None
    assert periodic.interval_seconds == 86400


@pytest.mark.parametrize(
    "entry",
    ["plans:full", "plans.py", "../plans.py:full", "plans.py:", "plans.py:2fn"],
)
def test_plan_registration_rejects_malformed_entry(entry: str) -> None:
    with pytest.raises(ValidationError):
        PlanRegistration(entry=entry)


def test_plan_registration_rejects_non_positive_interval() -> None:
    with pytest.raises(ValidationError):
        PlanRegistration(entry="plans.py:incremental", interval_seconds=0)


def test_manifest_accepts_plans_and_rejects_duplicate_entries() -> None:
    manifest = SiteAiPackageManifest(
        apex_hostname="example.com",
        script_id=9,
        plans=[
            {"entry": "plans.py:full"},
            {"entry": "plans.py:incremental", "interval_seconds": 3600},
        ],
    )
    assert [plan.entry for plan in manifest.plans] == ["plans.py:full", "plans.py:incremental"]

    with pytest.raises(ValidationError, match="plans entries must be unique"):
        SiteAiPackageManifest(
            apex_hostname="example.com",
            script_id=9,
            plans=[{"entry": "plans.py:full"}, {"entry": "plans.py:full"}],
        )


def test_site_ai_manifest_rejects_custom_tables_without_declarations() -> None:
    with pytest.raises(ValidationError, match="custom_tables must be declared"):
        SiteAiPackageManifest(
            apex_hostname="example.com",
            storage_policy=StoragePolicy(use_custom_tables=True),
        )


def test_extraction_contract_requires_llm_semantic_policy() -> None:
    contract = _contract()

    assert contract.semantic_policy.llm_decides_borderline_cases is True
    assert "previous/next links" in contract.semantic_policy.noise_even_if_variable
    assert contract.record_schema.required_fields == ["source_url", "title", "body"]


def test_record_and_render_assertions_freeze_on_bad_output() -> None:
    contract = _contract()

    with pytest.raises(SiteAiAssertionError) as exc:
        assert_record_view({"source_url": "https://example.com/a", "title": "A"}, contract)

    decision = freeze_decision_for_failure(exc.value)
    assert decision["action"] == "freeze_apex_and_request_llm_rewrite"
    assert decision["failure_kind"] == "record_assert_fail"
    assert decision["evidence"] == {
        "missing_fields": ["body"],
        "record_type": "article",
    }


def test_record_assertion_ignores_private_runtime_fields_only() -> None:
    contract = _contract()
    record = {
        "source_url": "https://example.com/a",
        "title": "A",
        "body": "Article body",
        "_field_sources": {"title": "h1", "body": "article"},
    }

    assert_record_view(record, contract)

    with pytest.raises(SiteAiAssertionError) as exc:
        assert_record_view({**record, "undeclared_summary": "not in schema"}, contract)

    assert exc.value.failure_kind == "record_assert_fail"
    assert exc.value.evidence == {
        "undeclared_fields": ["undeclared_summary"],
        "record_type": "article",
    }


def test_record_projection_keeps_only_semantic_platform_and_private_fields() -> None:
    contract = _contract()
    projected = project_record_view(
        {
            "source_url": "https://example.com/a",
            "source_capture_id": 17,
            "title": "A",
            "body": "Article body",
            "author": "Writer",
            "region_71": "codec reconstruction only",
            "script.props.pageProps": {"large": "state"},
            "artifact_refs": {"useful_payload": {"artifact_id": 7}},
            "_field_sources": {"title": "h1"},
        },
        contract,
    )

    assert projected == {
        "source_url": "https://example.com/a",
        "source_capture_id": 17,
        "title": "A",
        "body": "Article body",
        "author": "Writer",
        "artifact_refs": {"useful_payload": {"artifact_id": 7}},
        "_field_sources": {"title": "h1"},
    }
    assert_record_view(projected, contract)


def test_unknown_route_carries_unrouted_status() -> None:
    decision = freeze_decision_for_failure(UnknownRoute("https://example.com/missing"))

    assert decision["failure_kind"] == "unknown_route"
    assert decision["evidence"]["status"] == "unrouted"


def test_render_assertion_validates_stable_render_interface() -> None:
    contract = _contract()
    contract.runtime_asserts.render_must_include = ["Article body"]

    result = assert_render_result(
        {
            "html": "<main><h1>Title</h1><article>Article body</article></main>",
            "record_keys": ["https://example.com/a"],
            "record_type": "article",
        },
        contract,
    )

    assert result.record_keys == ["https://example.com/a"]
    assert result.record_type == "article"


def test_render_assertion_accepts_safely_escaped_record_text() -> None:
    contract = _contract()
    contract.runtime_asserts.render_must_include = ["body"]
    body = 'First & <second> "quoted"\nNext line'

    result = assert_render_contains_record(
        {
            "html": (
                "<main><article><p>First &amp; &lt;second&gt; "
                "&quot;quoted&quot;<br>Next line</p></article></main>"
            ),
            "record_keys": ["https://example.com/a"],
            "record_type": "article",
        },
        {
            "source_url": "https://example.com/a",
            "title": "A",
            "body": body,
        },
        contract,
    )

    assert result.record_type == "article"


def test_render_assertion_rejects_field_label_without_record_value() -> None:
    contract = _contract()
    contract.runtime_asserts.render_must_include = ["body"]

    with pytest.raises(SiteAiAssertionError, match="missing required record values"):
        assert_render_contains_record(
            {
                "html": "<main><p>body</p></main>",
                "record_keys": ["https://example.com/a"],
                "record_type": "article",
            },
            {
                "source_url": "https://example.com/a",
                "title": "A",
                "body": "The complete article text",
            },
            contract,
        )


def test_render_assertion_requires_structured_media_url_not_numeric_leaf() -> None:
    contract = _contract()
    contract.record_schema.optional_fields.append("media")
    contract.runtime_asserts.render_must_include = ["media"]
    record = {
        "source_url": "https://example.com/a",
        "title": "A",
        "body": "Article body",
        "media": [{"page": 0, "url": "https://cdn.example.com/image.jpg"}],
    }

    result = assert_render_contains_record(
        {
            "html": '<main><img src="https://cdn.example.com/image.jpg"></main>',
            "record_keys": ["https://example.com/a"],
            "record_type": "article",
        },
        record,
        contract,
    )
    assert result.record_type == "article"

    with pytest.raises(SiteAiAssertionError, match="missing required record values"):
        assert_render_contains_record(
            {
                "html": "<main><p>media page 0</p></main>",
                "record_keys": ["https://example.com/a"],
                "record_type": "article",
            },
            record,
            contract,
        )


def test_runtime_enrichment_contract_normalizes_and_rejects_reserved_fields() -> None:
    enrichment = RuntimeEnrichmentContract(
        fields=[" body ", "media", "body"]
    )
    assert enrichment.fields == ["body", "media"]

    for reserved in ("source_url", "form", "_private"):
        with pytest.raises(ValidationError, match="reserved fields"):
            RuntimeEnrichmentContract(fields=[reserved])


def test_template_contract_meta_carries_codec_contract_fields() -> None:
    meta = TemplateContractMeta(
        apex_hostname="example.com",
        extraction_engine="codec",
        record_schema=RecordSchemaContract(
            record_type="product",
            required_fields=["source_url", "title", "price"],
            optional_fields=["csrf"],
            key_fields=["source_url"],
        ),
        semantic_policy=SemanticPolicyContract(useful_data=["title", "price"]),
        record_asserts=[{"assert": "equal", "fields": ["price_dom", "price_json"], "tol": "numeric±0.05"}],
        runtime_asserts={"body_not_empty": False, "render_must_include": ["title"]},
        derives={"url_slug": {"fn": ["slugify", {"field": "title"}], "match": "numeric+/-0.1", "on_fail": "fallback_store"}},
        volatiles={"csrf": {"type": "string", "charset": "token", "min_len": 16}},
        defaults={"ad_slot": ""},
        schema_migration={"renamed": {"amount": "price"}, "removed": ["old_price"], "added": ["currency"]},
    )

    dumped = meta.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert dumped["record_asserts"] == [{"assert": "equal", "fields": ["price_dom", "price_json"], "tol": "numeric±0.05"}]
    assert dumped["runtime_asserts"]["render_must_include"] == ["title"]
    assert dumped["derives"]["url_slug"]["match"] == "numeric+/-0.1"
    assert dumped["volatiles"]["csrf"]["min_len"] == 16
    assert dumped["schema_migration"]["renamed"] == {"amount": "price"}


def test_template_contract_meta_rejects_invalid_numeric_epsilon() -> None:
    with pytest.raises(ValidationError, match="numeric epsilon"):
        TemplateContractMeta(
            apex_hostname="example.com",
            extraction_engine="codec",
            record_schema=RecordSchemaContract(
                record_type="product",
                required_fields=["source_url", "price"],
                key_fields=["source_url"],
            ),
            semantic_policy=SemanticPolicyContract(useful_data=["price"]),
            record_asserts=[{"assert": "equal", "fields": ["a", "b"], "tol": "numeric±many"}],
        )


def test_template_contract_meta_rejects_invalid_derive_fn() -> None:
    with pytest.raises(ValidationError, match="invalid derive fn"):
        TemplateContractMeta(
            apex_hostname="example.com",
            extraction_engine="codec",
            record_schema=RecordSchemaContract(
                record_type="product",
                required_fields=["source_url", "title"],
                key_fields=["source_url"],
            ),
            semantic_policy=SemanticPolicyContract(useful_data=["title"]),
            derives={"slug": {"fn": ["eval", {"field": "title"}]}},
        )
    with pytest.raises(ValidationError, match="expects 1 argument"):
        TemplateContractMeta(
            apex_hostname="example.com",
            extraction_engine="codec",
            record_schema=RecordSchemaContract(
                record_type="product",
                required_fields=["source_url", "title"],
                key_fields=["source_url"],
            ),
            semantic_policy=SemanticPolicyContract(useful_data=["title"]),
            derives={"slug": {"fn": ["slugify"]}},
        )


def test_template_contract_meta_rejects_imperative_extraction_engine() -> None:
    with pytest.raises(ValidationError):
        TemplateContractMeta(
            apex_hostname="example.com",
            extraction_engine="imperative",
            record_schema=RecordSchemaContract(
                record_type="product",
                required_fields=["source_url", "title"],
                key_fields=["source_url"],
            ),
            semantic_policy=SemanticPolicyContract(useful_data=["title"]),
        )


def test_change_plan_allows_llm_to_choose_storage_and_migration_policy() -> None:
    plan = ChangePlan(
        decision="rewrite",
        reason="Site changed article body structure.",
        change_type="site_redesign",
        data_policy=StoragePolicy(
            store_artifacts=["images", "css"],
            use_custom_tables=True,
            custom_tables=["article_records_v2"],
        ),
        render_impact="Old records keep old renderer; v2 records render with article.html.",
        rollback_plan="Route back to the previous numbered script and keep production data unchanged.",
    )

    assert plan.data_policy.store_artifacts == ["images", "css"]
    assert plan.migration_policy.production_data_action == "none"
