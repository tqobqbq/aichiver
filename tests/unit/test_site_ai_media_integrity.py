from __future__ import annotations

from types import SimpleNamespace

import pytest

from webarchiver.site_ai.media_integrity import validate_record_media_integrity


class _PrefixStorage:
    def __init__(self, values: dict[str, bytes]):
        self.values = values
        self.calls: list[tuple[str, int]] = []

    def get_bytes_prefix(self, path: str, max_bytes: int) -> bytes:
        self.calls.append((path, max_bytes))
        return self.values[path][:max_bytes]


def _artifact_loader(artifacts):
    def load(_db, artifact_id: int):
        return artifacts.get(artifact_id)

    return load


def _artifact(artifact_id: int, path: str):
    return SimpleNamespace(
        id=artifact_id,
        storage_path=path,
        size_bytes=100,
        is_deleted=False,
    )


def _run(records, *, fields, stored_ids, artifacts, values, **kwargs):
    storage = _PrefixStorage(values)
    result = validate_record_media_integrity(
        object(),
        records=records,
        media_fields=fields,
        stored_artifact_ids=stored_ids,
        storage=storage,
        artifact_for_id=_artifact_loader(artifacts),
        **kwargs,
    )
    return result, storage


def test_each_media_url_resolves_to_a_distinct_current_run_artifact() -> None:
    first = "https://cdn.example.test/image/1.png"
    second = "https://cdn.example.test/image/2.png"
    result, storage = _run(
        [
            {
                "id": 7,
                "record_json": {"gallery_urls": [first, second]},
                "artifact_refs_json": {
                    "gallery_0": {"artifact_id": 11, "source_url": first},
                    "gallery_1": {"artifact_id": 12, "source_url": second},
                },
            }
        ],
        fields=["gallery_urls"],
        stored_ids=[11, 12],
        artifacts={11: _artifact(11, "first"), 12: _artifact(12, "second")},
        values={
            "first": b"\x89PNG\r\n\x1a\nfirst",
            "second": b"\xff\xd8\xffsecond",
        },
    )

    assert result["passed"] is True
    assert result["counts"]["checked_items"] == 2
    assert result["records"][0]["fields"][0]["passed"] is True
    assert storage.calls == [("first", 4096), ("second", 4096)]


def test_advertised_media_count_rejects_silently_partial_collection() -> None:
    media_url = "https://cdn.example.test/image/1.png"
    result, _storage = _run(
        [
            {
                "record_json": {
                    "page_count": "2",
                    "gallery_urls": [media_url],
                },
                "artifact_refs_json": {
                    "gallery_0": {"artifact_id": 11, "source_url": media_url},
                },
            }
        ],
        fields=["gallery_urls"],
        expected_media_count_field="page_count",
        stored_ids=[11],
        artifacts={11: _artifact(11, "first")},
        values={"first": b"\x89PNG\r\n\x1a\nfirst"},
    )

    assert result["passed"] is False
    assert any(
        issue == {
            "code": "media_expected_count_mismatch",
            "record_index": 0,
            "field": "gallery_urls",
            "expected": 2,
            "observed": 1,
        }
        for issue in result["issues"]
    )


def test_advertised_media_count_accepts_complete_collection() -> None:
    urls = [
        "https://cdn.example.test/image/1.png",
        "https://cdn.example.test/image/2.png",
    ]
    result, _storage = _run(
        [
            {
                "record_json": {"page_count": 2, "gallery_urls": urls},
                "artifact_refs_json": {
                    f"gallery_{index}": {"artifact_id": 11 + index, "url": url}
                    for index, url in enumerate(urls)
                },
            }
        ],
        fields=["gallery_urls"],
        expected_media_count_field="page_count",
        stored_ids=[11, 12],
        artifacts={11: _artifact(11, "first"), 12: _artifact(12, "second")},
        values={"first": b"first", "second": b"second"},
    )

    assert result["passed"] is True
    assert result["records"][0]["expected_media_count"] == 2


def test_every_record_and_declared_field_must_have_media_evidence() -> None:
    media_url = "https://cdn.example.test/image.png"
    result, _storage = _run(
        [
            {
                "record_json": {"media_url": media_url},
                "artifact_refs_json": {
                    "media": {"artifact_id": 11, "url": media_url}
                },
            },
            {"record_json": {"title": "No media"}, "artifact_refs_json": {}},
        ],
        fields=["media_url"],
        stored_ids=[11],
        artifacts={11: _artifact(11, "media")},
        values={"media": b"\x89PNG\r\n\x1a\nmedia"},
    )

    assert result["passed"] is False
    assert result["records"][0]["passed"] is True
    assert result["records"][1]["passed"] is False
    assert any(
        issue["code"] == "media_field_missing" and issue["record_index"] == 1
        for issue in result["issues"]
    )


def test_artifact_must_be_from_current_execution_before_any_io() -> None:
    media_url = "https://cdn.example.test/old.png"
    result, storage = _run(
        [
            {
                "record_json": {"media_url": media_url},
                "artifact_refs_json": {
                    "media": {"artifact_id": 99, "url": media_url}
                },
            }
        ],
        fields=["media_url"],
        stored_ids=[11],
        artifacts={99: _artifact(99, "old")},
        values={"old": b"\x89PNG\r\n\x1a\nold"},
    )

    assert result["passed"] is False
    assert storage.calls == []
    assert any(
        issue["code"] == "media_artifact_not_from_current_run"
        for issue in result["issues"]
    )


