import pytest

from webarchiver.structured_tables import (
    DdlGateContext,
    StructuredTablePlacementContext,
    StructuredColumnSpec,
    StructuredTableSpec,
    StructuredTableSpecError,
    build_lineage_metadata,
    decide_ddl_gate,
    resolve_structured_table_target_schema,
    simulate_structured_table_ddl,
    validate_structured_table_spec,
)


def _article_spec() -> StructuredTableSpec:
    return StructuredTableSpec(
        table_name="example_articles",
        owner_script_id=7,
        owner_script_version="v3",
        schema_version="articles-v1",
        columns=(
            StructuredColumnSpec("title", "text", nullable=False),
            StructuredColumnSpec("published_at", "timestamp", nullable=True),
            StructuredColumnSpec("score", "numeric", nullable=True),
        ),
        purpose="article facts extracted from example.com",
    )


def test_validate_structured_table_spec_binds_table_to_script_and_schema_version() -> None:
    spec = validate_structured_table_spec(_article_spec())

    assert spec.table_name == "example_articles"
    assert spec.owner_script_id == 7
    assert spec.owner_script_version == "v3"
    assert spec.schema_version == "articles-v1"
    assert [column.name for column in spec.columns] == ["title", "published_at", "score"]


@pytest.mark.parametrize(
    "spec,error",
    [
        (
            StructuredTableSpec(
                table_name="public.bad",
                owner_script_id=7,
                owner_script_version="v3",
                schema_version="articles-v1",
                columns=(StructuredColumnSpec("title", "text"),),
            ),
            "Unsafe SQL identifier",
        ),
        (
            StructuredTableSpec(
                table_name="example_articles",
                owner_script_id=0,
                owner_script_version="v3",
                schema_version="articles-v1",
                columns=(StructuredColumnSpec("title", "text"),),
            ),
            "owner_script_id must be positive",
        ),
        (
            StructuredTableSpec(
                table_name="example_articles",
                owner_script_id=7,
                owner_script_version="v3",
                schema_version="articles-v1",
                columns=(StructuredColumnSpec("_wa_source_url_id", "integer"),),
            ),
            "reserved metadata column",
        ),
        (
            StructuredTableSpec(
                table_name="example_articles",
                owner_script_id=7,
                owner_script_version="v3",
                schema_version="articles-v1",
                columns=(StructuredColumnSpec("payload", "bytea"),),
            ),
            "Unsupported structured column type",
        ),
    ],
)
def test_validate_structured_table_spec_rejects_unsafe_or_ungoverned_shapes(
    spec: StructuredTableSpec,
    error: str,
) -> None:
    with pytest.raises(StructuredTableSpecError, match=error):
        validate_structured_table_spec(spec)


def test_simulate_structured_table_ddl_includes_platform_metadata_and_lineage_without_executing() -> None:
    simulation = simulate_structured_table_ddl(_article_spec(), target_schema="trial_pkg_5_run_9")

    assert simulation.mode == "simulate"
    assert simulation.target_schema == "trial_pkg_5_run_9"
    assert simulation.table_name == "example_articles"
    assert simulation.qualified_table == "trial_pkg_5_run_9.example_articles"
    assert simulation.executes_ddl is False
    assert simulation.owner == {
        "script_id": 7,
        "script_version": "v3",
        "schema_version": "articles-v1",
    }
    assert simulation.metadata_columns["_wa_source_url_id"] == "integer"
    assert simulation.metadata_columns["_wa_lineage_json"] == "jsonb"
    assert "CREATE TABLE IF NOT EXISTS trial_pkg_5_run_9.example_articles" in simulation.statements[0]
    assert "_wa_source_script_version text NOT NULL" in simulation.statements[0]
    assert "COMMENT ON TABLE trial_pkg_5_run_9.example_articles" in simulation.statements[1]
    assert "script_id=7" in simulation.statements[1]
    assert "schema_version=articles-v1" in simulation.statements[1]


def test_build_lineage_metadata_requires_row_level_source_identity() -> None:
    lineage = build_lineage_metadata(
        spec=_article_spec(),
        source_url_id=101,
        source_capture_kind="get",
        source_capture_id=202,
        run_id="trial-run-9",
        evidence_refs=("artifact:sha256:abc",),
    )

    assert lineage["_wa_source_url_id"] == 101
    assert lineage["_wa_source_capture_kind"] == "get"
    assert lineage["_wa_source_capture_id"] == 202
    assert lineage["_wa_source_script_id"] == 7
    assert lineage["_wa_source_script_version"] == "v3"
    assert lineage["_wa_table_schema_version"] == "articles-v1"
    assert lineage["_wa_source_run_id"] == "trial-run-9"
    assert lineage["_wa_lineage_json"] == {
        "table_name": "example_articles",
        "purpose": "article facts extracted from example.com",
        "evidence_refs": ["artifact:sha256:abc"],
    }


