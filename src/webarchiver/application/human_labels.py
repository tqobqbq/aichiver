from __future__ import annotations

import json

from sqlalchemy.orm import Session

from webarchiver.db.enums import HumanLabelKind
from webarchiver.db.models import GetCapture, GetUrl, HumanLabel, PostCapture, SiteAiRecordView
from webarchiver.time import unix_seconds


LABEL_SPECS: dict[str, dict[str, object]] = {
    HumanLabelKind.CAPTURE_QUALITY.value: {
        "label": "Capture Quality",
        "subjects": ("get_capture", "post_capture"),
        "vocabulary": ("good", "partial", "bad"),
    },
    HumanLabelKind.SEARCH_RELEVANCE.value: {
        "label": "Search Relevance",
        "subjects": ("get_capture", "post_capture"),
        "vocabulary": ("relevant", "partly_relevant", "irrelevant"),
    },
    HumanLabelKind.LINK_IMPORTANCE.value: {
        "label": "Link Importance",
        "subjects": ("get_url",),
        "vocabulary": ("important", "normal", "unimportant"),
    },
    HumanLabelKind.EXTRACTION_QUALITY.value: {
        "label": "Extraction Quality",
        "subjects": ("site_ai_record_view",),
        "vocabulary": ("good", "partial", "bad"),
    },
}


class HumanLabelError(ValueError):
    pass


class HumanLabelService:
    def specs(self) -> dict[str, object]:
        return {
            "items": [
                {"kind": kind, **spec, "subjects": list(spec["subjects"]), "vocabulary": list(spec["vocabulary"])}
                for kind, spec in LABEL_SPECS.items()
            ]
        }

    def queue(
        self,
        db: Session,
        *,
        kind: str,
        subject_kind: str,
        after_id: int | None,
        limit: int,
    ) -> dict[str, object]:
        spec = self._spec(kind, subject_kind)
        model = _subject_model(subject_kind)
        labeled = db.query(HumanLabel.subject_id).filter(
            HumanLabel.kind == HumanLabelKind(kind),
            HumanLabel.subject_kind == subject_kind,
        )
        query = db.query(model).filter(~model.id.in_(labeled))
        if hasattr(model, "is_deleted"):
            query = query.filter(model.is_deleted.is_(False))
        if after_id is not None:
            query = query.filter(model.id > after_id)
        rows = query.order_by(model.id.asc()).limit(limit + 1).all()
        page = rows[:limit]
        return {
            "kind": kind,
            "subject_kind": subject_kind,
            "vocabulary": list(spec["vocabulary"]),
            "items": [self._subject(subject_kind, row) for row in page],
            "has_more": len(rows) > limit,
            "next_cursor": page[-1].id if len(rows) > limit and page else None,
        }

    def append(
        self,
        db: Session,
        *,
        kind: str,
        subject_kind: str,
        subject_id: int,
        label: str,
        note: str | None,
        reviewer: str | None,
        evidence: dict[str, object] | None,
    ) -> dict[str, object]:
        spec = self._spec(kind, subject_kind)
        if label not in spec["vocabulary"]:
            raise HumanLabelError(f"label must be one of: {', '.join(spec['vocabulary'])}")
        subject = db.get(_subject_model(subject_kind), subject_id)
        if subject is None or bool(getattr(subject, "is_deleted", False)):
            raise LookupError("label subject not found")
        if evidence is not None:
            encoded = json.dumps(evidence, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(encoded) > 64_000:
                raise HumanLabelError("evidence exceeds 64000 bytes")
        row = HumanLabel(
            kind=HumanLabelKind(kind),
            subject_kind=subject_kind,
            subject_id=subject_id,
            label=label,
            note=(note or "")[:4000] or None,
            reviewer=(reviewer or "operator")[:120],
            evidence_json=evidence,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return self._label(row)

    def history(
        self,
        db: Session,
        *,
        kind: str,
        subject_kind: str,
        subject_id: int,
        before_id: int | None,
        limit: int,
    ) -> dict[str, object]:
        self._spec(kind, subject_kind)
        if db.get(_subject_model(subject_kind), subject_id) is None:
            raise LookupError("label subject not found")
        query = db.query(HumanLabel).filter(
            HumanLabel.kind == HumanLabelKind(kind),
            HumanLabel.subject_kind == subject_kind,
            HumanLabel.subject_id == subject_id,
        )
        latest_row = query.order_by(HumanLabel.id.desc()).first()
        if before_id is not None:
            query = query.filter(HumanLabel.id < before_id)
        rows = query.order_by(HumanLabel.id.desc()).limit(limit + 1).all()
        page = rows[:limit]
        return {
            "items": [self._label(row) for row in page],
            "latest": self._label(latest_row) if latest_row is not None else None,
            "has_more": len(rows) > limit,
            "next_cursor": page[-1].id if len(rows) > limit and page else None,
        }

    @staticmethod
    def _spec(kind: str, subject_kind: str) -> dict[str, object]:
        spec = LABEL_SPECS.get(kind)
        if spec is None:
            raise HumanLabelError("unknown human label kind")
        if subject_kind not in spec["subjects"]:
            raise HumanLabelError("subject kind is not valid for this label kind")
        return spec

    @staticmethod
    def _label(row: HumanLabel) -> dict[str, object]:
        return {
            "id": row.id,
            "kind": row.kind.value,
            "subject_kind": row.subject_kind,
            "subject_id": row.subject_id,
            "label": row.label,
            "note": row.note,
            "reviewer": row.reviewer,
            "evidence": row.evidence_json,
            "created_at": unix_seconds(row.created_at),
        }

    @staticmethod
    def _subject(subject_kind: str, row: object) -> dict[str, object]:
        if subject_kind == "get_url":
            return {
                "id": row.id,
                "url": row.original_url,
                "priority_score": row.score,
                "topic_score": row.topic_score,
                "uncertainty_score": row.uncertainty,
                "last_http_status": row.last_http_status,
            }
        if subject_kind in {"get_capture", "post_capture"}:
            return {
                "id": row.id,
                "url": row.final_url,
                "http_status": row.http_status,
                "status": row.status.value,
                "script_id": row.script_id,
                "finished_at": unix_seconds(row.finished_at),
                "artifact_available": (
                    row.artifact_id is not None
                    if subject_kind == "get_capture"
                    else row.response_artifact_id is not None
                ),
            }
        record_preview = json.dumps(row.record_json, ensure_ascii=False, default=str)
        return {
            "id": row.id,
            "url": row.source_url,
            "record_type": row.record_type,
            "record_key": row.record_key,
            "stage": row.stage,
            "script_id": row.script_id,
            "record_preview": record_preview[:4000],
        }


def _subject_model(subject_kind: str):
    return {
        "get_url": GetUrl,
        "get_capture": GetCapture,
        "post_capture": PostCapture,
        "site_ai_record_view": SiteAiRecordView,
    }[subject_kind]
human_label_service = HumanLabelService()