def test_distinct_media_urls_cannot_share_one_artifact() -> None:
    first = "https://cdn.example.test/one.png"
    second = "https://cdn.example.test/two.png"
    result, storage = _run(
        [
            {
                "record_json": {
                    "images": [
                        {"url": first, "artifact_id": 11},
                        {"url": second, "artifact_id": 11},
                    ]
                },
                "artifact_refs_json": {},
            }
        ],
        fields=["images"],
        stored_ids=[11],
        artifacts={11: _artifact(11, "media")},
        values={"media": b"\x89PNG\r\n\x1a\nmedia"},
    )

    assert result["passed"] is False
    assert storage.calls == [("media", 4096)]
    assert result["records"][0]["duplicate_artifact_urls"][0]["artifact_id"] == 11
    assert any(
        issue["code"] == "artifact_reused_for_distinct_media_urls"
        for issue in result["issues"]
    )


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (b"", "media_artifact_empty_or_unreadable"),
        (b"  <!DOCTYPE html><html><body>blocked</body></html>", "media_artifact_is_html"),
    ],
)
def test_media_artifact_must_be_nonempty_and_non_html(payload: bytes, code: str) -> None:
    media_url = "https://cdn.example.test/media.bin"
    result, _storage = _run(
        [
            {
                "record_json": {"media_url": media_url},
                "artifact_refs_json": {
                    "media": {"artifact_id": 11, "url": media_url}
                },
            }
        ],
        fields=["media_url"],
        stored_ids=[11],
        artifacts={11: _artifact(11, "media")},
        values={"media": payload},
    )

    assert result["passed"] is False
    assert any(issue["code"] == code for issue in result["issues"])


def test_prefix_reads_are_bounded_and_cached_across_fields() -> None:
    result, storage = _run(
        [
            {
                "record_json": {
                    "reader_artifact_id": 11,
                    "reader_content_type": "image/png",
                },
                "artifact_refs_json": {
                    "reader": {"artifact_id": 11, "content_type": "image/png"}
                },
            }
        ],
        fields=["reader_artifact_id", "reader_content_type"],
        stored_ids=[11],
        artifacts={11: _artifact(11, "media")},
        values={"media": b"\x89PNG\r\n\x1a\n" + b"x" * 10000},
        prefix_bytes=64,
    )

    assert result["passed"] is True
    assert storage.calls == [("media", 64)]
    assert result["counts"]["artifact_prefix_reads"] == 1


def test_capture_id_field_still_requires_a_bound_artifact_reference() -> None:
    result, storage = _run(
        [
            {
                "record_json": {"image_capture_id": 21},
                "artifact_refs_json": {
                    "image": {"capture_id": 21, "artifact_id": 11}
                },
            }
        ],
        fields=["image_capture_id"],
        stored_ids=[11],
        artifacts={11: _artifact(11, "media")},
        values={"media": b"binary"},
    )

    assert result["passed"] is True
    item = result["records"][0]["fields"][0]["items"][0]
    assert item["capture_id"] == 21
    assert item["artifact_id"] == 11
    assert storage.calls == [("media", 4096)]


def test_url_without_an_unambiguous_artifact_ref_fails_closed() -> None:
    result, _storage = _run(
        [{"record_json": {"media_url": "https://cdn.example.test/media.png"}}],
        fields=["media_url"],
        stored_ids=[],
        artifacts={},
        values={},
    )

    assert result["passed"] is False
    assert any(
        issue["code"] == "media_artifact_ref_missing_or_ambiguous"
        for issue in result["issues"]
    )


def test_record_limit_fails_instead_of_silently_accepting_omitted_records() -> None:
    result, _storage = _run(
        [{"record_json": {"media_artifact_id": 11}}] * 2,
        fields=["media_artifact_id"],
        stored_ids=[11],
        artifacts={11: _artifact(11, "media")},
        values={"media": b"binary"},
        max_records=1,
    )

    assert result["passed"] is False
    assert result["counts"]["checked_records"] == 1
    assert any(issue["code"] == "record_limit_exceeded" for issue in result["issues"])


def test_total_item_limit_bounds_the_result_and_fails_closed() -> None:
    urls = [f"https://cdn.example.test/{index}.png" for index in range(3)]
    result, _storage = _run(
        [
            {
                "record_json": {"gallery_urls": urls},
                "artifact_refs_json": {
                    f"gallery_{index}": {"artifact_id": 11 + index, "url": url}
                    for index, url in enumerate(urls)
                },
            }
        ],
        fields=["gallery_urls"],
        stored_ids=[11, 12, 13],
        artifacts={
            11: _artifact(11, "one"),
            12: _artifact(12, "two"),
            13: _artifact(13, "three"),
        },
        values={"one": b"1", "two": b"2", "three": b"3"},
        max_total_items=2,
    )

    assert result["passed"] is False
    assert result["counts"]["checked_items"] == 2
    assert len(result["records"][0]["fields"][0]["items"]) == 2
    assert any(
        issue["code"] == "total_media_item_limit_exceeded"
        for issue in result["issues"]
    )
