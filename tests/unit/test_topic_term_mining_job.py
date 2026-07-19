"""Offline content term-mining job: corpus bucketing + candidate upsert."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.topic_term_mining import mine_topic_terms_from_content
from webarchiver.db.enums import TopicTermStatus
from webarchiver.db.models import ApexDomain, FullDomain, GetCapture, GetUrl, TopicTermCandidate
from webarchiver.db.session import Base
from webarchiver.scoring.term_mining import TermMiningParameters


@pytest.fixture()
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True, expire_on_commit=False)()
    yield session
    session.close()
    engine.dispose()


def _seed_url(db, *, host: str, path: str, topic_score: int, capture_id: int) -> GetUrl:
    apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == host).one_or_none()
    if apex is None:
        apex = ApexDomain(apex_hostname=host, route_script_id=0)
        db.add(apex)
        db.flush()
    full_domain = (
        db.query(FullDomain).filter(FullDomain.apex_domain_id == apex.id).one_or_none()
    )
    if full_domain is None:
        full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
        db.add(full_domain)
        db.flush()
    capture = GetCapture(id=capture_id, url_id=0, script_id=0, artifact_id=None, http_status=200)
    db.add(capture)
    row = GetUrl(
        full_domain_id=full_domain.id,
        scheme_code=1,
        path=path,
        original_url=f"https://{host}{path}",
        topic_score=topic_score,
        last_capture_id=capture_id,
    )
    db.add(row)
    db.commit()
    return row


def _loader(texts: dict[int, str]):
    return lambda _db, capture_id: texts.get(capture_id)


_PARAMS = TermMiningParameters(min_positive_doc_freq=3, min_hosts=2, top_k=10)


def test_mining_job_buckets_by_topic_score_and_upserts_pending_candidates(db) -> None:
    texts: dict[int, str] = {}
    for i in range(6):
        _seed_url(db, host=f"h{i % 3}.example.com", path=f"/p{i}", topic_score=5, capture_id=100 + i)
        # "marimite" is already an alias in the active topic profile -> must be skipped;
        # "rosarium" is genuinely new vocabulary -> must be proposed
        texts[100 + i] = "marimite 玛莉亚的凝望 圣母在上 rosarium sequel announcement"
    for i in range(6):
        _seed_url(db, host=f"n{i}.example.net", path=f"/b{i}", topic_score=90, capture_id=200 + i)
        texts[200 + i] = "checkout cart shipping payment"

    evidence = mine_topic_terms_from_content(db, parameters=_PARAMS, text_loader=_loader(texts))

    assert evidence["positive_documents"] == 6
    assert evidence["background_documents"] == 6
    assert evidence["new_candidates"] >= 1
    assert evidence["skipped_known_terms"] >= 1  # profile alias "marimite" filtered
    terms = {row.term: row for row in db.query(TopicTermCandidate).all()}
    assert "rosarium" in terms
    assert "marimite" not in terms
    assert terms["rosarium"].status == TopicTermStatus.PENDING
    assert terms["rosarium"].evidence_json["profile"] == "content-term-mining-v1"
    assert terms["rosarium"].evidence_json["host_count"] >= 2
    # background-only vocabulary is never proposed
    assert "checkout" not in terms


def test_mining_job_skips_terms_already_known_to_review_or_profile(db) -> None:
    db.add(TopicTermCandidate(term="rosarium", status=TopicTermStatus.REJECTED, evidence_json={}))
    db.commit()
    texts: dict[int, str] = {}
    for i in range(4):
        _seed_url(db, host=f"h{i % 2}.example.com", path=f"/p{i}", topic_score=90, capture_id=300 + i)
        texts[300 + i] = "marimite 玛莉亚的凝望 圣母在上 rosarium story"
    for i in range(4):
        _seed_url(db, host=f"n{i}.example.net", path=f"/b{i}", topic_score=5, capture_id=400 + i)
        texts[400 + i] = "unrelated noise words"

    evidence = mine_topic_terms_from_content(db, parameters=_PARAMS, text_loader=_loader(texts))

    assert evidence["skipped_known_terms"] >= 1
    rows = db.query(TopicTermCandidate).filter(TopicTermCandidate.term == "rosarium").all()
    assert len(rows) == 1  # the rejected row was not duplicated or resurrected
    assert rows[0].status == TopicTermStatus.REJECTED


def test_mining_job_counts_unreadable_captures_and_survives_empty_corpora(db) -> None:
    _seed_url(db, host="h0.example.com", path="/p0", topic_score=90, capture_id=500)

    evidence = mine_topic_terms_from_content(db, parameters=_PARAMS, text_loader=_loader({}))

    assert evidence["unreadable_documents"] == 1
    assert evidence["positive_documents"] == 0
    assert evidence["new_candidates"] == 0
