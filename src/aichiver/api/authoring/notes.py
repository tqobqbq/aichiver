from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from aichiver.api.deps import app_resources
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.authoring.global_notes import GlobalNotesConflict, GlobalNotesError, GlobalNotesReviewStale
from aichiver.authoring.service import AuthoringService

router = APIRouter()


def global_notes_review_owner(request: Request) -> AuthoringService:
    """Review remains available independently of generation readiness or job state."""

    return app_resources(request).authoring


class GlobalNotesReviewIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    job_id: int = Field(ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX)
    turn_id: str = Field(min_length=1)


class GlobalNotesReviewPayload(GlobalNotesReviewIdentity):
    diff: str
    conflicted: bool
    revision: int


class GlobalNotesReviewDecision(GlobalNotesReviewIdentity):
    expected_revision: int = Field(ge=0)


class GlobalNotesReviewsPayload(BaseModel):
    items: list[GlobalNotesReviewPayload]


class GlobalNotesDecisionPayload(GlobalNotesReviewIdentity):
    decision: Literal["approved", "rejected"]
    changed: bool


ReviewOwner = Annotated[AuthoringService, Depends(global_notes_review_owner)]


@router.get("/global-notes/reviews", response_model=GlobalNotesReviewsPayload)
def list_global_notes_reviews(owner: ReviewOwner) -> dict[str, object]:
    return {"items": owner.global_notes_reviews()}


@router.post("/global-notes/reviews/approve", response_model=GlobalNotesDecisionPayload)
def approve_global_notes_review(
    payload: GlobalNotesReviewDecision,
    owner: ReviewOwner,
) -> dict[str, object]:
    return _decide_review(owner, payload, approve=True)


@router.post("/global-notes/reviews/reject", response_model=GlobalNotesDecisionPayload)
def reject_global_notes_review(
    payload: GlobalNotesReviewDecision,
    owner: ReviewOwner,
) -> dict[str, object]:
    return _decide_review(owner, payload, approve=False)


def _decide_review(
    owner: AuthoringService,
    identity: GlobalNotesReviewDecision,
    *,
    approve: bool,
) -> dict[str, object]:
    try:
        changed = owner.decide_global_notes_review(
            identity.job_id, identity.turn_id, identity.expected_revision, approve=approve,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Pending global notes review not found") from exc
    except (GlobalNotesReviewStale, GlobalNotesConflict) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GlobalNotesError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        **identity.model_dump(exclude={"expected_revision"}),
        "decision": "approved" if approve else "rejected",
        "changed": changed,
    }
