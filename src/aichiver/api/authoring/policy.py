from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.authoring.policy import (
    AuthoringPolicy,
    AuthoringPolicyRepository,
    format_thresholds,
    parse_thresholds,
)
from aichiver.integer_limits import SIGNED_INT32_MAX

router = APIRouter()


class AuthoringPolicyPayload(BaseModel):
    success_weight: int
    failure_weight: int
    thresholds: str
    global_notes_auto: bool


class AuthoringPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    success_weight: int | None = Field(default=None, ge=1, le=SIGNED_INT32_MAX)
    failure_weight: int | None = Field(default=None, ge=1, le=SIGNED_INT32_MAX)
    thresholds: str | None = None
    global_notes_auto: bool | None = None

    @field_validator("*", mode="before")
    @classmethod
    def reject_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("policy values must not be null")
        return value


def _payload(policy: AuthoringPolicy) -> dict[str, object]:
    return {**asdict(policy), "thresholds": format_thresholds(policy.thresholds)}


@router.get("/authoring-policy", response_model=AuthoringPolicyPayload)
def get_authoring_policy(db: Session = Depends(db_session)) -> dict[str, object]:
    return _payload(AuthoringPolicyRepository().read(db))


@router.patch("/authoring-policy", response_model=AuthoringPolicyPayload)
def update_authoring_policy(
    payload: AuthoringPolicyUpdate,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    updates = payload.model_dump(exclude_unset=True)
    if payload.thresholds is not None:
        try:
            thresholds = parse_thresholds(payload.thresholds)
            if any(value <= 0 for value in thresholds):
                raise ValueError("thresholds must be positive integers")
            if any(left >= right for left, right in zip(thresholds, thresholds[1:])):
                raise ValueError("thresholds must be strictly increasing")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        updates["thresholds"] = thresholds
    policy = AuthoringPolicyRepository().update(db, **updates)
    db.commit()
    return _payload(policy)
