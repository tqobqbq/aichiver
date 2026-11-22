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


def _validate_watershed(runtime: TopicKeywordMatcherRuntime) -> None:
    for _ in range(3):
        runtime.observe_term_label("Watershed northern expedition", "strong")
    for _ in range(20):
        runtime.observe_term_label("unrelated discussion", "irrelevant")


def test_review_pin_veto_and_clear_publish_current_state(tmp_path):
    runtime = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=tmp_path / "lexicon.json")
    assert not runtime.snapshot().match("Watershed").has_positive
    runtime.review("Watershed", "pin")
    assert runtime.snapshot().approved_terms == ("flood plain", "watershed")
    assert runtime.snapshot().match("Watershed").has_positive
    assert runtime.base_snapshot().approved_terms == ("flood plain",)
    runtime.review("watershed", "veto")
    assert runtime.snapshot() == runtime.base_snapshot()
    assert runtime.candidates()["items"][0]["status"] == "veto"
    runtime.review("watershed", "clear")
    assert runtime.candidates()["items"] == []
    assert runtime.candidates()["candidate_total"] == 0


def test_terms_validated_by_later_labels_are_enabled_until_vetoed():
    runtime = TopicKeywordMatcherRuntime(_profile())
    for _ in range(3):
        runtime.observe_term_label("Watershed northern expedition", "strong")
    # Positive hits alone are pending: nothing contrasts them yet.
    assert runtime.snapshot() is runtime.base_snapshot()
    for _ in range(20):
        runtime.observe_term_label("unrelated discussion", "irrelevant")

    validated = [row["term"] for row in runtime.candidates(limit=1000)["items"]]
    assert "watershed" in validated
    assert runtime.snapshot().approved_terms == ("flood plain", *validated)
    assert runtime.snapshot().match("old watershed maps").has_positive
    assert runtime.base_snapshot().approved_terms == ("flood plain",)
    assert runtime.status_snapshot()["learned_count"] == len(validated)

    runtime.review("watershed", "veto")
    assert "watershed" not in runtime.snapshot().approved_terms
    assert not runtime.snapshot().match("old watershed maps").has_positive


def test_learned_terms_respect_the_matcher_capacity_and_keep_pins_first():
    runtime = TopicKeywordMatcherRuntime(_profile())
    runtime._learned_limit = 2
    _validate_watershed(runtime)
    runtime.review("manual pin", "pin")

    learned = runtime.snapshot().approved_terms[1:]
    assert len(learned) == 2 and learned[0] == "manual pin"


def test_candidates_limit_only_undecided_terms_and_report_the_full_total():
    runtime = TopicKeywordMatcherRuntime(_profile())
    _validate_watershed(runtime)
    runtime.review("manual pin", "pin")
    runtime.review("expired veto", "veto")

    result = runtime.candidates(limit=1)

    manual = [row for row in result["items"] if row["status"] in {"pin", "veto"}]
    assert {row["term"] for row in manual} == {"manual pin", "expired veto"}
    assert len(result["items"]) == 3
    assert result["candidate_total"] > 1
    assert runtime.candidates(limit=0)["items"] == manual
    assert runtime.candidates(limit=0)["candidate_total"] == result["candidate_total"]


def test_manual_decisions_are_bounded(monkeypatch):
    from aichiver.crawl.learning import keyword_matcher

    monkeypatch.setattr(keyword_matcher, "MAX_DECISIONS", 2)
    runtime = TopicKeywordMatcherRuntime(_profile())
    runtime.review("one", "pin")
    runtime.review("two", "veto")
    with pytest.raises(ValueError, match="capacity"):
        runtime.review("three", "pin")
    runtime.review("two", "clear")
    runtime.review("three", "pin")
    with pytest.raises(ValueError, match="pin, veto or clear"):
        runtime.review("four", "approve")
    with pytest.raises(ValueError, match="line break"):
        runtime.review("two\nlines", "pin")


def test_checkpoint_restores_decisions_and_evidence(tmp_path):
    path = tmp_path / "lexicon.json"
    original = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    _validate_watershed(original)
    original.review("northern", "veto")
    original.review("delta", "pin")
    assert path.is_file()
    restored = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    assert restored.to_payload() == original.to_payload()
    assert restored.snapshot() == original.snapshot()
    assert restored.candidates() == original.candidates()
    assert not list(tmp_path.glob(".lexicon.json.*"))


