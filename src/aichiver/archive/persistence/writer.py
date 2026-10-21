"""Transactional writes for capture facts and summaries."""

from __future__ import annotations

from sqlalchemy import Integer, bindparam, case, false, func, literal, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.orm import Session

from aichiver.capture_identity import CAPTURE_DURATION_MAX, CaptureIdParts, pack_capture_id

from .models import _CAPTURE_MODELS, CapturePersistenceError, CaptureWriteIntent


def insert_capture(
    db: Session,
    *,
    seed: CaptureIdParts,
    intent: CaptureWriteIntent,
) -> int:
    """Insert one Capture without waiting for another candidate owner.

    PostgreSQL coordinates candidate ownership and primary-key uniqueness.
    One ``INSERT .. SELECT .. ON CONFLICT .. RETURNING`` attempts each ID;
    contention advances only duration and never carries into slot or time.
    """

    model = _CAPTURE_MODELS[intent.capture_kind]
    values: dict[str, object] = {
        "url_id": intent.url_id,
        "http_status": intent.http_status,
        "content_type_code": intent.content_type_code,
        "final_url_override": intent.final_url_override,
        "error_kind": intent.error_kind,
        "error_message": intent.error_message,
    }
    if intent.capture_kind == "post":
        values.update(
            request_artifact_id=intent.request_artifact_id,
            response_artifact_id=intent.response_artifact_id,
        )
    else:
        values["artifact_id"] = intent.response_artifact_id

    # Negative first keys reserve this two-int32 lock domain. The kind bit
    # lets GET and POST retain independent primary-key allocation.
    kind_bit = 0 if intent.capture_kind == "get" else CAPTURE_DURATION_MAX + 1
    for duration_tick in range(seed.duration_tick, CAPTURE_DURATION_MAX + 1):
        capture_id = pack_capture_id(seed.finished_project_second, seed.generator_slot, duration_tick)
        parameters = {
            name: bindparam(name, value, type_=model.__table__.c[name].type)
            for name, value in {"id": capture_id, **values}.items()
        }
        existing = select(model.id).where(model.id == parameters["id"]).exists()
        # CASE short-circuits the volatile try-lock for visible existing rows;
        # AND permits predicate reordering and can accumulate needless locks.
        owns_candidate = case(
            (existing, false()),
            else_=func.pg_try_advisory_xact_lock(
                literal(-seed.finished_project_second - 1, Integer),
                literal(kind_bit | duration_tick, Integer),
            ),
        )
        statement = (
            postgresql_insert(model)
            .from_select(
                tuple(parameters), select(*parameters.values()).where(owns_candidate),
            )
            .on_conflict_do_nothing(index_elements=[model.id])
            .returning(model.id)
        )
        if db.execute(statement).scalar_one_or_none() is not None:
            return capture_id
    raise CapturePersistenceError("Capture duration field is exhausted")
