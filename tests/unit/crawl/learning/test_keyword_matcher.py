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
        description="Hydrology and river basin archive.",
    )


REFERENCE = ("unrelated discussion",) * 2000


def _runtime(checkpoint_path: Path | None = None, profile: TopicProfile | None = None) -> TopicKeywordMatcherRuntime:
    return TopicKeywordMatcherRuntime(profile or _profile(), reference_texts=REFERENCE, checkpoint_path=checkpoint_path)


def _validate_watershed(runtime: TopicKeywordMatcherRuntime) -> None:
    # 5 diverse positive hosts with varied contexts + anchor `river` so `watershed` stands independently at Tier-A
    texts = [
        "old watershed maps of the river",
        "new watershed survey near river",
        "deep river basin watershed notes",
        "high alpine watershed river guide",
        "wide river valley watershed chart",
    ]
    for idx, text in enumerate(texts, start=1):
        runtime.observe_term_label(text, "strong", apex_key=idx)
    for idx in range(10, 20):
        runtime.observe_term_label("unrelated discussion", "irrelevant", apex_key=idx)


def test_review_pin_veto_and_clear_publish_current_state(tmp_path):
    runtime = _runtime(tmp_path / "lexicon.json")
    assert not runtime.snapshot().match("Watershed").has_positive
    runtime.review("Watershed", "pin")
    assert runtime.snapshot().approved_terms == ("flood plain", "watershed")
    assert runtime.snapshot().description == "Hydrology and river basin archive."
    assert runtime.snapshot().match("Watershed").has_positive
    assert runtime.base_snapshot().approved_terms == ("flood plain",)
    assert runtime.base_snapshot().description == "Hydrology and river basin archive."
    runtime.review("watershed", "veto")
    assert runtime.snapshot() == runtime.base_snapshot()
    assert runtime.candidates()["items"][0]["status"] == "veto"
    runtime.review("watershed", "clear")
    assert runtime.candidates()["items"] == []
    assert runtime.candidates()["candidate_total"] == 0


def test_background_alone_publishes_at_refresh_boundary(monkeypatch):
    runtime = _runtime()
    published = []
    monkeypatch.setattr(runtime, "_publish", lambda: published.append(True))
    for h in range(499):
        runtime.observe_background(f"unrelated page {h}", apex_key=h)
    assert not published
    runtime.observe_background("next unrelated page", apex_key=499)
    assert published == [True]


def test_terms_validated_across_diverse_hosts_enter_two_tier_snapshot_until_vetoed():
    runtime = _runtime()
    runtime.observe_term_label("old watershed maps of the river", "strong", apex_key=1)
    # 1 host is below min_positive_hosts=2 -> completely pending
    assert runtime.snapshot() is runtime.base_snapshot()

    runtime.observe_term_label("new watershed survey near river", "weak", apex_key=2)
    # 2 hosts may enter Tier-B (page context only), NEVER Tier-A link admission yet
    assert runtime.snapshot().approved_terms == runtime.base_snapshot().approved_terms

    _validate_watershed(runtime)
    validated = [row["term"] for row in runtime.candidates(limit=1000)["items"]]
    assert "watershed" in validated
    assert "watershed" in runtime.snapshot().approved_terms
    assert runtime.snapshot().match("old watershed maps").has_positive
    assert runtime.base_snapshot().approved_terms == ("flood plain",)
    assert runtime.status_snapshot()["tier_a_count"] >= 1

    runtime.review("watershed", "veto")
    assert "watershed" not in runtime.snapshot().approved_terms
    assert not runtime.snapshot().match("old watershed maps").has_positive


def test_learned_terms_respect_the_matcher_capacity_and_keep_pins_first():
    runtime = _runtime()
    runtime._learned_limit = 2
    _validate_watershed(runtime)
    runtime.review("manual pin", "pin")

    learned = runtime.snapshot().approved_terms[1:]
    assert len(learned) <= 2 and learned[0] == "manual pin"


def test_candidates_limit_only_undecided_terms_and_report_the_full_total():
    runtime = _runtime()
    # Add two distinct validated terms across 5 hosts
    for idx in range(1, 6):
        runtime.observe_term_label(f"a{idx} watershed river b{idx} estuary c{idx}", "strong", apex_key=idx)
    runtime.review("manual pin", "pin")
    runtime.review("expired veto", "veto")

    result = runtime.candidates(limit=1)

    manual = [row for row in result["items"] if row["status"] in {"pin", "veto"}]
    assert {row["term"] for row in manual} == {"manual pin", "expired veto"}
    assert len(result["items"]) == 3
    assert result["candidate_total"] >= 2
    assert runtime.candidates(limit=0)["items"] == manual
    assert runtime.candidates(limit=0)["candidate_total"] == result["candidate_total"]


def test_manual_decisions_are_bounded(monkeypatch):
    from aichiver.crawl.learning import keyword_matcher

    monkeypatch.setattr(keyword_matcher, "MAX_DECISIONS", 2)
    runtime = _runtime()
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
    original = _runtime(path)
    _validate_watershed(original)
    original.review("northern", "veto")
    original.review("delta", "pin")
    assert path.is_file()
    restored = _runtime(path)
    assert restored.to_payload() == original.to_payload()
    assert restored.snapshot() == original.snapshot()
    assert restored.candidates() == original.candidates()
    assert not list(tmp_path.glob(".lexicon.json.*"))


