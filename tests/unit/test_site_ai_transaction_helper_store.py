from __future__ import annotations

from datetime import UTC, datetime

import xxhash

from webarchiver.site_ai.db_broker import PlatformResult
from webarchiver.site_ai.platform_helpers import ArchiveRequest, FetchResult
from webarchiver.site_ai.transaction_helper_store import (
    PostgresTransactionHelperStore,
)


class _Transaction:
    def __init__(self, results: list[PlatformResult], events: list[object]) -> None:
        self.results = list(results)
        self.events = events

    def helper_execute(self, statement, parameters=None, *, max_rows=1):
        self.events.append(("sql", " ".join(statement.split()), parameters, max_rows))
        if not self.results:
            raise AssertionError("unexpected helper SQL")
        return self.results.pop(0)


class _Storage:
    def __init__(self, events: list[object]) -> None:
        self.events = events
        self.ranges: dict[str, bytes] = {}

    def write_allocated_bytes(self, data, *, file_id, offset):
        self.events.append(("write", file_id, offset, data))
        self.ranges[f"artifact-pack://{file_id}/{offset}/{len(data)}"] = data

    def matches_bytes(self, key, expected):
        self.events.append(("match", key, expected))
        return self.ranges.get(key) == expected


def _result(columns: tuple[str, ...], *rows: tuple[object, ...]) -> PlatformResult:
    return PlatformResult(columns=columns, rows=rows)


def _store(
    results: list[PlatformResult],
    events: list[object],
    storage: _Storage,
) -> PostgresTransactionHelperStore:
    return PostgresTransactionHelperStore(
        _Transaction(results, events),  # type: ignore[arg-type]
        storage_factory=lambda: storage,
        packfile_max_bytes=1024,
        multipart_boundary="----WebArchiver-0123456789abcdef0123456789abcdef",
    )


def test_submit_url_uses_only_transaction_helper_sql_and_keeps_storage_lazy() -> None:
    events: list[object] = []
    storage = _Storage(events)
    store = _store(
        [
            _result(("id",), (1,)),
            _result(("id",), (2,)),
            _result(("id",), (3,)),
            _result(("id",), (4,)),
        ],
        events,
        storage,
    )

    assert store.submit_url("https://forum.example.com/a?x=1") == 4

    sql = [event[1] for event in events if event[0] == "sql"]
    assert len(sql) == 4
    assert all("public." in statement for statement in sql)
    assert any("public.get_urls" in statement for statement in sql)
    assert not any("captures" in statement or "artifacts" in statement for statement in sql)
    assert not any(event[0] in {"write", "match"} for event in events)


def test_standalone_artifact_ignores_content_type_and_reuses_exact_bytes() -> None:
    events: list[object] = []
    storage = _Storage(events)
    body = b"exact bytes"
    digest = xxhash.xxh3_128_hexdigest(body)
    store = _store(
        [
            _result(("locked",), (None,)),
            _result(
                (
                    "id",
                    "file_id",
                    "offset",
                    "size_bytes",
                    "content_hash",
                    "is_deleted",
                    "deleted_at",
                    "written_bytes",
                )
            ),
            _result(("id", "written_bytes")),
            _result(("id", "written_bytes"), (7, 0)),
            _result(("id",), (9,)),
            _result(("locked",), (None,)),
            _result(
                (
                    "id",
                    "file_id",
                    "offset",
                    "size_bytes",
                    "content_hash",
                    "is_deleted",
                    "deleted_at",
                    "written_bytes",
                ),
                (9, 7, 0, len(body), digest, False, None, len(body)),
            ),
        ],
        events,
        storage,
    )

    assert store.store_artifact(body, "text/plain") == 9
    assert store.store_artifact(body, "application/octet-stream") == 9

    write_index = next(index for index, event in enumerate(events) if event[0] == "write")
    metadata_index = next(
        index
        for index, event in enumerate(events)
        if event[0] == "sql" and "WITH claimed AS" in event[1]
    )
    metadata_sql = events[metadata_index][1]
    assert 'file_id, "offset", size_bytes' in metadata_sql
    existing_sql = next(
        event[1]
        for event in events
        if event[0] == "sql" and "FROM public.artifacts AS artifact" in event[1]
    )
    assert 'artifact."offset"' in existing_sql
    assert write_index < metadata_index
    assert sum(event[0] == "write" for event in events) == 1
    assert sum(event[0] == "match" for event in events) == 1
    assert not any(
        event[0] == "sql" and "content_type_codes" in event[1] for event in events
    )


def test_get_archive_writes_one_explicit_capture_graph() -> None:
    events: list[object] = []
    storage = _Storage(events)
    started = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    finished = datetime(2026, 1, 2, 3, 4, 6, tzinfo=UTC)
    store = _store(
        [
            _result(("id",), (1,)),
            _result(("id",), (2,)),
            _result(("id",), (3,)),
            _result(("id",), (4,)),
            _result(("locked",), (None,)),
            _result(
                (
                    "id",
                    "file_id",
                    "offset",
                    "size_bytes",
                    "content_hash",
                    "is_deleted",
                    "deleted_at",
                    "written_bytes",
                )
            ),
            _result(("id", "written_bytes")),
            _result(("id", "written_bytes"), (7, 0)),
            _result(("id",), (8,)),
            _result(("id",), (9,)),
            _result(("id", "finished_at"), (10, finished)),
        ],
        events,
        storage,
    )

    value = store.archive_capture(
        ArchiveRequest(
            "https://example.com/archive",
            "GET",
            b"",
            None,
            started_at=started,
            finished_at=finished,
        ),
        FetchResult(
            b"<html></html>",
            200,
            "Text/HTML; Charset=UTF-8",
            "https://example.com/archive",
            {},
        ),
    )

    assert value == {
        "capture_kind": "get",
        "capture_id": 10,
        "url_id": 4,
        "artifact_id": 8,
        "http_status": 200,
        "content_type": 'text/html; charset="UTF-8"',
        "final_url": "https://example.com/archive",
        "finished_at": finished,
    }
    get_url_sql = next(
        event[1]
        for event in events
        if event[0] == "sql" and "INSERT INTO public.get_urls" in event[1]
    )
    assert "first_seen_at" not in get_url_sql
    assert sum(
        event[0] == "sql" and "INSERT INTO public.get_captures" in event[1]
        for event in events
    ) == 1
    assert not any(
        event[0] == "sql" and "post_captures" in event[1] for event in events
    )
