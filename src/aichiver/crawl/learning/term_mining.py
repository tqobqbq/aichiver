"""Transaction-bound term statistics with no captured-document history.

New text advances one effective-grapheme clock. Term counts decay lazily;
an indexed expiry removes cold unreviewed entries even if they never recur.
Entry-time exposure baselines make a deleted/reintroduced term start afresh.
Review reads join terms and the global clock in one PostgreSQL snapshot.
"""

from __future__ import annotations

from aichiver.time import unix_seconds

import heapq
import math
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field, replace
from itertools import islice
from typing import Literal

from sqlalchemy import case, delete, event, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, SessionTransaction

from aichiver.db.enums import TopicPageLabel
from aichiver.db.models import TopicPageLabelRecord, TopicTermCandidate, TopicTermMiningState
from aichiver.extract.document_text import mining_readable_text
from aichiver.extract.primitives.lexical import any_terms_match
from aichiver.integer_limits import SIGNED_INT64_MAX
from aichiver.keyword_matcher import MAX_MATCHER_TERMS, KeywordMatcherSnapshot
from aichiver.learning.topic.page_scorer import score_topic_text
from aichiver.learning.topic.term_mining import (
    TermEvidence,
    TermMiningParameters,
    decay_factor,
    exposure_increment,
    score_term,
    term_lifetime_units,
)
from aichiver.learning.topic.term_tokens import TokenizationParameters, TokenizedText, tokenize_text


_STATISTICS_VERSION = "unicode-term-stream-v1"
_BLOCK_UNITS = 4096
_SQL_BATCH_SIZE = 1000
_PENDING_INFO_KEY = "aichiver_pending_term_statistics"
_STATE_ID = 1
TermBucket = Literal["positive", "background"]


@dataclass(frozen=True, slots=True)
class _TermBlock:
    units: int
    bucket: TermBucket
    weights: dict[str, float]


@dataclass(slots=True)
class _PendingTerms:
    parameters: TermMiningParameters
    contract: dict[str, object]
    frames: dict[SessionTransaction, list[_TermBlock]] = field(default_factory=dict)
    preparing: set[SessionTransaction] = field(default_factory=set)
    phase: Literal["collecting", "applying", "applied", "failed"] = "collecting"


def observe_capture_terms(
    db: Session,
    *,
    url_id: int,
    body: bytes,
    content_type: str,
    status_code: int,
    vocabulary: Callable[[], KeywordMatcherSnapshot | None],
) -> None:
    """Stage one new GET inside CaptureWriter's existing savepoint.

    The URL label is the authority available at capture time, not a label bound
    to these bytes. Later labeling does not resubmit or retract this input.
    Rule classification is weak evidence and never reads mutable URL scores.
    ``vocabulary`` returns the published topic vocabulary; without one there
    is no topic to classify against, so the text is not counted.
    """

    text = mining_readable_text(body, content_type, status_code)
    if not text:
        return
    matcher = vocabulary()
    if matcher is None:
        return
    label = db.scalar(
        select(TopicPageLabelRecord)
        .where(TopicPageLabelRecord.url_id == url_id)
        .order_by(
            TopicPageLabelRecord.source.desc(),
            TopicPageLabelRecord.created_at.desc(),
            TopicPageLabelRecord.id.desc(),
        )
        .limit(1)
    )
    bucket = _text_bucket(text, matcher, None if label is None else label.label)
    if bucket is not None:
        observe_terms(db, text, bucket=bucket, tracked_terms=_vocabulary_terms(matcher))


