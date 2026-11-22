from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.learning.topic.profile import TopicProfile, TopicSeedUrl


def _profile() -> TopicProfile:
    return TopicProfile(
        canonical_name="River Archive", aliases=("River",), transliterations=(),
        negative_terms=("casino",), seed_urls=(TopicSeedUrl("https://river.test/"),),
        approved_terms=("flood plain",),
    )


def test_learning_publishes_neutral_domain_words_without_changing_teacher():
    runtime = TopicKeywordMatcherRuntime(_profile())
    before = runtime.snapshot()
    for _ in range(4):
        runtime.observe("Watershed northern expedition", (0.8, 0.1, 0.1))
    after = runtime.snapshot()
    assert "watershed" in after.domain_terms
    assert "watershed" not in after.approved_terms
    assert before.domain_terms == ()
    assert runtime.base_snapshot() is before
    assert runtime.base_snapshot().approved_terms == ("flood plain",)


def test_review_pin_veto_and_clear_publish_current_state(tmp_path):
    runtime = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=tmp_path / "lexicon.json")
    runtime.review("Watershed", "pin")
    assert runtime.snapshot().domain_terms == ("watershed",)
    assert runtime.snapshot().match("Watershed").domain_hits == ("watershed",)
    assert not runtime.snapshot().match("Watershed").has_positive
    runtime.review("watershed", "veto")
    assert runtime.snapshot().domain_terms == ()
    assert runtime.candidates()["items"][0]["status"] == "veto"
    runtime.review("watershed", "clear")
    assert runtime.candidates()["items"] == []
    assert runtime.candidates()["candidate_total"] == 0


def test_candidates_limit_only_undecided_terms_and_report_the_full_total():
    runtime = TopicKeywordMatcherRuntime(_profile())
    for _ in range(3):
        runtime.observe_term_label("Watershed northern expedition", "strong")
    for _ in range(20):
        runtime.observe_term_label("unrelated discussion", "irrelevant")
    runtime.review("manual pin", "pin")
    runtime.review("expired veto", "veto")

    result = runtime.candidates(limit=1)

    manual = [row for row in result["items"] if row["status"] in {"pin", "veto"}]
    assert {row["term"] for row in manual} == {"manual pin", "expired veto"}
    assert len(result["items"]) == 3
    assert result["candidate_total"] > 1
    assert runtime.candidates(limit=0)["items"] == manual
    assert runtime.candidates(limit=0)["candidate_total"] == result["candidate_total"]


def test_checkpoint_restores_current_aggregate_state(tmp_path):
    path = tmp_path / "lexicon.json"
    original = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    original.observe("Watershed northern expedition", (0.8, 0.1, 0.1))
    original.review("watershed", "pin")
    assert path.is_file()
    restored = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    assert restored.to_payload() == original.to_payload()
    assert restored.snapshot() == original.snapshot()
    assert not list(tmp_path.glob(".lexicon.json.*"))


@pytest.mark.parametrize("text", ["ကမ္ဘာ", "ဘာသာ", "အားကစား", "မင်္ဂလာပါ"])
def test_checkpoint_roundtrip_keeps_learned_combining_mark_terms(tmp_path, text):
    path = tmp_path / "lexicon.json"
    runtime = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    for _ in range(4):
        runtime.observe(text, (0.0, 0.0, 1.0), labeled=True)
    assert any(not any(char.isalnum() for char in term) for term in runtime.to_payload()["terms"])
    runtime.flush()
    restored = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    assert restored.to_payload() == runtime.to_payload()
    assert restored.snapshot() == runtime.snapshot()
    for value in (runtime, restored):
        value.observe(text + " river", (0.8, 0.1, 0.1), labeled=True)
    assert restored.to_payload() == runtime.to_payload()
    assert restored.snapshot() == runtime.snapshot()


@pytest.mark.parametrize("change", ("profile", "parameters"))
def test_incompatible_startup_preserves_rejected_checkpoint_and_keeps_word_review(tmp_path, caplog, change):
    from aichiver.learning.topic.streaming_lexicon import LexiconParameters

    path = tmp_path / "lexicon.json"
    original = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    original.review("watershed", "pin")
    original.review("spam", "veto")
    rejected = path.read_bytes()
    profile = replace(_profile(), approved_terms=("flood plain", "new anchor")) if change == "profile" else _profile()
    parameters = replace(LexiconParameters(), active_limit=20) if change == "parameters" else None

    restored = TopicKeywordMatcherRuntime(profile, checkpoint_path=path, parameters=parameters)

    assert path.with_name("lexicon.json.rejected").read_bytes() == rejected
    assert not path.exists()
    assert restored.snapshot() is restored.base_snapshot()
    assert restored.snapshot().domain_terms == ()
    assert restored.snapshot().approved_terms == profile.approved_terms
    assert restored.candidates()["items"] == []
    assert restored.candidates()["candidate_total"] == 0
    assert restored.to_payload()["observations"] == 0
    assert str(path) in caplog.text
    assert "different topic or policy" in caplog.text
    restored.review("fresh term", "pin")
    assert restored.snapshot().domain_terms == ("fresh term",)
    assert TopicKeywordMatcherRuntime(profile, checkpoint_path=path, parameters=parameters).to_payload() == restored.to_payload()
    assert path.with_name("lexicon.json.rejected").read_bytes() == rejected