@pytest.mark.parametrize("text", ["ကမ္ဘာ", "ဘာသာ", "အားကစား", "မင်္ဂလာပါ"])
def test_checkpoint_roundtrip_keeps_pinned_combining_mark_terms(tmp_path, text):
    path = tmp_path / "lexicon.json"
    runtime = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    runtime.review(text, "pin")
    restored = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    assert restored.to_payload() == runtime.to_payload()
    assert restored.snapshot() == runtime.snapshot()
    assert restored.snapshot().match(f"river {text} delta").has_positive


def test_changed_profile_preserves_rejected_checkpoint_and_keeps_word_review(tmp_path, caplog):
    path = tmp_path / "lexicon.json"
    original = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    original.review("watershed", "pin")
    original.review("spam", "veto")
    rejected = path.read_bytes()
    profile = replace(_profile(), approved_terms=("flood plain", "new anchor"))

    restored = TopicKeywordMatcherRuntime(profile, checkpoint_path=path)

    assert path.with_name("lexicon.json.rejected").read_bytes() == rejected
    assert not path.exists()
    assert restored.snapshot() is restored.base_snapshot()
    assert restored.snapshot().approved_terms == profile.approved_terms
    assert restored.candidates()["items"] == []
    assert restored.candidates()["candidate_total"] == 0
    assert str(path) in caplog.text
    assert "different topic or policy" in caplog.text
    restored.review("fresh term", "pin")
    assert restored.snapshot().approved_terms == (*profile.approved_terms, "fresh term")
    assert TopicKeywordMatcherRuntime(profile, checkpoint_path=path).to_payload() == restored.to_payload()
    assert path.with_name("lexicon.json.rejected").read_bytes() == rejected


@pytest.mark.parametrize("payload", (b"not json", b"\xff", b"{}", b"null", b'{"version":1,"decisions":{}}'))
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
    publish = keyword_matcher.atomic_replace_bytes

    def fail(_path, _payload):
        raise OSError("publication failed")

    monkeypatch.setattr(keyword_matcher, "atomic_replace_bytes", fail)
    with pytest.raises(OSError, match="publication failed"):
        runtime.review("watershed", "pin")
    assert not path.exists()
    monkeypatch.setattr(keyword_matcher, "atomic_replace_bytes", publish)
    runtime.flush()
    restored = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    assert restored.to_payload() == runtime.to_payload()
    assert "watershed" in restored.snapshot().approved_terms


def test_topic_definition_cannot_be_silently_redefined_by_word_review():
    runtime = TopicKeywordMatcherRuntime(_profile())
    with pytest.raises(ValueError, match="topic profile"):
        runtime.review("river", "veto")
    assert runtime.snapshot() is runtime.base_snapshot()


def test_unchanged_vocabulary_reuses_snapshot_but_checkpoints_new_evidence(tmp_path):
    path = tmp_path / "lexicon.json"
    runtime = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    before = runtime.snapshot()
    runtime.observe_term_label("Unrelated category page", "irrelevant")

    assert runtime.snapshot() is before
    assert runtime.to_payload()["term_evidence"]["exposure"] == [0, 1]
    assert TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path).to_payload() == runtime.to_payload()


def test_term_label_evidence_is_persisted_and_a_veto_keeps_the_term_out(tmp_path):
    path = tmp_path / "lexicon.json"
    runtime = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    before = runtime.snapshot()
    runtime.observe_term_label("Watershed northern expedition", "strong")
    assert runtime.snapshot() is before
    assert runtime.candidates()["candidate_total"] == 0
    assert runtime.candidates()["pending_total"] > 0
    assert all(row["positive_exposure"] == 0 for row in runtime.candidates()["pending_items"])
    restored = TopicKeywordMatcherRuntime(_profile(), checkpoint_path=path)
    assert restored.candidates() == runtime.candidates()
    runtime.review("watershed", "veto")
    runtime.observe_term_label("watershed", "strong")
    assert "watershed" not in runtime.to_payload()["term_evidence"]["terms"]
    with pytest.raises(ValueError, match="categorical"):
        runtime.observe_term_label("watershed", "abstain")