def observe_terms(
    db: Session,
    text: str,
    *,
    bucket: TermBucket,
    parameters: TermMiningParameters | None = None,
    tokenization: TokenizationParameters | None = None,
    tracked_terms: Iterable[str] = (),
) -> int:
    """Stage word-level increments; write them only at the root commit.

    Both classes enumerate exactly the same candidates. Input blocks bound the
    counting map and cleanup interval, not the retained document count.
    Occurrences crossing a block boundary are emitted once at their end.
    Pending blocks contain no text, URL, Capture identity or page boundary.
    """

    params = parameters or TermMiningParameters()
    tokenizer = tokenization or TokenizationParameters()
    tracked = tuple(dict.fromkeys(tracked_terms))
    if len(tracked) > MAX_MATCHER_TERMS:
        raise ValueError(f"tracked term vocabulary exceeds {MAX_MATCHER_TERMS} terms")
    tokenized = tokenize_text(text, tokenizer, tracked_terms=tracked)
    if not tokenized.units:
        return 0
    contract = _statistics_contract(params, tokenizer)
    blocks = list(_term_blocks(tokenized, bucket, params))
    transaction = db.get_nested_transaction() or db.get_transaction() or db.begin()
    if not transaction.is_active or not db.is_active:
        raise RuntimeError("term input requires an active transaction")
    pending = db.info.get(_PENDING_INFO_KEY)
    if pending is None:
        pending = db.info[_PENDING_INFO_KEY] = _PendingTerms(params, contract)
    if pending.phase != "collecting":
        raise RuntimeError("term statistics were already finalized; roll back the root transaction")
    if pending.contract != contract:
        raise ValueError("term statistics settings changed; explicitly rebuild the term statistics")
    pending.frames.setdefault(transaction, []).extend(blocks)
    return tokenized.units


def _term_blocks(
    tokenized: TokenizedText, bucket: TermBucket, parameters: TermMiningParameters,
) -> Iterator[_TermBlock]:
    occurrences = iter(tokenized.occurrences)
    occurrence = next(occurrences, None)
    for start in range(0, tokenized.units, _BLOCK_UNITS):
        end = min(start + _BLOCK_UNITS, tokenized.units)
        weights: dict[str, float] = {}
        while occurrence is not None and occurrence.end_unit <= end:
            weight = decay_factor(end - occurrence.end_unit, parameters.half_life_units)
            if weight:
                weights[occurrence.term] = weights.get(occurrence.term, 0.0) + weight
            occurrence = next(occurrences, None)
        yield _TermBlock(end - start, bucket, weights)


@event.listens_for(Session, "before_commit")
def _write_pending_terms(session: Session) -> None:
    pending = session.info.get(_PENDING_INFO_KEY)
    if pending is None:
        return
    if pending.phase != "collecting":
        raise RuntimeError("term statistics were already finalized; roll back the root transaction")
    nested = session.get_nested_transaction()
    if nested is not None:
        # Session.commit() settles nested transactions before the root event.
        # Committing an ancestor transaction object with open children instead
        # fires before_commit twice for the same innermost SAVEPOINT. Refuse
        # that ambiguous order before any release can silently skip our write.
        if nested in pending.preparing:
            pending.phase = "failed"
            raise RuntimeError("settle open SAVEPOINTs before committing their ancestor transaction")
        pending.preparing.add(nested)
        return

    pending.phase = "applying"
    try:
        # Acquire all remaining archive/URL locks before the global term clock.
        # Holding the clock while a later Capture waits on a URL can deadlock.
        session.flush()
        _apply_pending_terms(session, pending)
    except BaseException:
        # before_commit failure can leave a Session active. A retry must never
        # replay already-written blocks or commit a partially applied stream.
        pending.phase = "failed"
        raise
    pending.phase = "applied"


@event.listens_for(Session, "after_commit")
def _promote_pending_terms(session: Session) -> None:
    pending = session.info.get(_PENDING_INFO_KEY)
    nested = session.get_nested_transaction()
    if pending is None or nested is None:
        return
    pending.preparing.discard(nested)
    blocks = pending.frames.pop(nested, ())
    parent = nested.parent
    while parent is not None and parent.parent is not None and not parent.nested:
        parent = parent.parent
    if blocks and parent is not None:
        pending.frames.setdefault(parent, []).extend(blocks)


