"""Human-handoff API for the companion browser extension.

Bearer-token authenticated (``human_handoff_token``). The extension polls
``/next`` to claim a parked challenge, opens it for a person to solve, then
posts the resulting cookies to ``/{id}/cookies`` to resume the crawl.
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, Response
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.failures import raise_http_failure
from webarchiver.capture.escalation import handoff
from webarchiver.settings import get_settings

router = APIRouter(prefix="/api/handoff", tags=["handoff"])


def require_handoff_token(authorization: str | None = Header(default=None)) -> None:
    token = (get_settings().human_handoff_token or "").strip()
    if not token:
        raise_http_failure(404, error_kind="configuration_error", reason="handoff_not_configured", next_action="configure_handoff")
    provided = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else ""
    if not provided or not hmac.compare_digest(provided, token):
        raise_http_failure(403, error_kind="auth_error", reason="invalid_handoff_token", next_action="submit_valid_token")


@router.get("/next")
def next_challenge(_: None = Depends(require_handoff_token), db: Session = Depends(db_session)):
    challenge = handoff.claim_next(db, ttl_seconds=get_settings().human_handoff_claim_ttl_seconds)
    if challenge is None:
        db.commit()
        return Response(status_code=204)
    payload = {
        "challenge_id": challenge.id,
        "url": challenge.final_url,
        "final_url": challenge.final_url,
        "challenge_kind": challenge.challenge_kind,
        "claim_token": challenge.claim_token,
    }
    db.commit()
    return payload


@router.post("/{challenge_id}/cookies")
def submit_cookies(challenge_id: int, payload: dict, _: None = Depends(require_handoff_token), db: Session = Depends(db_session)) -> dict:
    cookies = payload.get("cookies")
    if not isinstance(cookies, list):
        raise_http_failure(400, error_kind="validation_error", reason="invalid_cookies_payload", next_action="fix_request")
    result = handoff.submit_solution(
        db,
        challenge_id=challenge_id,
        claim_token=str(payload.get("claim_token") or ""),
        cookies=cookies,
        final_url=payload.get("final_url"),
        user_agent=payload.get("user_agent"),
    )
    status = result.get("status")
    if status == "not_found":
        raise_http_failure(404, error_kind="not_found", reason="challenge_not_found", next_action="claim_handoff")
    if status == "invalid_token":
        raise_http_failure(403, error_kind="auth_error", reason="invalid_claim_token", next_action="claim_handoff")
    if status == "expired_token":
        raise_http_failure(403, error_kind="auth_error", reason="expired_claim_token", next_action="claim_handoff")
    db.commit()
    return result


@router.get("/pending")
def pending(_: None = Depends(require_handoff_token), db: Session = Depends(db_session)) -> dict:
    return {"items": handoff.list_pending(db)}
