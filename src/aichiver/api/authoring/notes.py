from __future__ import annotations

from _thread import LockType
from typing import Annotated, Literal, Protocol

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from aichiver.api.deps import app_resources
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.authoring.global_notes import GlobalNotesConflict, GlobalNotesError, GlobalNotesReview

router = APIRouter()


class GlobalNotesReviewOwner(Protocol):
    pending_global_notes_reviews: dict[tuple[int, str], GlobalNotesReview]
    global_notes_reviews_lock: LockType


def global_notes_review_owner(request: Request) -> GlobalNotesReviewOwner:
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


ReviewOwner = Annotated[GlobalNotesReviewOwner, Depends(global_notes_review_owner)]


@router.get("/global-notes/reviews", response_model=GlobalNotesReviewsPayload)
def list_global_notes_reviews(owner: ReviewOwner) -> dict[str, object]:
    with owner.global_notes_reviews_lock:
        return {
            "items": [
                {"job_id": job_id, "turn_id": turn_id, "diff": review.diff,
                 "conflicted": review.conflicted, "revision": review.revision}
                for (
                    job_id,
                    turn_id,
                ), review in owner.pending_global_notes_reviews.items()
            ],
        }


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
    owner: GlobalNotesReviewOwner,
    identity: GlobalNotesReviewDecision,
    *,
    approve: bool,
) -> dict[str, object]:
    key = (identity.job_id, identity.turn_id)
    with owner.global_notes_reviews_lock:
        review = owner.pending_global_notes_reviews.get(key)
        if review is None:
            raise HTTPException(
                status_code=404, detail="Pending global notes review not found"
            )
        if identity.expected_revision != review.revision:
            raise HTTPException(status_code=409, detail="Global notes review changed; refresh the diff before deciding")
        try:
            changed = review.approve() if approve else False
            if not approve:
                review.reject()
        except GlobalNotesConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except GlobalNotesError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        del owner.pending_global_notes_reviews[key]
        return {
            **identity.model_dump(exclude={"expected_revision"}),
            "decision": "approved" if approve else "rejected",
            "changed": changed,
        }
