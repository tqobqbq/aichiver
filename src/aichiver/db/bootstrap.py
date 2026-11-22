"""Seed the rows every fresh schema requires, after the empty-Artifact packfile."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.artifact_identity import artifact_content_key
from aichiver.artifact_locator import EMPTY_ARTIFACT_FILE_ID, EMPTY_ARTIFACT_ID
from aichiver.db.models import Artifact, ArtifactFile, LlmSchedulerState, SiteAiAuthoringPolicy, SiteAiPackage

_GENERATED_ROWS = (
    (ArtifactFile, {"written_bytes": 1}),
    (SiteAiPackage, {}),
)

_REQUIRED_ROWS = (
    (LlmSchedulerState, {"id": 1, "registered_tail": -1, "completed_cursor": -1}),
    (Artifact, {"id": EMPTY_ARTIFACT_ID, "content_key": artifact_content_key(b"")}),
    (SiteAiAuthoringPolicy, {
        "id": 1, "success_weight": 5, "failure_weight": 1,
        "thresholds": [50, 200, 500], "global_notes_auto": True,
    }),
)


def bootstrap_database(db: Session, *, storage: LocalArtifactStorage) -> dict[str, int]:
    """Idempotent: packfile 0 is durable before any row that addresses it commits."""

    storage.ensure_empty_packfile()
    for model, values in _GENERATED_ROWS:
        if db.get(model, 0) is not None:
            continue
        if db.scalar(select(model.id).limit(1)) is not None:
            raise RuntimeError(
                f"Cannot initialize {model.__tablename__}: row 0 is missing from a populated table"
            )
        # nextval survives rollback. Only an empty table may reset its sequence
        # so a failed first bootstrap can retry and still allocate the reserved 0.
        db.execute(select(func.setval(
            func.pg_get_serial_sequence(model.__tablename__, "id"), 0, False,
        )))
        db.execute(insert(model).values(**values))
    for model, values in _REQUIRED_ROWS:
        db.execute(insert(model).values(**values).on_conflict_do_nothing())
    from aichiver.authoring.execution_policy import default_execution_policy
    from aichiver.config import get_settings
    from aichiver.db.models import LlmExecutionPolicy

    settings = get_settings()
    db.execute(insert(LlmExecutionPolicy).values(
        id=1, document=default_execution_policy(
            settings.site_ai_llm, settings.site_ai_turn_timeout_seconds,
        ).model_dump(mode="json"),
    ).on_conflict_do_nothing())
    db.commit()
    return {"default_package_id": 0, "empty_artifact_file_id": 0, "empty_artifact_id": 0}


def bootstrap_complete(db: Session, *, storage: LocalArtifactStorage) -> bool:
    return (
        db.get(ArtifactFile, EMPTY_ARTIFACT_FILE_ID) is not None
        and db.get(Artifact, EMPTY_ARTIFACT_ID) is not None
        and storage.path(EMPTY_ARTIFACT_FILE_ID).exists()
    )


__all__ = ["bootstrap_complete", "bootstrap_database"]
