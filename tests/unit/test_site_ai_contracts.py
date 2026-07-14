import pytest
from pydantic import ValidationError

from webarchiver.site_ai.contracts import (
    ChangePlan,
    PlanRegistration,
    RecordSchemaContract,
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
    assert_render_result,
    freeze_decision_for_failure,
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
