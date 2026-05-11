from __future__ import annotations

from types import SimpleNamespace

from webarchiver.application.generated_benchmarks import (
    GeneratedScriptBenchmarkDatasetService,
    record_generated_script_benchmark_dataset,
    serialize_generated_script_benchmark_dataset,
)


class _FakeDb:
    def __init__(self) -> None:
        self.added = []
        self.flushed = False

    def add(self, row) -> None:
        row.id = len(self.added) + 1
        self.added.append(row)

    def flush(self) -> None:
        self.flushed = True


def test_record_generated_script_benchmark_dataset_persists_reusable_urls() -> None:
    db = _FakeDb()

    dataset = record_generated_script_benchmark_dataset(
        db,
        name="example articles",
        apex_domain="example.com",
        description="Representative article URLs",
        source="operator",
        urls=[
            {"url": "https://example.com/article/1", "expected_capture_kind": "get", "metadata": {"kind": "article"}},
            "https://example.com/article/2",
        ],
        metadata={"sample_set": "articles"},
    )

    assert db.flushed is True
    assert db.added[0] is dataset
    assert dataset.name == "example articles"
    assert dataset.apex_domain == "example.com"
    assert dataset.source == "operator"
    assert dataset.metadata_json == {"sample_set": "articles"}
    assert db.added[1].dataset_id == dataset.id
    assert db.added[1].url == "https://example.com/article/1"
    assert db.added[1].expected_capture_kind == "get"
    assert db.added[1].metadata_json == {"kind": "article"}
    assert db.added[2].url == "https://example.com/article/2"


def test_serialize_generated_script_benchmark_dataset_includes_urls() -> None:
    dataset = SimpleNamespace(
        id=7,
        name="example articles",
        description=None,
        apex_domain="example.com",
        source="operator",
        metadata_json={"sample_set": "articles"},
        created_at=None,
    )
    rows = [
        SimpleNamespace(
            id=11,
            dataset_id=7,
            url="https://example.com/article/1",
            expected_capture_kind="get",
            metadata_json={"kind": "article"},
            created_at=None,
        )
    ]

    assert serialize_generated_script_benchmark_dataset(dataset, urls=rows) == {
        "id": 7,
        "name": "example articles",
        "description": None,
        "apex_domain": "example.com",
        "source": "operator",
        "metadata": {"sample_set": "articles"},
        "urls": [
            {
                "id": 11,
                "dataset_id": 7,
                "url": "https://example.com/article/1",
                "expected_capture_kind": "get",
                "metadata": {"kind": "article"},
                "created_at": None,
            }
        ],
        "created_at": None,
    }


def test_generated_script_benchmark_dataset_service_returns_dataset_urls_in_order() -> None:
    rows = [
        SimpleNamespace(url="https://example.com/article/1"),
        SimpleNamespace(url="https://example.com/article/2"),
    ]
    query = SimpleNamespace(
        filter=lambda *_args: SimpleNamespace(order_by=lambda *_args: SimpleNamespace(all=lambda: rows))
    )
    db = SimpleNamespace(query=lambda _model: query)

    service = GeneratedScriptBenchmarkDatasetService()

    assert service.get_dataset_urls(db, dataset_id=7) == [
        "https://example.com/article/1",
        "https://example.com/article/2",
    ]
