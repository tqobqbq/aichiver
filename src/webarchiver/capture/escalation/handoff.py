"""Human-in-the-loop handoff queue.

When the ladder can't clear a challenge automatically it *parks* the URL here.
The companion browser extension claims the oldest entry, a person solves it in a
real browser, and the resulting cookies are *submitted* back — which merges them
into the per-apex session and flips the URL's frontier state back to ``retry`` so
the crawl resumes.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from webarchiver.capture.escalation.session import ApexSessionStore
from webarchiver.db.models import PendingHumanChallenge, TopicFrontierState
from webarchiver.storage.shared import get_or_create_url

_OPEN_STATUSES = ("pending", "claimed")


def park_challenge(
    db: Session,
    *,
    url: str,
    apex_domain_id: int,
    challenge_kind: str,
    final_url: str | None = None,
    detail: dict | None = None,
    now: datetime | None = None,
) -> PendingHumanChallenge:
    """Queue a challenge for a human. Idempotent per URL: an already-open entry
    is returned rather than duplicated."""

    url_row = get_or_create_url(db, url)
    existing = (
        db.query(PendingHumanChallenge)
        .filter(PendingHumanChallenge.url_id == url_row.id, PendingHumanChallenge.status.in_(_OPEN_STATUSES))
        .order_by(PendingHumanChallenge.id.desc())
        .first()
    )
    if existing is not None:
        return existing
    row = PendingHumanChallenge(
        url_id=url_row.id,
        apex_domain_id=apex_domain_id,
        challenge_kind=challenge_kind,
        status="pending",
        final_url=final_url or url,
        detail_json=detail,
    )
    db.add(row)
    db.flush()
    return row


def claim_next(db: Session, *, ttl_seconds: float, now: datetime | None = None) -> PendingHumanChallenge | None:
    """Claim the oldest pending (or claim-expired) challenge for the extension."""

    now = now or datetime.now(UTC)
    row = (
        db.query(PendingHumanChallenge)
        .filter(
            (PendingHumanChallenge.status == "pending")
            | ((PendingHumanChallenge.status == "claimed") & (PendingHumanChallenge.expires_at < now))
        )
        .order_by(PendingHumanChallenge.created_at.asc(), PendingHumanChallenge.id.asc())
        .with_for_update(skip_locked=True)
        .first()
    )
    if row is None:
        return None
    row.status = "claimed"
    row.claim_token = secrets.token_urlsafe(24)
    row.claimed_at = now
    row.expires_at = now + timedelta(seconds=ttl_seconds)
    db.flush()
    return row


def submit_solution(
    db: Session,
    *,
    challenge_id: int,
    claim_token: str,
    cookies: list[dict],
    final_url: str | None = None,
    user_agent: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Accept solved cookies from the extension, persist them to the apex
    session, and re-queue the URL so the crawl resumes."""

    now = now or datetime.now(UTC)
    row = db.query(PendingHumanChallenge).filter(PendingHumanChallenge.id == challenge_id).one_or_none()
    if row is None:
        return {"status": "not_found"}
    if row.status == "solved":
        return {"status": "already_solved"}
    if not row.claim_token or not secrets.compare_digest(row.claim_token, claim_token):
        return {"status": "invalid_token"}

    store = ApexSessionStore(db)
    state = store.load(row.apex_domain_id)
    state.merge_cookie_list(cookies)
    state.auth_state = "logged_in" if row.challenge_kind == "login" else state.auth_state
    if user_agent:
        # Pin the solver's UA so the replayed cookies (e.g. cf_clearance) stay valid.
        state.user_agent = user_agent
    state.flags.pop("behind_cloudflare", None)
    state.flags.pop("requires_login", None)
    store.save(state)

    row.status = "solved"
    row.solved_at = now
    if final_url:
        row.final_url = final_url
    resumed = _requeue_url(db, row.url_id)
    db.flush()
    return {"status": "solved", "resumed": resumed, "url_id": row.url_id, "apex_domain_id": row.apex_domain_id}


def list_pending(db: Session, *, limit: int = 50) -> list[dict]:
    rows = (
        db.query(PendingHumanChallenge)
        .filter(PendingHumanChallenge.status.in_(_OPEN_STATUSES))
        .order_by(PendingHumanChallenge.created_at.asc())
        .limit(max(1, min(limit, 200)))
        .all()
    )
    return [
        {
            "id": row.id,
            "url_id": row.url_id,
            "apex_domain_id": row.apex_domain_id,
            "challenge_kind": row.challenge_kind,
            "status": row.status,
            "final_url": row.final_url,
            "claimed_at": row.claimed_at.isoformat() if row.claimed_at else None,
        }
        for row in rows
    ]


def _requeue_url(db: Session, url_id: int) -> bool:
    state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == url_id).one_or_none()
    if state is None:
        return False
    state.crawl_status = "retry"
    state.suppression_reason = None
    return True
