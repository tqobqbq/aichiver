from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from webarchiver.db.models import GeneratedScriptBenchmarkDataset, GeneratedScriptBenchmarkUrl


def record_generated_script_benchmark_dataset(
    db: Session,
    *,
    name: str,
    urls: list[str | dict[str, Any]],
    description: str | None = None,
    apex_domain: str | None = None,
    source: str = "manual",
    metadata: dict | None = None,
) -> GeneratedScriptBenchmarkDataset:
    dataset = GeneratedScriptBenchmarkDataset(
        name=name,
        description=description,
        apex_domain=apex_domain,
        source=source,
        metadata_json=metadata,
    )
    db.add(dataset)
    db.flush()
    for item in urls:
        db.add(_benchmark_url_row(dataset_id=dataset.id, item=item))
    db.flush()
    return dataset


def serialize_generated_script_benchmark_dataset(
    dataset: GeneratedScriptBenchmarkDataset,
    *,
    urls: list[GeneratedScriptBenchmarkUrl] | None = None,
) -> dict[str, object]:
    return {
        "id": dataset.id,
        "name": dataset.name,
        "description": dataset.description,
        "apex_domain": dataset.apex_domain,
        "source": dataset.source,
        "metadata": dataset.metadata_json,
        "urls": [serialize_generated_script_benchmark_url(row) for row in urls or []],
        "created_at": dataset.created_at.isoformat() if getattr(dataset, "created_at", None) else None,
    }


def serialize_generated_script_benchmark_url(row: GeneratedScriptBenchmarkUrl) -> dict[str, object]:
    return {
        "id": row.id,
        "dataset_id": row.dataset_id,
        "url": row.url,
        "expected_capture_kind": row.expected_capture_kind,
        "metadata": row.metadata_json,
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
    }


class GeneratedScriptBenchmarkDatasetService:
    def create_dataset(
        self,
        db: Session,
        *,
        name: str,
        urls: list[str | dict[str, Any]],
        description: str | None = None,
        apex_domain: str | None = None,
        source: str = "manual",
        metadata: dict | None = None,
    ) -> dict[str, object]:
        dataset = record_generated_script_benchmark_dataset(
            db,
            name=name,
            urls=urls,
            description=description,
            apex_domain=apex_domain,
            source=source,
            metadata=metadata,
        )
        url_rows = (
            db.query(GeneratedScriptBenchmarkUrl)
            .filter(GeneratedScriptBenchmarkUrl.dataset_id == dataset.id)
            .order_by(GeneratedScriptBenchmarkUrl.id)
            .all()
        )
        return serialize_generated_script_benchmark_dataset(dataset, urls=url_rows)

    def get_dataset_urls(self, db: Session, *, dataset_id: int) -> list[str]:
        rows = (
            db.query(GeneratedScriptBenchmarkUrl)
            .filter(GeneratedScriptBenchmarkUrl.dataset_id == dataset_id)
            .order_by(GeneratedScriptBenchmarkUrl.id)
            .all()
        )
        return [row.url for row in rows]


def _benchmark_url_row(*, dataset_id: int, item: str | dict[str, Any]) -> GeneratedScriptBenchmarkUrl:
    if isinstance(item, dict):
        url = str(item.get("url") or "").strip()
        expected_capture_kind = item.get("expected_capture_kind")
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else item.get("metadata_json")
    else:
        url = str(item).strip()
        expected_capture_kind = None
        metadata = None
    return GeneratedScriptBenchmarkUrl(
        dataset_id=dataset_id,
        url=url,
        expected_capture_kind=str(expected_capture_kind).strip() if expected_capture_kind else None,
        metadata_json=metadata if isinstance(metadata, dict) else None,
    )