def test_gate_allows_trial_schema_ddl_but_blocks_public_ddl() -> None:
    decision = decide_ddl_gate(
        _article_spec(),
        DdlGateContext(
            requested_mode="trial",
            can_enable_real_ddl=False,
            trial_schema_name="trial_pkg_5_run_9",
            review_event_type=None,
        ),
    )

    assert decision.allowed is True
    assert decision.action == "trial_schema_only"
    assert decision.target_schema == "trial_pkg_5_run_9"
    assert decision.requires_public_gate is True
    assert decision.audit_event["event_type"] == "structured_table_ddl_trial"
    assert decision.audit_event["reviewed"] is False


@pytest.mark.parametrize("review_event_type", ["review", "re_review"])
def test_gate_allows_public_ddl_only_after_script_gate_and_review_event(review_event_type: str) -> None:
    decision = decide_ddl_gate(
        _article_spec(),
        DdlGateContext(
            requested_mode="public",
            can_enable_real_ddl=True,
            trial_schema_name=None,
            review_event_type=review_event_type,
            reviewer="alice",
        ),
    )

    assert decision.allowed is True
    assert decision.action == "public_ddl_allowed"
    assert decision.target_schema == "public"
    assert decision.audit_event["event_type"] == f"structured_table_ddl_{review_event_type}"
    assert decision.audit_event["reviewed"] is True
    assert decision.audit_event["reviewer"] == "alice"


def test_resolve_structured_table_target_schema_keeps_active_compat_tables_in_public() -> None:
    placement = resolve_structured_table_target_schema(
        _article_spec(),
        StructuredTablePlacementContext(mode="public_compat"),
    )

    assert placement.mode == "public_compat"
    assert placement.target_schema == "public"
    assert placement.requires_package_binding is False
    assert placement.audit_evidence == {
        "placement_mode": "public_compat",
        "target_schema": "public",
    }


def test_resolve_structured_table_target_schema_binds_package_version_tables_to_promoted_schema() -> None:
    placement = resolve_structured_table_target_schema(
        _article_spec(),
        StructuredTablePlacementContext(
            mode="package_version",
            package_id=5,
            package_version=2,
        ),
    )

    assert placement.mode == "package_version"
    assert placement.target_schema == "pkg_5_v2"
    assert placement.requires_package_binding is True
    assert placement.audit_evidence == {
        "placement_mode": "package_version",
        "package_id": 5,
        "package_version": 2,
        "promoted_schema_name": "pkg_5_v2",
        "target_schema": "pkg_5_v2",
    }


def test_gate_places_reviewed_package_version_ddl_in_promoted_package_schema() -> None:
    decision = decide_ddl_gate(
        _article_spec(),
        DdlGateContext(
            requested_mode="public",
            can_enable_real_ddl=True,
            trial_schema_name=None,
            review_event_type="review",
            reviewer="alice",
            placement=StructuredTablePlacementContext(
                mode="package_version",
                package_id=5,
                package_version=2,
            ),
        ),
    )

    assert decision.allowed is True
    assert decision.action == "promoted_package_schema_ddl_allowed"
    assert decision.target_schema == "pkg_5_v2"
    assert decision.requires_public_gate is False
    assert decision.audit_event["target_schema"] == "pkg_5_v2"
    assert decision.audit_event["placement_mode"] == "package_version"
    assert decision.audit_event["package_id"] == 5
    assert decision.audit_event["package_version"] == 2
    assert decision.audit_event["promoted_schema_name"] == "pkg_5_v2"


def test_gate_blocks_public_ddl_when_script_gate_or_review_event_is_missing() -> None:
    decision = decide_ddl_gate(
        _article_spec(),
        DdlGateContext(
            requested_mode="public",
            can_enable_real_ddl=False,
            trial_schema_name=None,
            review_event_type=None,
        ),
    )

    assert decision.allowed is False
    assert decision.action == "blocked_public_ddl"
    assert decision.target_schema == "public"
    assert decision.reason == "script DDL gate is not satisfied"
    assert decision.audit_event["event_type"] == "structured_table_ddl_blocked"
    assert decision.audit_event["reviewed"] is False
