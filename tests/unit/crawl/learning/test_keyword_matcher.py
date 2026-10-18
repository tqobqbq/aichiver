from __future__ import annotations

import json
from threading import Event, Thread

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
    assert runtime.candidates()[0]["status"] == "veto"
    runtime.review("watershed", "clear")
    assert runtime.candidates() == []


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


def test_word_change_callback_runs_after_releasing_lexicon_lock():
    runtime = TopicKeywordMatcherRuntime(_profile())
    calls = []

    def changed(previous, current):
        finished = Event()
        worker = Thread(target=lambda: (runtime.to_payload(), finished.set()))
        worker.start()
        assert finished.wait(1), "callback held lexicon lock while entering model owner"
        worker.join()
        calls.append((previous, current))

    runtime.bind_terms_changed(changed)
    runtime.review("watershed", "pin")
    runtime.review("watershed", "veto")
    assert calls == [((), ("watershed",)), (("watershed",), ())]
