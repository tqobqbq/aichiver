"""Offline content term-mining job: corpus bucketing + candidate upsert."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from webarchiver.artifact_identity import artifact_content_key
from webarchiver.artifact_locator import pack_artifact_id
from webarchiver.application import topic_term_mining as topic_term_mining_module
from webarchiver.application.topic_term_mining import (
    LexiconSnapshot,
    _lexicon_snapshot,
    _readable_text_from_artifact_bytes,
    _stability_contract_digest,
    _upsert_candidates,
    mine_topic_terms_from_content,
)
from webarchiver.capture_identity import pack_capture_id, unpack_capture_id
from webarchiver.db.enums import TopicPageLabel, TopicTermStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
    TopicPageLabelRecord,
    TopicTermCandidate,
)
from webarchiver.scoring.term_mining import (
    MinedTerm,
    MiningReport,
    OUTSIDE_TOP_K,
    TermMiningOutcome,
    TermMiningParameters,
)
from webarchiver.scoring.topic_profile import TopicProfile
from webarchiver.url_identity import path_digest
from webarchiver.time import PROJECT_EPOCH_UTC, encode_project_second


@pytest.fixture()
def db(postgres_database_engine: Engine, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        topic_term_mining_module.capture_lookup,
        "read_selection_bytes",
        lambda _selection: b"",
    )
    session = sessionmaker(
        bind=postgres_database_engine,
        future=True,
        expire_on_commit=False,
    )()
    session.add_all(
        [
            SiteAiPackage(id=0, is_active=True),
            ArtifactFile(id=1, written_bytes=0),
            ContentTypeCode(id=1, name="text/html"),
        ]
    )
    session.flush()
    session.add(
        Artifact(
            id=pack_artifact_id(1, 0),
            content_key=artifact_content_key(b""),
        )
    )
    session.commit()
    try:
        yield session
    finally:
        session.close()


def _seed_url(db, *, host: str, path: str, topic_score: int, capture_id: int) -> GetUrl:
    apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == host).one_or_none()
    if apex is None:
        apex = ApexDomain(apex_hostname=host, site_ai_package_id=0)
        db.add(apex)
        db.flush()
    full_domain = (
        db.query(FullDomain).filter(FullDomain.apex_domain_id == apex.id).one_or_none()
    )
    if full_domain is None:
        full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
        db.add(full_domain)
        db.flush()
    row = GetUrl(
        full_domain_id=full_domain.id,
        is_https=True,
        path_digest=path_digest(path),
        path=path,
    )
    db.add(row)
    db.flush()
    stored_capture_id = _capture_id(capture_id)
    capture = GetCapture(
        id=stored_capture_id,
        url_id=row.id,
        artifact_id=pack_artifact_id(1, 0),
        content_type_code=1,
        http_status=200,
    )
    db.add_all(
        [
            capture,
            GetUrlState(
                url_id=row.id,
                topic_score=topic_score,
                last_capture_id=stored_capture_id,
            ),
        ]
    )
    db.commit()
    return row


def _capture_id(logical_id: int) -> int:
    finished_at = PROJECT_EPOCH_UTC + timedelta(seconds=logical_id)
    return pack_capture_id(encode_project_second(finished_at), 0, 0)


def _loader(texts: dict[int, str]):
    return lambda _db, _url_id, selection, _raw: texts.get(
        int(selection.capture.id),
        texts.get(
            unpack_capture_id(int(selection.capture.id)).finished_project_second
        ),
    )


_PARAMS = TermMiningParameters(min_positive_doc_freq=3, top_k=10)


def test_mining_job_buckets_by_topic_score_and_upserts_pending_candidates(db) -> None:
    texts: dict[int, str] = {}
    for i in range(6):
        _seed_url(
            db, host="one.example.com", path=f"/p{i}", topic_score=5, capture_id=100 + i
        )
        # "marimite" is already an alias in the active topic profile -> must be skipped;
        # "rosarium" is genuinely new vocabulary -> must be proposed
        texts[_capture_id(100 + i)] = (
            f"marimite 玛莉亚的凝望 圣母在上 rosarium sequel announcement chapter{i}"
        )
    for i in range(6):
        _seed_url(
            db,
            host=f"n{i}.example.net",
            path=f"/b{i}",
            topic_score=90,
            capture_id=200 + i,
        )
        texts[_capture_id(200 + i)] = f"checkout cart shipping payment page{i}"

    evidence = mine_topic_terms_from_content(
        db, parameters=_PARAMS, text_loader=_loader(texts)
    )

    assert evidence["positive_documents"] == 6
    assert evidence["background_documents"] == 6
    assert evidence["new_candidates"] >= 1
    assert evidence["skipped_known_terms"] >= 1  # profile alias "marimite" filtered
    terms = {row.term: row for row in db.query(TopicTermCandidate).all()}
    assert "rosarium" in terms
    assert "marimite" not in terms
    assert terms["rosarium"].status == TopicTermStatus.PENDING
    term_evidence = terms["rosarium"].evidence_json
    assert term_evidence["profile"] == "content-term-mining-v5"
    assert term_evidence["positive_doc_freq"] == 6
    assert term_evidence["positive_occurrences"] == 6
    assert "host_count" not in term_evidence
    assert all("host_count" not in run for run in term_evidence["runs"])
    assert evidence["lexicon_snapshot"]["generation"].startswith("lex-")
    # background-only vocabulary is never proposed
    assert "checkout" not in terms


def test_mining_job_skips_terms_already_known_to_review_or_profile(db) -> None:
    db.add(
        TopicTermCandidate(
            term="rosarium", status=TopicTermStatus.REJECTED, evidence_json={}
        )
    )
    db.commit()
    texts: dict[int, str] = {}
    for i in range(4):
        _seed_url(
            db,
            host=f"h{i % 2}.example.com",
            path=f"/p{i}",
            topic_score=90,
            capture_id=300 + i,
        )
        texts[_capture_id(300 + i)] = (
            f"marimite 玛莉亚的凝望 圣母在上 rosarium story volume{i}"
        )
    for i in range(4):
        _seed_url(
            db,
            host=f"n{i}.example.net",
            path=f"/b{i}",
            topic_score=5,
            capture_id=400 + i,
        )
        texts[_capture_id(400 + i)] = f"unrelated noise words page{i}"

    evidence = mine_topic_terms_from_content(
        db, parameters=_PARAMS, text_loader=_loader(texts)
    )

    assert evidence["skipped_known_terms"] >= 1
    rows = (
        db.query(TopicTermCandidate).filter(TopicTermCandidate.term == "rosarium").all()
    )
    assert len(rows) == 1  # the rejected row was not duplicated or resurrected
    assert rows[0].status == TopicTermStatus.REJECTED


def test_mining_job_counts_unreadable_captures_and_survives_empty_corpora(db) -> None:
    _seed_url(db, host="h0.example.com", path="/p0", topic_score=90, capture_id=500)

    evidence = mine_topic_terms_from_content(
        db, parameters=_PARAMS, text_loader=_loader({})
    )

    assert evidence["unreadable_documents"] == 1
    assert evidence["positive_documents"] == 0
    assert evidence["new_candidates"] == 0


def test_mining_job_marks_term_review_ready_after_stable_independent_runs(db) -> None:
    texts: dict[int, str] = {}
    for i in range(4):
        _seed_url(
            db,
            host="one.example.com",
            path=f"/p{i}",
            topic_score=90,
            capture_id=600 + i,
        )
        texts[600 + i] = f"marimite 玛莉亚的凝望 圣母在上 rosarium story first{i}"
    for i in range(4):
        _seed_url(
            db, host="one.example.com", path=f"/b{i}", topic_score=5, capture_id=700 + i
        )
        texts[700 + i] = f"unrelated checkout shipping first{i}"

    mine_topic_terms_from_content(
        db,
        parameters=_PARAMS,
        per_corpus_limit=4,
        text_loader=_loader(texts),
    )

    for i in range(4):
        _seed_url(
            db,
            host="one.example.com",
            path=f"/p-new-{i}",
            topic_score=90,
            capture_id=800 + i,
        )
        texts[800 + i] = f"marimite 玛莉亚的凝望 圣母在上 rosarium sequel second{i}"
    for i in range(4):
        _seed_url(
            db,
            host="one.example.com",
            path=f"/b-new-{i}",
            topic_score=5,
            capture_id=810 + i,
        )
        texts[810 + i] = f"unrelated checkout shipping second{i}"
    mine_topic_terms_from_content(
        db,
        parameters=_PARAMS,
        per_corpus_limit=4,
        text_loader=_loader(texts),
    )

    row = (
        db.query(TopicTermCandidate).filter(TopicTermCandidate.term == "rosarium").one()
    )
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
        _seed_url(
            db,
            host="one.example.com",
            path=f"/p-drop-{i}",
            topic_score=90,
            capture_id=820 + i,
        )
        texts[820 + i] = f"marimite 玛莉亚的凝望 圣母在上 different vocabulary third{i}"
    for i in range(4):
        _seed_url(
            db,
            host="one.example.com",
            path=f"/b-drop-{i}",
            topic_score=5,
            capture_id=830 + i,
        )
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
        key: row.evidence_json[key] for key in last_qualified_stats
    } == last_qualified_stats


def test_mining_job_overlapping_window_does_not_count_as_independent(db) -> None:
    texts: dict[int, str] = {}
    for i in range(4):
        _seed_url(
            db,
            host="same.example.com",
            path=f"/p{i}",
            topic_score=90,
            capture_id=840 + i,
        )
        texts[840 + i] = f"marimite 玛莉亚的凝望 圣母在上 rosarium first{i}"
    for i in range(4):
        _seed_url(
            db,
            host="same.example.com",
            path=f"/b{i}",
            topic_score=5,
            capture_id=850 + i,
        )
        texts[850 + i] = f"unrelated checkout shipping first{i}"
    mine_topic_terms_from_content(db, parameters=_PARAMS, text_loader=_loader(texts))

    _seed_url(
        db, host="same.example.com", path="/p-extra", topic_score=90, capture_id=860
    )
    texts[860] = "marimite 玛莉亚的凝望 圣母在上 rosarium extra"
    mine_topic_terms_from_content(db, parameters=_PARAMS, text_loader=_loader(texts))

    row = (
        db.query(TopicTermCandidate).filter(TopicTermCandidate.term == "rosarium").one()
    )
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
        _seed_url(
            db,
            host="same.example.com",
            path=f"/p{i}",
            topic_score=90,
            capture_id=900 + i,
        )
        texts[900 + i] = f"marimite 玛莉亚的凝望 圣母在上 rosarium story legacy{i}"
    for i in range(4):
        _seed_url(
            db,
            host="same.example.com",
            path=f"/b{i}",
            topic_score=5,
            capture_id=950 + i,
        )
        texts[950 + i] = f"unrelated checkout shipping legacy{i}"

    mine_topic_terms_from_content(db, parameters=_PARAMS, text_loader=_loader(texts))

    row = (
        db.query(TopicTermCandidate).filter(TopicTermCandidate.term == "rosarium").one()
    )
    assert row.evidence_json["profile"] == "content-term-mining-v5"
    assert row.evidence_json["run_count"] == 1
    assert row.evidence_json["review_ready"] is False
    assert all("host_count" not in run for run in row.evidence_json["runs"])


def test_mining_job_uses_latest_human_labels_as_hard_corpus_assignments(db) -> None:
    texts: dict[int, str] = {}
    strong_rows = []
    irrelevant_rows = []
    for i in range(3):
        row = _seed_url(
            db,
            host=f"strong{i}.example.com",
            path="/p",
            topic_score=0,
            capture_id=1000 + i,
        )
        strong_rows.append(row)
        texts[1000 + i] = f"rosarium human-labeled page{i}"
    for i in range(3):
        row = _seed_url(
            db,
            host=f"irrelevant{i}.example.com",
            path="/p",
            topic_score=100,
            capture_id=1100 + i,
        )
        irrelevant_rows.append(row)
        texts[1100 + i] = f"unrelated human-labeled page{i}"
    for row in strong_rows:
        db.add(TopicPageLabelRecord(url_id=row.id, label=TopicPageLabel.STRONG))
    for row in irrelevant_rows:
        db.add(TopicPageLabelRecord(url_id=row.id, label=TopicPageLabel.IRRELEVANT))
    db.commit()

    evidence = mine_topic_terms_from_content(
        db, parameters=_PARAMS, text_loader=_loader(texts)
    )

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


def test_identical_text_captures_keep_their_independent_human_labels(db) -> None:
    texts: dict[int, str] = {}
    conflict_rows = [
        _seed_url(
            db,
            host=f"conflict{i}.example",
            path="/same",
            topic_score=50,
            capture_id=1200 + i,
        )
        for i in range(2)
    ]
    texts[1200] = texts[1201] = "the exact same normalized readable content"
    db.add(
        TopicPageLabelRecord(url_id=conflict_rows[0].id, label=TopicPageLabel.STRONG)
    )
    db.add(
        TopicPageLabelRecord(
            url_id=conflict_rows[1].id, label=TopicPageLabel.IRRELEVANT
        )
    )
    for i in range(3):
        positive = _seed_url(
            db,
            host=f"positive{i}.example",
            path="/p",
            topic_score=0,
            capture_id=1210 + i,
        )
        background = _seed_url(
            db,
            host=f"background{i}.example",
            path="/b",
            topic_score=100,
            capture_id=1220 + i,
        )
        texts[1210 + i] = f"rosarium human positive document {i}"
        texts[1220 + i] = f"checkout unrelated background document {i}"
        db.add(TopicPageLabelRecord(url_id=positive.id, label=TopicPageLabel.STRONG))
        db.add(
            TopicPageLabelRecord(url_id=background.id, label=TopicPageLabel.IRRELEVANT)
        )
    db.commit()

    evidence = mine_topic_terms_from_content(
        db,
        parameters=_PARAMS,
        text_loader=_loader(texts),
    )

    assert evidence["positive_documents"] == 4
    assert evidence["background_documents"] == 4
    assert evidence["human_strong_documents"] == 4
    assert evidence["human_irrelevant_documents"] == 4
    assert "duplicate_documents" not in evidence
    assert "simhash_shadow" not in evidence


def test_corpus_not_ready_does_not_append_negative_pending_run(db) -> None:
    original = {
        "profile": "content-term-mining-v5",
        "runs": [{"run_id": "existing", "qualified": True}],
        "review_ready": False,
    }
    db.add(
        TopicTermCandidate(
            term="rosarium",
            status=TopicTermStatus.PENDING,
            evidence_json=original,
        )
    )
    _seed_url(db, host="empty.example", path="/", topic_score=90, capture_id=1300)

    evidence = mine_topic_terms_from_content(
        db,
        parameters=_PARAMS,
        text_loader=_loader({}),
    )

    row = (
        db.query(TopicTermCandidate).filter(TopicTermCandidate.term == "rosarium").one()
    )
    assert evidence["corpus_ready"] is False
    assert evidence["candidate_confidence"] == 0.0
    assert row.evidence_json == original


def test_pending_term_outside_top_k_remains_qualified(db) -> None:
    db.add(
        TopicTermCandidate(
            term="zeta",
            status=TopicTermStatus.PENDING,
            evidence_json={},
        )
    )
    db.commit()
    texts: dict[int, str] = {}
    for i in range(4):
        _seed_url(
            db, host=f"topic{i}.example", path="/p", topic_score=90, capture_id=1400 + i
        )
        texts[1400 + i] = f"marimite alpha beta zeta topic{i}"
        _seed_url(
            db, host=f"noise{i}.example", path="/b", topic_score=5, capture_id=1410 + i
        )
        texts[1410 + i] = f"unrelated checkout background{i}"

    mine_topic_terms_from_content(
        db,
        parameters=TermMiningParameters(min_positive_doc_freq=3, top_k=1),
        text_loader=_loader(texts),
    )

    row = db.query(TopicTermCandidate).filter(TopicTermCandidate.term == "zeta").one()
    run = row.evidence_json["runs"][-1]
    assert run["outcome_reason"] == OUTSIDE_TOP_K
    assert run["qualified"] is True
    assert run["selected"] is False


def test_fixed_folds_only_fallback_after_same_contract_high_overlap(db) -> None:
    term = MinedTerm(
        term="rosarium",
        kind="word",
        score=2.0,
        positive_doc_freq=30,
        background_doc_freq=0,
        positive_occurrences=30,
        background_occurrences=0,
        boundary_entropy=float("inf"),
        internal_cohesion=float("inf"),
        positive_doc_rate=1.0,
        background_doc_rate=0.0,
        document_rate_lift=20.0,
        qualified_fold_count=3,
        eligible_fold_count=3,
        fixed_fold_stable=True,
    )
    outcome = TermMiningOutcome(
        term=term.term,
        kind=term.kind,
        reason="selected",
        qualified=True,
        selected=True,
        evidence=term,
    )
    report = MiningReport(
        corpus_ready=True,
        positive_documents=30,
        background_documents=30,
        first_pass_candidate_count=1,
        second_pass_candidate_count=0,
        selected_terms=(term,),
        outcomes=(outcome,),
        outcome_reason_counts=(("selected", 1),),
    )
    snapshot = LexiconSnapshot(
        generation="lex-test",
        digest="snapshot-digest",
        normalization_version="test",
        matcher_version="test",
        candidate_generator_version="test",
        approved_terms=(),
    )

    _upsert_candidates(
        db,
        report,
        [term],
        run_id="first",
        contract_digest="old-contract",
        snapshot=snapshot,
        capture_window_digest="window-one",
        window_sample=("a", "b", "c"),
    )
    row = (
        db.query(TopicTermCandidate).filter(TopicTermCandidate.term == "rosarium").one()
    )
    assert row.evidence_json["review_ready"] is False
    assert row.evidence_json["fixed_fold_fallback"] is False

    _upsert_candidates(
        db,
        report,
        [term],
        run_id="second",
        contract_digest="current-contract",
        snapshot=snapshot,
        capture_window_digest="window-two",
        window_sample=("a", "b", "c"),
    )

    run = row.evidence_json["runs"][-1]
    assert run["contract_digest"] == "current-contract"
    assert run["independent"] is True
    assert run["independence_basis"] == "low_overlap"
    assert row.evidence_json["fixed_fold_fallback"] is False
    assert row.evidence_json["review_ready"] is False

    _upsert_candidates(
        db,
        report,
        [term],
        run_id="third",
        contract_digest="current-contract",
        snapshot=snapshot,
        capture_window_digest="window-three",
        window_sample=("a", "b", "c"),
    )

    run = row.evidence_json["runs"][-1]
    assert run["independent"] is False
    assert run["independence_basis"] == "high_overlap"
    assert row.evidence_json["fixed_fold_fallback"] is True
    assert row.evidence_json["stability_basis"] == "fixed_folds"
    assert row.evidence_json["review_ready"] is True


def test_lexicon_generation_changes_when_same_size_vocabulary_changes() -> None:
    first = TopicProfile(
        canonical_name="topic",
        aliases=(),
        transliterations=(),
        negative_terms=(),
        seed_urls=(),
        approved_terms=("alpha",),
    )
    second = TopicProfile(
        canonical_name="topic",
        aliases=(),
        transliterations=(),
        negative_terms=(),
        seed_urls=(),
        approved_terms=("beta",),
    )

    first_snapshot = _lexicon_snapshot(first)
    second_snapshot = _lexicon_snapshot(second)

    assert first_snapshot.generation != second_snapshot.generation
    assert first_snapshot.digest != second_snapshot.digest
    params = TermMiningParameters()
    assert _stability_contract_digest(first_snapshot, params) == (
        _stability_contract_digest(first_snapshot, params)
    )
    assert _stability_contract_digest(first_snapshot, params) != (
        _stability_contract_digest(second_snapshot, params)
    )
    assert _stability_contract_digest(first_snapshot, params) != (
        _stability_contract_digest(
            first_snapshot,
            TermMiningParameters(min_positive_doc_freq=4),
        )
    )
    assert _stability_contract_digest(first_snapshot, params) != (
        _stability_contract_digest(
            first_snapshot,
            params,
            per_corpus_limit=1000,
        )
    )


def test_run_identity_changes_when_same_capture_is_relabelled(db) -> None:
    texts: dict[int, str] = {}
    positive_rows: list[GetUrl] = []
    for index in range(4):
        row = _seed_url(
            db,
            host=f"positive-relabel-{index}.example",
            path="/topic",
            topic_score=0,
            capture_id=1500 + index,
        )
        positive_rows.append(row)
        texts[1500 + index] = f"rosarium topic document {index}"
        db.add(TopicPageLabelRecord(url_id=row.id, label=TopicPageLabel.STRONG))
    for index in range(4):
        row = _seed_url(
            db,
            host=f"background-relabel-{index}.example",
            path="/noise",
            topic_score=100,
            capture_id=1510 + index,
        )
        texts[1510 + index] = f"checkout unrelated document {index}"
        db.add(TopicPageLabelRecord(url_id=row.id, label=TopicPageLabel.IRRELEVANT))
    db.commit()

    first = mine_topic_terms_from_content(
        db,
        parameters=_PARAMS,
        text_loader=_loader(texts),
    )
    db.add(
        TopicPageLabelRecord(
            url_id=positive_rows[0].id,
            label=TopicPageLabel.IRRELEVANT,
        )
    )
    db.commit()

    second = mine_topic_terms_from_content(
        db,
        parameters=_PARAMS,
        text_loader=_loader(texts),
    )

    row = (
        db.query(TopicTermCandidate).filter(TopicTermCandidate.term == "rosarium").one()
    )
    assert first["run_id"] != second["run_id"]
    assert first["capture_window_digest"] != second["capture_window_digest"]
    assert len(row.evidence_json["runs"]) == 2
    assert row.evidence_json["runs"][-1]["positive_doc_freq"] == 3
    assert row.evidence_json["runs"][-1]["background_doc_freq"] == 1