@event.listens_for(Session, "after_transaction_end")
def _discard_pending_terms(session: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is None:
        # Also covers Session.close(), which emits no rollback event.
        session.info.pop(_PENDING_INFO_KEY, None)
    else:
        pending = session.info.get(_PENDING_INFO_KEY)
        if pending is not None:
            # Successful SAVEPOINT release promoted its frame in after_commit;
            # every other end discards it, including failed flush/close paths.
            pending.frames.pop(transaction, None)
            pending.preparing.discard(transaction)
            if not pending.frames and not pending.preparing and pending.phase == "collecting":
                session.info.pop(_PENDING_INFO_KEY, None)


def _apply_pending_terms(db: Session, pending: _PendingTerms) -> None:
    blocks = pending.frames.get(db.get_transaction(), ())
    if not blocks:
        return
    db.execute(
        insert(TopicTermMiningState)
        .values(id=_STATE_ID, parameters_json=pending.contract)
        .on_conflict_do_nothing(index_elements=[TopicTermMiningState.id])
    )
    state = db.scalar(
        select(TopicTermMiningState)
        .where(TopicTermMiningState.id == _STATE_ID)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if state is None:
        raise RuntimeError("term statistics clock is missing")
    if state.parameters_json != pending.contract:
        raise ValueError("term statistics settings changed; explicitly rebuild the term statistics")
    for block in blocks:
        _apply_block(
            db, state, block.weights, units=block.units,
            bucket=block.bucket, parameters=pending.parameters,
        )


def list_term_candidates(
    db: Session,
    *,
    vocabulary: KeywordMatcherSnapshot | None,
    limit: int = 50,
) -> list[dict[str, object]]:
    """Read current qualified suggestions and decisions without advancing time.

    Unreviewed candidates already in the published vocabulary are not suggested.
    """

    params = TermMiningParameters()
    excluded = set() if vocabulary is None else _vocabulary_terms(vocabulary)
    query = (
        select(TopicTermCandidate, TopicTermMiningState)
        .outerjoin(TopicTermMiningState, TopicTermMiningState.id == _STATE_ID)
        .where(or_(
            TopicTermCandidate.is_approved.is_not(None),
            TopicTermCandidate.positive_weight >= params.min_positive_weight,
        ))
        .execution_options(yield_per=256, populate_existing=True)
    )

    def items() -> Iterator[tuple[tuple[float, float, str], dict[str, object]]]:
        for candidate, state in db.execute(query):
            evidence = _candidate_evidence(candidate, state, params)
            if candidate.is_approved is None and (
                candidate.term in excluded or not evidence["qualified"]
            ):
                continue
            key = (
                -float(evidence["score"]) if evidence["score"] is not None else math.inf,
                -float(evidence["positive_weight"]),
                str(candidate.term),
            )
            yield key, {
                "id": str(candidate.id),
                "term": candidate.term,
                "status": candidate.status.value,
                "evidence": evidence,
                "reviewed_at": unix_seconds(candidate.reviewed_at) if candidate.reviewed_at else None,
            }

    return [item for _, item in heapq.nsmallest(limit, items(), key=lambda item: item[0])]


def _apply_block(
    db: Session,
    state: TopicTermMiningState,
    weights: dict[str, float],
    *,
    units: int,
    bucket: TermBucket,
    parameters: TermMiningParameters,
) -> None:
    before = state.input_units
    now = before + units
    factor = decay_factor(units, parameters.half_life_units)
    exposure = exposure_increment(units, parameters.half_life_units)
    for batch in _batches(weights.items()):
        existing = {
            row.term: row
            for row in db.execute(
                select(
                    TopicTermCandidate.term,
                    TopicTermCandidate.positive_weight,
                    TopicTermCandidate.background_weight,
                    TopicTermCandidate.updated_at_units,
                    TopicTermCandidate.is_approved,
                ).where(TopicTermCandidate.term.in_([term for term, _ in batch]))
            )
        }
        values = []
        for term, weight in batch:
            old = existing.get(term)
            elapsed = 0 if old is None else now - old.updated_at_units
            decay = decay_factor(elapsed, parameters.half_life_units)
            positive = (0.0 if old is None else old.positive_weight * decay)
            background = (0.0 if old is None else old.background_weight * decay)
            if bucket == "positive":
                positive += weight
            else:
                background += weight
            support = positive + background
            if support < parameters.prune_weight and (old is None or old.is_approved is None):
                continue
            lifetime = term_lifetime_units(support, parameters, SIGNED_INT64_MAX - now)
            values.append({
                "term": term,
                "positive_weight": positive,
                "background_weight": background,
                "start_positive_total": state.positive_total,
                "start_background_total": state.background_total,
                "started_at_units": before,
                "updated_at_units": now,
                "expires_at_units": now + max(0, lifetime),
            })
        if values:
            statement = insert(TopicTermCandidate).values(values)
            db.execute(statement.on_conflict_do_update(
                index_elements=[TopicTermCandidate.term],
                set_={
                    **{name: getattr(statement.excluded, name) for name in (
                        "positive_weight", "background_weight", "updated_at_units", "expires_at_units",
                    )},
                    **{name: case(
                        (TopicTermCandidate.updated_at_units == 0, getattr(statement.excluded, name)),
                        else_=getattr(TopicTermCandidate, name),
                    ) for name in (
                        "start_positive_total", "start_background_total", "started_at_units",
                    )},
                },
            ))

    state.input_units = now
    state.positive_total = state.positive_total * factor + (exposure if bucket == "positive" else 0.0)
    state.background_total = state.background_total * factor + (exposure if bucket == "background" else 0.0)
    db.flush()
    db.execute(
        delete(TopicTermCandidate)
        .where(
            TopicTermCandidate.is_approved.is_(None),
            TopicTermCandidate.expires_at_units < now,
        )
        .execution_options(synchronize_session=False)
    )


def _candidate_evidence(
    candidate: TopicTermCandidate,
    state: TopicTermMiningState | None,
    parameters: TermMiningParameters,
) -> dict[str, object]:
    if state is None or not candidate.updated_at_units:
        evidence = TermEvidence(candidate.term, 0.0, 0.0, 0.0, 0.0)
    else:
        params = state.parameters_json
        parameters = replace(
            parameters,
            half_life_units=params["half_life_units"],
            prune_weight=params["prune_weight"],
        )
        now = state.input_units
        weight_decay = decay_factor(now - candidate.updated_at_units, parameters.half_life_units)
        start_decay = decay_factor(now - candidate.started_at_units, parameters.half_life_units)
        evidence = TermEvidence(
            str(candidate.term),
            candidate.positive_weight * weight_decay,
            candidate.background_weight * weight_decay,
            _entry_exposure(state.positive_total, candidate.start_positive_total, start_decay),
            _entry_exposure(state.background_total, candidate.start_background_total, start_decay),
        )
    payload = asdict(score_term(evidence, parameters))
    del payload["term"]
    return payload


def _entry_exposure(total: float, start: float, start_decay: float) -> float:
    return max(0.0, total - start * start_decay)


def _text_bucket(
    text: str,
    vocabulary: KeywordMatcherSnapshot,
    label: TopicPageLabel | None,
) -> TermBucket | None:
    if label is TopicPageLabel.STRONG:
        return "positive"
    if label is TopicPageLabel.IRRELEVANT:
        return "background"
    if label is TopicPageLabel.WEAK:
        return None
    score = score_topic_text(text, vocabulary)
    if score >= 70:
        return "positive"
    if score >= 25 and any_terms_match(text, vocabulary.primary_terms):
        return "positive"
    return "background" if score < 20 else None


def _statistics_contract(
    parameters: TermMiningParameters,
    tokenization: TokenizationParameters,
) -> dict[str, object]:
    return {
        "version": _STATISTICS_VERSION,
        "half_life_units": parameters.half_life_units,
        "prune_weight": parameters.prune_weight,
        "block_units": _BLOCK_UNITS,
        "tokenization": asdict(tokenization),
    }


def _vocabulary_terms(vocabulary: KeywordMatcherSnapshot) -> set[str]:
    return {*vocabulary.primary_terms, *vocabulary.approved_terms, *vocabulary.negative_terms}


def _batches(items: Iterable[tuple[str, float]]) -> Iterator[list[tuple[str, float]]]:
    iterator = iter(items)
    while batch := list(islice(iterator, _SQL_BATCH_SIZE)):
        yield batch


__all__ = [
    "list_term_candidates",
    "observe_capture_terms",
    "observe_terms",
]
