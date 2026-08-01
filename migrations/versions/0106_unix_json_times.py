"""Normalize platform-owned JSON timestamps to Unix seconds.

Revision ID: 0106_unix_json_times
Revises: 0105_direct_capture_replay
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.orm import Session

from webarchiver.db.models import (
    ApexDomain,
    SiteAiPackage,
    SiteAiRecordView,
    TopicTermCandidate,
)


revision = "0106_unix_json_times"
down_revision = "0105_direct_capture_replay"
branch_labels = None
depends_on = None

_REQUIRED_TABLES = frozenset(
    {
        "apex_domains",
        "site_ai_packages",
        "site_ai_record_views",
        "topic_term_candidates",
    }
)


def upgrade() -> None:
    bind = op.get_bind()
    missing = _REQUIRED_TABLES - set(sa.inspect(bind).get_table_names())
    if missing:
        raise RuntimeError(
            "0106 cannot normalize JSON timestamps; missing tables: "
            f"{sorted(missing)}"
        )
    with Session(
        bind=bind,
        join_transaction_mode="rollback_only",
        expire_on_commit=False,
    ) as db:
        _rewrite_column(
            db,
            SiteAiPackage,
            "failure_summary_json",
            _failure_summary,
        )
        _rewrite_column(
            db,
            SiteAiPackage,
            "review_checkpoint_json",
            _review_checkpoint,
        )
        _rewrite_column(db, SiteAiRecordView, "record_json", _record)
        _rewrite_column(db, ApexDomain, "notes_json", _apex_notes)
        _rewrite_column(
            db,
            TopicTermCandidate,
            "evidence_json",
            _term_evidence,
        )
        db.flush()


def downgrade() -> None:
    raise RuntimeError(
        "0106 is irreversible: Unix-second normalization discards the original "
        "ISO offset spelling and subsecond precision"
    )


def _rewrite_column(
    db: Session,
    model: type,
    name: str,
    transform: Callable[[dict[str, object]], bool],
) -> None:
    for row in db.query(model).yield_per(500):
        value = getattr(row, name)
        if not isinstance(value, dict):
            continue
        rewritten = deepcopy(value)
        if transform(rewritten):
            setattr(row, name, rewritten)


def _failure_summary(payload: dict[str, object]) -> bool:
    return _replace_time(payload, "created_at")


def _review_checkpoint(payload: dict[str, object]) -> bool:
    changed = _replace_time(payload, "created_at")
    summary = payload.get("llm_review_summary")
    if not isinstance(summary, dict):
        return changed
    checkpoint = summary.get("checkpoint")
    if isinstance(checkpoint, dict):
        changed = _replace_time(checkpoint, "created_at") or changed
    failure = summary.get("failure_summary")
    if isinstance(failure, dict):
        changed = _replace_time(failure, "created_at") or changed
    records = summary.get("recent_records")
    if isinstance(records, list):
        for record in records:
            if not isinstance(record, dict):
                continue
            fields = record.get("fields")
            if isinstance(fields, dict):
                changed = _replace_time(fields, "crawl_time") or changed
    return changed


def _record(payload: dict[str, object]) -> bool:
    return _replace_time(payload, "crawl_time")


def _apex_notes(payload: dict[str, object]) -> bool:
    changed = False
    state = payload.get("site_ai_generation")
    if isinstance(state, dict):
        changed = _replace_time(state, "started_at") or changed
        changed = _replace_time(state, "finished_at") or changed
    lease = payload.get("site_ai_generation_lease")
    if isinstance(lease, dict):
        changed = _replace_time(lease, "started_at") or changed
        changed = _replace_time(lease, "expires_at") or changed
    return changed


def _term_evidence(payload: dict[str, object]) -> bool:
    changed = False
    last_review = payload.get("last_review")
    if isinstance(last_review, dict):
        changed = _replace_time(last_review, "reviewed_at") or changed
    reviews = payload.get("reviews")
    if isinstance(reviews, list):
        for review in reviews:
            if isinstance(review, dict):
                changed = _replace_time(review, "reviewed_at") or changed
    return changed


def _replace_time(payload: dict[str, object], key: str) -> bool:
    normalized = _parse_unix_second(payload.get(key))
    if normalized is None:
        return False
    payload[key] = normalized
    return True


def _parse_unix_second(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(
            text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        )
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    delta = parsed.astimezone(UTC) - datetime(1970, 1, 1, tzinfo=UTC)
    return delta.days * 86_400 + delta.seconds
