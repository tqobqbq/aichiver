from __future__ import annotations

from aichiver.db.models import Base

from aichiver.db.sequence_policy import (
    CACHED_IDENTITY_COLUMNS,
    EXPLICIT_ID_COLUMNS_WITHOUT_SEQUENCE,
    HIGH_THROUGHPUT_SEQUENCE_CACHE,
    SEQUENCE_CACHE_BY_COLUMN,
)


def test_metadata_declares_only_the_two_reviewed_cached_identities() -> None:
    actual = {
        f"{table.name}.{column.name}": column.identity.cache
        for table in Base.metadata.sorted_tables
        for column in table.columns
        if column.identity is not None
    }

    assert (
        actual
        == {
            identity: HIGH_THROUGHPUT_SEQUENCE_CACHE
            for identity in CACHED_IDENTITY_COLUMNS
        }
        == {
            "get_urls.id": 1024,
            "post_urls.id": 1024,
        }
    )
    assert SEQUENCE_CACHE_BY_COLUMN["artifact_files.id"] == 1
    assert SEQUENCE_CACHE_BY_COLUMN["proxy_endpoints.id"] == 1
    assert {
        "artifacts.id",
        "get_captures.id",
        "get_url_states.url_id",
        "post_captures.id",
    }.issubset(EXPLICIT_ID_COLUMNS_WITHOUT_SEQUENCE)
