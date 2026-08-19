"""Transactional writes for capture facts and summaries."""

from __future__ import annotations

from sqlalchemy import case, or_, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.orm import Session

from aichiver.capture_identity import (
    CAPTURE_GENERATOR_SLOT,
    CaptureIdParts,
    next_capture_id_parts,
)
from aichiver.db.models import GetUrlState

from .models import (
    _CAPTURE_MODELS,
    CaptureInsertResult,
    CapturePersistenceError,
    CaptureWriteIntent,
    _required_capture_id,
    _required_identifier,
)


def insert_capture(
    db: Session,
    *,
    seed: CaptureIdParts,
    intent: CaptureWriteIntent,
) -> CaptureInsertResult:
    """Insert one Capture, resolving only a primary-key collision.

    PostgreSQL is the sole uniqueness coordinator.  The normal path is one
    ``INSERT .. ON CONFLICT (id) DO NOTHING RETURNING id``; a conflict advances
    only the low 24-bit duration field and never carries into slot or time.
    """

    if not isinstance(db, Session):
        raise TypeError("Capture persistence requires a SQLAlchemy Session")
    if not isinstance(seed, CaptureIdParts):
        raise TypeError("seed must be CaptureIdParts")
    if seed.generator_slot != CAPTURE_GENERATOR_SLOT:
        raise ValueError("production Capture allocation requires generator slot 0")
    if not isinstance(intent, CaptureWriteIntent):
        raise TypeError("intent must be CaptureWriteIntent")

    model = _CAPTURE_MODELS[intent.capture_kind]
    values: dict[str, object] = {
        "url_id": intent.url_id,
        "proxy_endpoint_id": intent.proxy_endpoint_id,
        "http_status": intent.http_status,
        "content_type_code": intent.content_type_code,
        "final_url_override": intent.final_url_override,
    }
    if intent.capture_kind == "post":
        values.update(
            request_artifact_id=intent.request_artifact_id,
            response_artifact_id=intent.response_artifact_id,
        )
    else:
        values["artifact_id"] = intent.response_artifact_id

    candidate = seed
    collisions = 0
    while True:
        capture_id = candidate.capture_id
        statement = (
            postgresql_insert(model)
            .values(id=capture_id, **values)
            .on_conflict_do_nothing(index_elements=[model.id])
            .returning(model.id)
        )
        inserted_id = db.execute(statement).scalar_one_or_none()
        if inserted_id is not None:
            if inserted_id != capture_id:
                raise CapturePersistenceError(
                    "Capture INSERT returned a different identifier"
                )
            return CaptureInsertResult(
                capture_id=capture_id,
                expected_finished_project_second=seed.finished_project_second,
                initial_duration_tick=seed.duration_tick,
                collision_count=collisions,
            )
        candidate = next_capture_id_parts(candidate)
        collisions += 1

def record_get_capture_summary(
    db: Session,
    *,
    url_id: int,
    capture_id: int,
) -> None:
    """Atomically retain the greatest complete GET Capture for one URL.

    HTTP observations are settled independently by the standard fetch hook.
    Updating the row even when its value remains unchanged keeps the normal
    and clock-regressed paths to one round trip while making a missing 1:1
    state row unambiguous.
    """

    if not isinstance(db, Session):
        raise TypeError("GET Capture summary requires a SQLAlchemy Session")
    normalized_url_id = _required_identifier(url_id, "url_id")
    normalized_capture_id = _required_capture_id(capture_id, "capture_id")

    is_newer = or_(
        GetUrlState.last_complete_get_capture_id.is_(None),
        GetUrlState.last_complete_get_capture_id < normalized_capture_id,
    )
    statement = (
        update(GetUrlState)
        .where(GetUrlState.url_id == normalized_url_id)
        .values(
            last_complete_get_capture_id=case(
                (is_newer, normalized_capture_id),
                else_=GetUrlState.last_complete_get_capture_id,
            ),
        )
        .execution_options(synchronize_session=False)
    )
    if db.execute(statement).rowcount != 1:
        raise CapturePersistenceError(
            "GET Capture summary state row is missing or ambiguous: "
            f"url_id={normalized_url_id}"
        )
