import pytest


from aichiver.db.models import Base



from aichiver.db.schema_status.indexes import _required_index_catalog_drift

from aichiver.db.schema_status.ownership import _owner_signature_drift

from aichiver.db.schema_status.sequences import (
    _sequence_owner_persistence_drift,
)

from aichiver.db.schema_status.tables import _normalize_default


def test_required_index_catalog_state_rejects_invalid_or_nonlive_index() -> None:
    table = Base.metadata.tables["llm_jobs"]
    states = {
        (table.name, str(index.name)): (True, True, True) for index in table.indexes
    }
    states[(table.name, "ix_llm_jobs_apex_domain_id")] = (False, True, False)

    assert _required_index_catalog_drift(table, states) == [
        "ix_llm_jobs_apex_domain_id state is "
        "valid=False, ready=True, live=False; expected all true"
    ]


def test_owner_comparison_uses_database_owner_not_another_drifted_object() -> None:
    assert _owner_signature_drift(
        "aichiver_owner",
        {
            "schema public": "wrong_owner",
            "table alembic_version": "wrong_owner",
            "function public.aichiver_project_second(timestamptz)": ("wrong_owner"),
        },
    ) == [
        "function public.aichiver_project_second(timestamptz) owner is "
        "'wrong_owner'; expected 'aichiver_owner'",
        "schema public owner is 'wrong_owner'; expected 'aichiver_owner'",
        "table alembic_version owner is 'wrong_owner'; expected " "'aichiver_owner'",
    ]

    assert _sequence_owner_persistence_drift(
        "get_urls.id",
        {
            "sequence_owner": "wrong_owner",
            "sequence_persistence": "t",
        },
        expected_owner="aichiver_owner",
    ) == [
        "get_urls.id sequence owner is 'wrong_owner'; expected " "'aichiver_owner'",
        "get_urls.id sequence persistence is 't'; expected 'p'",
    ]


@pytest.mark.parametrize(
    ("rendered", "normalized"),
    (
        ("((0)::SMALLINT)", "0"),
        ("(false)::pg_catalog.bool", "false"),
        ("((TRUE)::boolean)", "true"),
        ("(-100)::bigint", "-100"),
        (
            "(public.aichiver_project_second(CURRENT_TIMESTAMP))",
            "aichiver_project_second(current_timestamp)",
        ),
    ),
)
def test_default_normalization_ignores_catalog_cast_and_parenthesis_rendering(
    rendered: str,
    normalized: str,
) -> None:
    assert _normalize_default(rendered) == normalized


@pytest.mark.parametrize(
    "expression",
    (
        "((100)::boolean)::integer",
        "(false)::integer",
        "(0.1)::integer",
        "'A  B'::text",
        "'public.A'::text",
        "'A''B'::text",
        "'0'::integer",
    ),
)
def test_default_normalization_preserves_semantic_casts_and_literals(
    expression: str,
) -> None:
    assert _normalize_default(expression) == expression
