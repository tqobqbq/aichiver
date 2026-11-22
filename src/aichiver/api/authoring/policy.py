from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.authoring.policy import (
    AuthoringPolicy,
    AuthoringPolicyRepository,
)
from aichiver.integer_limits import SIGNED_INT32_MAX

router = APIRouter()


class AuthoringPolicyPayload(BaseModel):
    success_weight: int
    failure_weight: int
    thresholds: list[int]
    global_notes_auto: bool


class AuthoringPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    success_weight: int | None = Field(default=None, ge=1, le=SIGNED_INT32_MAX)
    failure_weight: int | None = Field(default=None, ge=1, le=SIGNED_INT32_MAX)
    thresholds: list[Annotated[int, Field(ge=1, le=SIGNED_INT32_MAX)]] | None = None
    global_notes_auto: bool | None = None

    @field_validator("thresholds")
    @classmethod
    def validate_thresholds(cls, values: list[int]) -> list[int]:
        if any(left >= right for left, right in zip(values, values[1:])):
            raise ValueError("thresholds must be strictly increasing")
        return values

    @field_validator("*", mode="before")
    @classmethod
    def reject_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("policy values must not be null")
        return value


def _payload(policy: AuthoringPolicy) -> dict[str, object]:
    return asdict(policy)


@router.get("/authoring-policy", response_model=AuthoringPolicyPayload)
def get_authoring_policy(db: Session = Depends(db_session)) -> dict[str, object]:
    return _payload(AuthoringPolicyRepository().read(db))


@router.patch("/authoring-policy", response_model=AuthoringPolicyPayload)
def update_authoring_policy(
    payload: AuthoringPolicyUpdate,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    policy = AuthoringPolicyRepository().update(db, **payload.model_dump(exclude_unset=True))
    db.commit()
    return _payload(policy)
