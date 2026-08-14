from __future__ import annotations

import json

from sqlalchemy.orm import Session

from webarchiver.db.enums import HumanJudgment, HumanSubjectKind
from webarchiver.db.models import GetCapture, GetUrl, HumanLabel, PostCapture, PostUrl
from webarchiver.time import unix_seconds


LABEL_SPECS: dict[str, dict[str, object]] = {
    "capture_quality": {
        "label": "Capture Quality",
        "subjects": ("get_capture", "post_capture"),
        "vocabulary": ("good", "partial", "bad"),
    },
    "search_relevance": {
        "label": "Search Relevance",
        "subjects": ("get_capture", "post_capture"),
        "vocabulary": ("relevant", "partly_relevant", "irrelevant"),
    },
    "link_importance": {
        "label": "Link Importance",
        "subjects": ("get_url",),
        "vocabulary": ("important", "normal", "unimportant"),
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
        subject_code = HumanSubjectKind(subject_kind)
        judgments = HumanJudgment.for_kind(kind)
        model = _subject_model(subject_code.value)
        labeled = db.query(HumanLabel.subject_id).filter(
            HumanLabel.judgment.in_(judgments),
            HumanLabel.subject_kind == subject_code,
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
            "items": [self._subject(db, subject_kind, row) for row in page],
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
        judgment = next(
            (
                candidate
                for candidate in HumanJudgment.for_kind(kind)
                if candidate.label_wire == label
            ),
            None,
        )
        if judgment is None:
            raise HumanLabelError("invalid human-label judgment")
        row = HumanLabel(
            judgment=judgment,
            subject_kind=HumanSubjectKind(subject_kind),
            subject_id=subject_id,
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
            HumanLabel.judgment.in_(HumanJudgment.for_kind(kind)),
            HumanLabel.subject_kind == HumanSubjectKind(subject_kind),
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
            "kind": row.judgment.kind_wire,
            "subject_kind": row.subject_kind.value,
            "subject_id": row.subject_id,
            "label": row.judgment.label_wire,
            "note": row.note,
            "reviewer": row.reviewer,
            "evidence": row.evidence_json,
            "created_at": unix_seconds(row.created_at),
        }

    @staticmethod
    def _subject(
        db: Session,
        subject_kind: str,
        row: object,
    ) -> dict[str, object]:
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
            url_model = GetUrl if subject_kind == "get_capture" else PostUrl
            url = db.get(url_model, row.url_id)
            return {
                "id": row.id,
                "url": row.final_url_override or (url.original_url if url is not None else None),
                "http_status": row.http_status,
                "finished_at": unix_seconds(row.finished_at),
            }
        raise HumanLabelError("unknown human-label subject kind")


def _subject_model(subject_kind: str):
    return {
        "get_url": GetUrl,
        "get_capture": GetCapture,
        "post_capture": PostCapture,
    }[subject_kind]
human_label_service = HumanLabelService()