@pytest.mark.parametrize("text", ["ကမ္ဘာ", "ဘာသာ", "အားကစား", "မင်္ဂလာပါ"])
def test_checkpoint_roundtrip_keeps_pinned_combining_mark_terms(tmp_path, text):
    path = tmp_path / "lexicon.json"
    runtime = _runtime(path)
    runtime.review(text, "pin")
    restored = _runtime(path)
    assert restored.to_payload() == runtime.to_payload()
    assert restored.snapshot() == runtime.snapshot()
    assert restored.snapshot().match(f"river {text} delta").has_positive


def test_changed_profile_preserves_rejected_checkpoint_and_keeps_word_review(tmp_path, caplog):
    path = tmp_path / "lexicon.json"
    original = _runtime(path)
    original.review("watershed", "pin")
    original.review("spam", "veto")
    rejected = path.read_bytes()
    profile = replace(_profile(), approved_terms=("flood plain", "new anchor"))

    restored = _runtime(path, profile)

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
    assert _runtime(path, profile).to_payload() == restored.to_payload()
    assert path.with_name("lexicon.json.rejected").read_bytes() == rejected


@pytest.mark.parametrize("payload", (b"not json", b"\xff", b"{}", b"null", b'{"version":2,"decisions":{}}'))
def test_unreadable_startup_checkpoint_keeps_profile_only_vocabulary(tmp_path, payload):
    path = tmp_path / "lexicon.json"
    path.write_bytes(payload)

    runtime = _runtime(path)

    assert runtime.snapshot() is runtime.base_snapshot()
    assert runtime.snapshot().match("River").has_positive
    assert path.with_name("lexicon.json.rejected").read_bytes() == payload
    assert not path.exists()


def test_checkpoint_read_error_is_archived_before_profile_only_fallback(tmp_path, monkeypatch):
    path = tmp_path / "lexicon.json"
    original = _runtime(path)
    original.review("watershed", "pin")
    rejected = path.read_bytes()
    read_text = Path.read_text

    def fail_read(checkpoint, *args, **kwargs):
        if checkpoint == path:
            raise OSError("checkpoint cannot be read")
        return read_text(checkpoint, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_read)
    restored = _runtime(path)
    assert restored.snapshot() is restored.base_snapshot()
    assert path.with_name("lexicon.json.rejected").read_bytes() == rejected


def test_invalid_refresh_retains_last_published_snapshot(tmp_path):
    path = tmp_path / "lexicon.json"
    runtime = _runtime(path)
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
    runtime = _runtime(path)
    publish = keyword_matcher.atomic_replace_bytes

    def fail(_path, _payload):
        raise OSError("publication failed")

    monkeypatch.setattr(keyword_matcher, "atomic_replace_bytes", fail)
    with pytest.raises(OSError, match="publication failed"):
        runtime.review("watershed", "pin")
    assert not path.exists()
    monkeypatch.setattr(keyword_matcher, "atomic_replace_bytes", publish)
    runtime.flush()
    restored = _runtime(path)
    assert restored.to_payload() == runtime.to_payload()
    assert "watershed" in restored.snapshot().approved_terms


def test_topic_definition_cannot_be_silently_redefined_by_word_review():
    runtime = _runtime()
    with pytest.raises(ValueError, match="topic profile"):
        runtime.review("river", "veto")
    assert runtime.snapshot() is runtime.base_snapshot()


def test_irrelevant_labels_feed_hard_negative_contrast_and_mine_disambiguators(tmp_path):
    path = tmp_path / "lexicon.json"
    runtime = _runtime(path)
    for host in range(1, 10):
        runtime.observe_term_label("Unrelated shopify storefront checkout page", "irrelevant", apex_key=host)

    payload = runtime.to_payload()["term_evidence"]
    assert payload["exposure"] == 0
    assert payload["neg_exposure"] == 9
    assert "shopify" in runtime.snapshot().negative_terms
    assert path.exists()


def test_term_label_evidence_is_persisted_and_a_veto_keeps_the_term_out(tmp_path):
    path = tmp_path / "lexicon.json"
    runtime = _runtime(path)
    before = runtime.snapshot()
    runtime.observe_term_label("Watershed northern expedition", "strong", apex_key=1)
    assert runtime.snapshot() is before
    assert runtime.candidates()["candidate_total"] == 0
    assert runtime.candidates()["pending_total"] > 0
    assert all(row["positive_exposure"] == 0 for row in runtime.candidates()["pending_items"])
    restored = _runtime(path)
    assert restored.candidates() == runtime.candidates()
    runtime.review("watershed", "veto")
    runtime.observe_term_label("watershed", "strong", apex_key=2)
    assert "watershed" not in runtime.to_payload()["term_evidence"]["terms"]
    with pytest.raises(ValueError, match="categorical"):
        runtime.observe_term_label("watershed", "abstain")


def test_downweighted_generic_approved_term_is_blocked_from_link_admission():
    from aichiver.keyword_matcher import KeywordMatcherSnapshot

    snap = KeywordMatcherSnapshot(
        version="v3",
        primary_terms=("marimite",),
        approved_terms=("lillian", "yuri"),
        term_weights=(("lillian", 1.2), ("yuri", 0.15)),
    )
    assert snap.match("lillian campus").has_positive
    assert not snap.match("generic yuri manga").has_positive
    assert snap.match("marimite yuri").primary_hits == ("marimite",)
