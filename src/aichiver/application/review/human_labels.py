"""Cross-domain human label review service."""

from __future__ import annotations

import json

from sqlalchemy.orm import Session, load_only

from aichiver.capture_identity import capture_id_wire
from aichiver.db.enums import HumanJudgment, HumanSubjectKind
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetCapture,
    GetUrl,
    GetUrlState,
    HumanLabel,
    PostCapture,
)
from aichiver.replay.capture_lookup import (
    ReplayGraphError,
    ReplaySelection,
    capture_selection,
    capture_selections,
    validate_capture_id,
)
from aichiver.time import unix_seconds
from aichiver.url_identity import reconstruct_persisted_url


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
        if after_id is not None and subject_code != HumanSubjectKind.GET_URL:
            try:
                validate_capture_id(after_id)
            except (TypeError, ValueError, OverflowError) as exc:
                raise HumanLabelError("Capture after_id is invalid") from exc
        labeled = db.query(HumanLabel.subject_id).filter(
            HumanLabel.judgment.in_(judgments),
            HumanLabel.subject_kind == subject_code,
        )
        if subject_code == HumanSubjectKind.GET_URL:
            query = _subject_query(db).filter(~model.id.in_(labeled))
            if after_id is not None:
                query = query.filter(model.id > after_id)
            candidates = query.order_by(model.id.asc()).limit(limit + 1).all()
            page = candidates[:limit]
            items = [self._subject(subject_kind, row) for row in page]
            next_subject_id = int(page[-1][0].id) if page else None
        else:
            query = (
                db.query(model)
                .options(load_only(model.id))
                .filter(~model.id.in_(labeled))
            )
            if after_id is not None:
                query = query.filter(model.id > after_id)
            candidates = query.order_by(model.id.asc()).limit(limit + 1).all()
            capture_ids = [int(row.id) for row in candidates]
            try:
                selections = capture_selections(
                    db,
                    capture_kind=_capture_kind(subject_code),
                    capture_ids=capture_ids,
                )
            except (TypeError, ValueError, OverflowError) as exc:
                raise ReplayGraphError(
                    "human-label Capture candidate identity is invalid"
                ) from exc
            page = selections[:limit]
            items = [self._subject(subject_kind, selection) for selection in page]
            next_subject_id = int(page[-1].capture.id) if page else None
        return {
            "kind": kind,
            "subject_kind": subject_kind,
            "vocabulary": list(spec["vocabulary"]),
            "items": items,
            "has_more": len(candidates) > limit,
            "next_cursor": (
                _subject_id_wire(subject_code, next_subject_id)
                if len(candidates) > limit and next_subject_id is not None
                else None
            ),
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
        _require_subject(db, subject_kind=subject_kind, subject_id=subject_id)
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
        _require_subject(db, subject_kind=subject_kind, subject_id=subject_id)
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
            "subject_id": _subject_id_wire(row.subject_kind, int(row.subject_id)),
            "label": row.judgment.label_wire,
            "note": row.note,
            "reviewer": row.reviewer,
            "evidence": row.evidence_json,
            "created_at": unix_seconds(row.created_at),
        }

    @staticmethod
    def _subject(
        subject_kind: str,
        row: tuple[object, object, object, object] | ReplaySelection,
    ) -> dict[str, object]:
        if subject_kind == "get_url":
            if isinstance(row, ReplaySelection):
                raise HumanLabelError("GET URL subject has an invalid shape")
            url, state, full_domain, apex = row
            if state is None:
                raise HumanLabelError("GET URL scheduling state is missing")
            return {
                "id": url.id,
                "url": _original_url(url, full_domain, apex),
                "priority_score": state.score,
                "topic_score": state.topic_score,
                "uncertainty_score": state.uncertainty,
                "last_http_status": state.last_http_status,
            }
        if subject_kind in {"get_capture", "post_capture"}:
            if not isinstance(row, ReplaySelection) or row.kind != _capture_kind(
                HumanSubjectKind(subject_kind)
            ):
                raise HumanLabelError("Capture subject has an invalid shape")
            capture = row.capture
            return {
                "id": capture_id_wire(int(capture.id)),
                "url": capture.final_url_override or row.original_url,
                "http_status": capture.http_status,
                "finished_at": row.capture_second,
            }
        raise HumanLabelError("unknown human-label subject kind")


def _subject_model(subject_kind: str):
    return {
        "get_url": GetUrl,
        "get_capture": GetCapture,
        "post_capture": PostCapture,
    }[subject_kind]


def _subject_query(db: Session):
    return (
        db.query(GetUrl, GetUrlState, FullDomain, ApexDomain)
        .outerjoin(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
    )


def _capture_kind(subject_kind: HumanSubjectKind) -> str:
    if subject_kind == HumanSubjectKind.GET_CAPTURE:
        return "get"
    if subject_kind == HumanSubjectKind.POST_CAPTURE:
        return "post"
    raise HumanLabelError("subject is not a Capture")


def _require_subject(
    db: Session,
    *,
    subject_kind: str,
    subject_id: int,
) -> None:
    if subject_kind not in {"get_capture", "post_capture"}:
        if db.get(_subject_model(subject_kind), subject_id) is None:
            raise LookupError("label subject not found")
        return
    try:
        selection = capture_selection(
            db,
            capture_kind=_capture_kind(HumanSubjectKind(subject_kind)),
            capture_id=subject_id,
        )
    except ReplayGraphError:
        raise
    except (TypeError, ValueError, OverflowError) as exc:
        raise HumanLabelError("Capture subject_id is invalid") from exc
    if selection is None:
        raise LookupError("label subject not found")


def _original_url(url: object, full_domain: object, apex: object) -> str:
    return reconstruct_persisted_url(
        apex_hostname=str(apex.apex_hostname),
        subdomain=full_domain.subdomain,
        is_https=bool(url.is_https),
        path=str(url.path),
    )


human_label_service = HumanLabelService()


def _subject_id_wire(subject_kind: HumanSubjectKind, subject_id: int) -> int | str:
    if subject_kind in {
        HumanSubjectKind.GET_CAPTURE,
        HumanSubjectKind.POST_CAPTURE,
    }:
        return capture_id_wire(subject_id)
    return subject_id
