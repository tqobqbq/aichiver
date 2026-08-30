import pytest

from sqlalchemy.dialects import postgresql

from aichiver.db.models import Base

from aichiver.db.schema_status.constraints import (
    _actual_foreign_key_signatures,
    _format_foreign_key_signature,
    _normalize_check_expression,
)

from aichiver.db.schema_status.fingerprint import (
    _metadata_table_fingerprint,
    _sequence_policy_fingerprint,
)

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


def test_metadata_fingerprint_source_includes_pk_order_and_server_defaults() -> None:
    dialect = postgresql.dialect()
    composite = _metadata_table_fingerprint(
        Base.metadata.tables["apex_rate_limit_windows"],
        dialect=dialect,
    )
    get_state = _metadata_table_fingerprint(
        Base.metadata.tables["get_url_states"],
        dialect=dialect,
    )
    topic_labels = _metadata_table_fingerprint(
        Base.metadata.tables["topic_page_labels"],
        dialect=dialect,
    )
    full_domains = _metadata_table_fingerprint(
        Base.metadata.tables["full_domains"],
        dialect=dialect,
    )

    assert "primary_key=(apex_hostname, duration_seconds)" in composite
    assert (
        "score:SMALLINT:nullable=False:primary_key=False:"
        "autoincrement=auto:default='0':identity=None"
    ) in get_state
    assert (
        "uncertainty:SMALLINT:nullable=False:primary_key=False:"
        "autoincrement=auto:default='100':identity=None"
    ) in get_state
    assert (
        "one_hop_score:SMALLINT:nullable=True:primary_key=False:"
        "autoincrement=auto:default=None:identity=None"
    ) in get_state
    assert (
        "processing_completed_count:INTEGER:nullable=False:primary_key=False:"
        "autoincrement=auto:default='0':identity=None"
    ) in get_state
    assert "foreign_keys=" in get_state
    assert (
        "ix_topic_page_labels_recent INDEX USING btree "
        "(created_at DESC NULLS FIRST OPCLASS <default>, "
        "id DESC NULLS FIRST OPCLASS <default>) STATE VALID READY LIVE"
    ) in topic_labels
    assert "sample_weight:" not in topic_labels
    assert "source_code:SMALLINT:" in topic_labels
    assert "confidence:DOUBLE PRECISION:" in topic_labels
    assert "UNIQUE NULLS NOT DISTINCT (apex_domain_id, subdomain)" in full_domains
    assert _sequence_policy_fingerprint(
        "content_type_codes.id",
        1,
        dialect=dialect,
    ) == (
        "content_type_codes.id:owner=database_owner:persistence=permanent:"
        "cache=1:type=smallint:min=1:max=32767"
    )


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


def test_foreign_key_signature_freezes_schema_and_enforcement() -> None:
    class _Inspector:
        @staticmethod
        def get_foreign_keys(_table_name: str) -> list[dict[str, object]]:
            return [
                {
                    "name": "get_url_states_url_id_fkey",
                    "constrained_columns": ["url_id"],
                    "referred_schema": "archive",
                    "referred_table": "get_urls",
                    "referred_columns": ["id"],
                    "options": {"ondelete": "CASCADE"},
                }
            ]

    signature = next(
        iter(
            _actual_foreign_key_signatures(
                _Inspector(),  # type: ignore[arg-type]
                "get_url_states",
                current_schema="public",
                catalog_states={
                    ("get_url_states", "get_url_states_url_id_fkey"): (
                        True,
                        False,
                    )
                },
            )
        )
    )

    rendered = _format_foreign_key_signature(signature)
    assert "REFERENCES archive.get_urls (id)" in rendered
    assert rendered.endswith("VALID NOT ENFORCED")


@pytest.mark.parametrize(
    ("rendered", "normalized"),
    (
        ("((0)::SMALLINT)", "0"),
        ("(false)::pg_catalog.bool", "false"),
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
    ("declared", "reflected"),
    (
        (
            "length(provider) BETWEEN 1 AND 64",
            "length((provider)::text) >= 1 AND length((provider)::text) <= 64",
        ),
        (
            "sample_weight > 0 AND sample_weight <= 1",
            "sample_weight > (0)::double precision "
            "AND sample_weight <= (1)::double precision",
        ),
        (
            "source_kind IN ('human', 'llm')",
            "(source_kind)::text = ANY "
            "((ARRAY['human'::character varying, "
            "'llm'::character varying])::text[])",
        ),
        (
            "jsonb_array_length(reason_codes_json) BETWEEN 1 AND 16",
            "jsonb_array_length(reason_codes_json) >= 1 AND "
            "jsonb_array_length(reason_codes_json) <= 16",
        ),
        (
            "jsonb_typeof(reason_codes_json) = 'array' AND "
            "jsonb_array_length(reason_codes_json) BETWEEN 1 AND 16 AND "
            "pg_column_size(reason_codes_json) <= 2048",
            "jsonb_typeof(reason_codes_json) = 'array'::text AND "
            "jsonb_array_length(reason_codes_json) >= 1 AND "
            "jsonb_array_length(reason_codes_json) <= 16 AND "
            "pg_column_size(reason_codes_json) <= 2048",
        ),
    ),
)
def test_check_normalization_ignores_postgresql_deparser_rewrites(
    declared: str,
    reflected: str,
) -> None:
    assert _normalize_check_expression(declared) == _normalize_check_expression(
        reflected
    )


def test_check_normalization_preserves_business_bounds() -> None:
    expected = _normalize_check_expression("length(provider) BETWEEN 1 AND 64")
    drifted = _normalize_check_expression("length(provider) BETWEEN 1 AND 63")

    assert expected != drifted
