"""Offline content term-mining job: corpus bucketing + candidate upsert."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.topic_term_mining import (
    _readable_text_from_artifact_bytes,
    mine_topic_terms_from_content,
)
from webarchiver.db.enums import TopicPageLabel, TopicTermStatus
from webarchiver.db.models import (
    ApexDomain,
    FullDomain,
    GetCapture,
    GetUrl,
    TopicPageLabelRecord,
    TopicTermCandidate,
)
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


_PARAMS = TermMiningParameters(min_positive_doc_freq=3, top_k=10)


def test_mining_job_buckets_by_topic_score_and_upserts_pending_candidates(db) -> None:
    texts: dict[int, str] = {}
    for i in range(6):
        _seed_url(db, host="one.example.com", path=f"/p{i}", topic_score=5, capture_id=100 + i)
        # "marimite" is already an alias in the active topic profile -> must be skipped;
        # "rosarium" is genuinely new vocabulary -> must be proposed
        texts[100 + i] = f"marimite 玛莉亚的凝望 圣母在上 rosarium sequel announcement chapter{i}"
    for i in range(6):
        _seed_url(db, host=f"n{i}.example.net", path=f"/b{i}", topic_score=90, capture_id=200 + i)
        texts[200 + i] = f"checkout cart shipping payment page{i}"

    evidence = mine_topic_terms_from_content(db, parameters=_PARAMS, text_loader=_loader(texts))

    assert evidence["positive_documents"] == 6
    assert evidence["background_documents"] == 6
    assert evidence["new_candidates"] >= 1
    assert evidence["skipped_known_terms"] >= 1  # profile alias "marimite" filtered
    terms = {row.term: row for row in db.query(TopicTermCandidate).all()}
    assert "rosarium" in terms
    assert "marimite" not in terms
    assert terms["rosarium"].status == TopicTermStatus.PENDING
    term_evidence = terms["rosarium"].evidence_json
    assert term_evidence["profile"] == "content-term-mining-v3"
    assert term_evidence["positive_doc_freq"] == 6
    assert term_evidence["positive_occurrences"] == 6
    assert "host_count" not in term_evidence
    assert all("host_count" not in run for run in term_evidence["runs"])
    # background-only vocabulary is never proposed
    assert "checkout" not in terms


def test_mining_job_skips_terms_already_known_to_review_or_profile(db) -> None:
    db.add(TopicTermCandidate(term="rosarium", status=TopicTermStatus.REJECTED, evidence_json={}))
    db.commit()
    texts: dict[int, str] = {}
    for i in range(4):
        _seed_url(db, host=f"h{i % 2}.example.com", path=f"/p{i}", topic_score=90, capture_id=300 + i)
        texts[300 + i] = f"marimite 玛莉亚的凝望 圣母在上 rosarium story volume{i}"
    for i in range(4):
        _seed_url(db, host=f"n{i}.example.net", path=f"/b{i}", topic_score=5, capture_id=400 + i)
        texts[400 + i] = f"unrelated noise words page{i}"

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


def test_mining_job_marks_term_review_ready_after_stable_independent_runs(db) -> None:
    texts: dict[int, str] = {}
    for i in range(4):
        _seed_url(db, host="one.example.com", path=f"/p{i}", topic_score=90, capture_id=600 + i)
        texts[600 + i] = f"marimite 玛莉亚的凝望 圣母在上 rosarium story first{i}"
    for i in range(4):
        _seed_url(db, host="one.example.com", path=f"/b{i}", topic_score=5, capture_id=700 + i)
        texts[700 + i] = f"unrelated checkout shipping first{i}"

    mine_topic_terms_from_content(
        db,
        parameters=_PARAMS,
        per_corpus_limit=4,
        text_loader=_loader(texts),
    )

    for i in range(4):
        _seed_url(db, host="one.example.com", path=f"/p-new-{i}", topic_score=90, capture_id=800 + i)
        texts[800 + i] = f"marimite 玛莉亚的凝望 圣母在上 rosarium sequel second{i}"
    for i in range(4):
        _seed_url(db, host="one.example.com", path=f"/b-new-{i}", topic_score=5, capture_id=810 + i)
        texts[810 + i] = f"unrelated checkout shipping second{i}"
    mine_topic_terms_from_content(
        db,
        parameters=_PARAMS,
        per_corpus_limit=4,
        text_loader=_loader(texts),
    )

    row = db.query(TopicTermCandidate).filter(TopicTermCandidate.term == "rosarium").one()
    assert row.evidence_json["run_count"] == 2
    assert row.evidence_json["log_odds_stable"] is True
    assert row.evidence_json["review_ready"] is True
    last_qualified_stats = {
        key: row.evidence_json[key]
        for key in (
            "kind",
            "log_odds_z",
            "positive_doc_freq",
            "background_doc_freq",
            "positive_doc_rate",
            "background_doc_rate",
            "document_rate_lift",
            "boundary_entropy",
        )
    }

    for i in range(4):
        _seed_url(db, host="one.example.com", path=f"/p-drop-{i}", topic_score=90, capture_id=820 + i)
        texts[820 + i] = f"marimite 玛莉亚的凝望 圣母在上 different vocabulary third{i}"
    for i in range(4):
        _seed_url(db, host="one.example.com", path=f"/b-drop-{i}", topic_score=5, capture_id=830 + i)
        texts[830 + i] = f"unrelated checkout shipping third{i}"
    mine_topic_terms_from_content(
        db,
        parameters=_PARAMS,
        per_corpus_limit=4,
        text_loader=_loader(texts),
    )

    assert row.evidence_json["runs"][-1]["qualified"] is False
    assert row.evidence_json["review_ready"] is False
    assert {
        key: row.evidence_json[key]
        for key in last_qualified_stats
    } == last_qualified_stats


def test_mining_job_overlapping_window_does_not_count_as_independent(db) -> None:
    texts: dict[int, str] = {}
    for i in range(4):
        _seed_url(db, host="same.example.com", path=f"/p{i}", topic_score=90, capture_id=840 + i)
        texts[840 + i] = f"marimite 玛莉亚的凝望 圣母在上 rosarium first{i}"
    for i in range(4):
        _seed_url(db, host="same.example.com", path=f"/b{i}", topic_score=5, capture_id=850 + i)
        texts[850 + i] = f"unrelated checkout shipping first{i}"
    mine_topic_terms_from_content(db, parameters=_PARAMS, text_loader=_loader(texts))

    _seed_url(db, host="same.example.com", path="/p-extra", topic_score=90, capture_id=860)
    texts[860] = "marimite 玛莉亚的凝望 圣母在上 rosarium extra"
    mine_topic_terms_from_content(db, parameters=_PARAMS, text_loader=_loader(texts))

    row = db.query(TopicTermCandidate).filter(TopicTermCandidate.term == "rosarium").one()
    assert row.evidence_json["run_count"] == 2
    assert row.evidence_json["runs"][-1]["independent"] is False
    assert row.evidence_json["review_ready"] is False


def test_mining_job_does_not_count_legacy_host_aware_run_history(db) -> None:
    db.add(
        TopicTermCandidate(
            term="rosarium",
            status=TopicTermStatus.PENDING,
            evidence_json={
                "profile": "content-term-mining-v1",
                "runs": [
                    {
                        "run_id": "legacy-host-aware-run",
                        "log_odds_z": 99.0,
                        "positive_doc_freq": 99,
                        "background_doc_freq": 0,
                        "host_count": 20,
                    }
                ],
            },
        )
    )
    db.commit()
    texts: dict[int, str] = {}
    for i in range(4):
        _seed_url(db, host="same.example.com", path=f"/p{i}", topic_score=90, capture_id=900 + i)
        texts[900 + i] = f"marimite 玛莉亚的凝望 圣母在上 rosarium story legacy{i}"
    for i in range(4):
        _seed_url(db, host="same.example.com", path=f"/b{i}", topic_score=5, capture_id=950 + i)
        texts[950 + i] = f"unrelated checkout shipping legacy{i}"

    mine_topic_terms_from_content(db, parameters=_PARAMS, text_loader=_loader(texts))

    row = db.query(TopicTermCandidate).filter(TopicTermCandidate.term == "rosarium").one()
    assert row.evidence_json["profile"] == "content-term-mining-v3"
    assert row.evidence_json["run_count"] == 1
    assert row.evidence_json["review_ready"] is False
    assert all("host_count" not in run for run in row.evidence_json["runs"])


def test_mining_job_uses_latest_human_labels_as_hard_corpus_assignments(db) -> None:
    texts: dict[int, str] = {}
    strong_rows = []
    irrelevant_rows = []
    for i in range(3):
        row = _seed_url(db, host=f"strong{i}.example.com", path="/p", topic_score=0, capture_id=1000 + i)
        strong_rows.append(row)
        texts[1000 + i] = f"rosarium human-labeled page{i}"
    for i in range(3):
        row = _seed_url(db, host=f"irrelevant{i}.example.com", path="/p", topic_score=100, capture_id=1100 + i)
        irrelevant_rows.append(row)
        texts[1100 + i] = f"unrelated human-labeled page{i}"
    for row in strong_rows:
        db.add(TopicPageLabelRecord(url_id=row.id, label=TopicPageLabel.STRONG))
    for row in irrelevant_rows:
        db.add(TopicPageLabelRecord(url_id=row.id, label=TopicPageLabel.IRRELEVANT))
    db.commit()

    evidence = mine_topic_terms_from_content(db, parameters=_PARAMS, text_loader=_loader(texts))

    assert evidence["human_strong_documents"] == 3
    assert evidence["human_irrelevant_documents"] == 3
    assert evidence["positive_documents"] == 3
    assert evidence["background_documents"] == 3
    assert evidence["corpus_ready"] is True
    assert evidence["mined_terms"] > 0, evidence
    assert "rosarium" in {row.term for row in db.query(TopicTermCandidate).all()}


def test_mining_job_decodes_non_utf8_html_before_scoring() -> None:
    raw = '<meta charset="Shift_JIS"><p>マリみて物語</p>'.encode("shift_jis")

    assert "マリみて" in (_readable_text_from_artifact_bytes(raw) or "")