@pytest.mark.parametrize("payload", (b"not json", b"\xff", b"{}", b"null"))
def test_unreadable_startup_checkpoint_keeps_profile_only_vocabulary(tmp_path, payload):
    path = tmp_path / "lexicon.json"
    path.write_bytes(payload)

    runtime = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)

    assert runtime.snapshot() is runtime.base_snapshot()
    assert runtime.snapshot().match("River").has_positive
    assert path.with_name("lexicon.json.rejected").read_bytes() == payload
    assert not path.exists()


def test_checkpoint_read_error_is_archived_before_profile_only_fallback(tmp_path, monkeypatch):
    path = tmp_path / "lexicon.json"
    original = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    original.review("watershed", "pin")
    rejected = path.read_bytes()
    read_text = Path.read_text

    def fail_read(checkpoint, *args, **kwargs):
        if checkpoint == path:
            raise OSError("checkpoint cannot be read")
        return read_text(checkpoint, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_read)
    restored = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    assert restored.snapshot() is restored.base_snapshot()
    assert path.with_name("lexicon.json.rejected").read_bytes() == rejected


def test_invalid_refresh_retains_last_published_snapshot(tmp_path):
    path = tmp_path / "lexicon.json"
    runtime = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    runtime.review("watershed", "pin")
    before = runtime.snapshot()
    payload = json.loads(path.read_text())
    payload["version"] = -1
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="unsupported"):
        runtime.refresh()
    assert runtime.snapshot() is before


def test_failed_checkpoint_publication_remains_dirty_and_can_retry(tmp_path, monkeypatch):
    from aichiver.crawl.learning import keyword_matcher

    path = tmp_path / "lexicon.json"
    runtime = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    runtime.observe("Watershed northern expedition", (0.8, 0.1, 0.1))
    publish = keyword_matcher.atomic_replace_bytes

    def fail(_path, _payload):
        raise OSError("publication failed")

    monkeypatch.setattr(keyword_matcher, "atomic_replace_bytes", fail)
    with pytest.raises(OSError, match="publication failed"):
        runtime.flush()
    monkeypatch.setattr(keyword_matcher, "atomic_replace_bytes", publish)
    runtime.flush()
    restored = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    assert restored.to_payload() == runtime.to_payload()


def test_topic_definition_cannot_be_silently_redefined_by_word_review():
    runtime = TopicKeywordMatcherRuntime(_profile())
    with pytest.raises(ValueError, match="topic profile"):
        runtime.review("river", "veto")
    assert runtime.snapshot() is runtime.base_snapshot()


def test_unchanged_vocabulary_reuses_snapshot_but_checkpoints_new_observations(tmp_path):
    path = tmp_path / "lexicon.json"
    runtime = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    before = runtime.snapshot()
    runtime.observe("Watershed northern expedition", (0.8, 0.1, 0.1))

    assert runtime.snapshot() is before
    assert runtime.to_payload()["observations"] == 1
    runtime.flush()
    assert TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path).to_payload() == runtime.to_payload()


def test_soft_and_fast_word_statistics_are_not_topic_candidate_evidence():
    runtime = TopicKeywordMatcherRuntime(_profile())
    for _ in range(3):
        runtime.observe("Watershed northern expedition", (1., 0., 0.), labeled=True)
        runtime.observe("Unrelated category", (0., 0., 1.))
    assert runtime.to_payload()["observations"] == 6
    assert runtime.candidates()["items"] == []
    assert runtime.candidates()["pending_items"] == []
    assert runtime.candidates()["evidence"]["positive_observations"] == 0


def test_term_label_uses_separate_persisted_evidence_without_changing_page_vocabulary(tmp_path):
    path = tmp_path / "lexicon.json"
    runtime = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    before = runtime.snapshot()
    runtime.observe_term_label("Watershed northern expedition", "strong")
    assert runtime.snapshot() is before
    assert runtime.to_payload()["observations"] == 0
    assert runtime.candidates()["candidate_total"] == 0
    assert runtime.candidates()["pending_total"] > 0
    assert all(row["positive_exposure"] == 0 for row in runtime.candidates()["pending_items"])
    restored = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    assert restored.candidates() == runtime.candidates()
    runtime.review("watershed", "veto")
    runtime.observe_term_label("watershed", "strong")
    assert "watershed" not in runtime.to_payload()["term_evidence"]["terms"]


def test_old_checkpoint_keeps_word_state_but_starts_candidate_evidence_empty(tmp_path):
    path = tmp_path / "lexicon.json"
    runtime = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    runtime.observe("Watershed northern expedition", (1., 0., 0.), labeled=True)
    runtime.review("watershed", "pin")
    old = runtime.to_payload()
    old.pop("term_evidence")
    path.write_text(json.dumps(old))
    restored = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    assert restored.to_payload()["terms"] == old["terms"]
    assert restored.snapshot() == runtime.snapshot()
    assert restored.candidates()["candidate_total"] == 0
    assert restored.candidates()["pending_total"] == 0
    row = restored.candidates()["items"][0]
    assert row["status"] == "pin"
    assert row["evidence_status"] == "unobserved"
    assert row["positive_rate"] is None
