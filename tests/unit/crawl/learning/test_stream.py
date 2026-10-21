from types import SimpleNamespace
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event, Lock
from time import monotonic

import pytest

from site_package_sdk import LearningPrediction

from aichiver.crawl.learning.providers import PageLabelChoice, PageLabelProviderClosed, human_page_label_decision
from aichiver.crawl.learning.stream import AdaptiveLabelPriority, FastFeedbackLearner
import aichiver.crawl.learning.stream as stream_module
from aichiver.infra.process.tree import AuthoringProcessCancelled
from aichiver.learning.topic.features import extract_page_features


def test_priority_keeps_original_scoring_and_reacts_to_drift():
    sampler = AdaptiveLabelPriority()
    confident = (0.99, 0.005, 0.005)
    assert sampler.score(confident, trust=1) == 1
    for _ in range(2000):
        sampler.observe(confident, (1, 0, 0))
    assert sampler.score(confident, trust=1) == 0.02
    for _ in range(5):
        sampler.observe(confident, (0, 0, 1))
    assert sampler.score(confident, trust=1) > 0.2
    assert sampler.score(confident, trust=1, novelty=0.8) >= 0.8


class _Session:
    def __init__(self, state):
        self.state = state

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get(self, *args):
        return self.state

    def commit(self):
        pass


def _learner(tmp_path, *, provider=None, trust=0.8, concurrency=1):
    from unittest.mock import patch

    features = extract_page_features('<article><p>Open source multilingual tokenization learns useful domain phrases from streaming content.</p></article>')
    prediction = LearningPrediction(0.7, 0.8, trust, 'lineage', 3, 'contract', 0,
                                    (0.5, 0.2, 0.3), (0.5, 0.2, 0.3))
    updates, settlements, labels, words = [], [], [], []
    state = SimpleNamespace(learning_capture_id=None)
    learning = SimpleNamespace(
        mode=SimpleNamespace(updates=True), predict_page=lambda _: prediction,
        page_feature_novelty=lambda _: 0.0,
        record_page_label=lambda *a, **kw: updates.append((a, kw)),
        finish_fast_observation=lambda *a: settlements.append(a),
        sync_lexicon_features=lambda *a: None,
    )
    matcher = SimpleNamespace(
        snapshot=lambda: SimpleNamespace(domain_terms=()),
        observe=lambda *a, **kw: words.append((a, kw)),
        update_fusion=lambda *a, **kw: None, flush=lambda: None,
    )
    review = SimpleNamespace(
        page_evidence=lambda *a, **kw: SimpleNamespace(capture_id=42, features=features),
        record_page_label=lambda *a, **kw: labels.append(kw),
    )
    lock_patch = patch("aichiver.crawl.learning.stream.lock_get_url_state_and_latest_capture", lambda db, url_id: (state, 42))
    lock_patch.start()
    if provider is not None and not hasattr(provider, 'concurrency_limit'):
        provider.concurrency_limit = lambda: concurrency
    learner = FastFeedbackLearner(
        learning=learning, matcher=matcher, review=review,
        sessions=lambda: _Session(state), provider=provider,
        checkpoint_path=tmp_path / 'sampling.json',
    )
    original_close = learner.close
    def close():
        original_close()
        lock_patch.stop()
    learner.close = close
    return learner, features, state, updates, settlements, labels, words


def test_unlabeled_fast_page_updates_words_and_link_but_not_page_head(tmp_path):
    learner, features, state, updates, settlements, labels, words = _learner(tmp_path)
    try:
        learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
        assert state.learning_capture_id == 42
        assert not updates and not labels
        assert len(words) == len(settlements) == 1
        assert words[0][0][1] == (0.5, 0.2, 0.3)
        assert words[0][1] == {'labeled': False, 'weight': 0.8}
        assert not settlements[0][1].authoritative
    finally:
        learner.close()


@pytest.mark.parametrize("capture_id", [41, 42])
def test_returned_page_features_skip_archive_read_and_still_require_current_capture(tmp_path, capture_id):
    learner, features, state, updates, settlements, labels, words = _learner(tmp_path)
    learner.review.page_evidence = lambda *args, **kwargs: pytest.fail("returned features were re-extracted from archive")
    try:
        learner.observe_fast(SimpleNamespace(url_id=7), None, capture_id, features)
        assert state.learning_capture_id == (42 if capture_id == 42 else None)
        assert len(words) == len(settlements) == int(capture_id == 42)
        assert not updates and not labels
    finally:
        learner.close()


def test_reusing_current_label_does_not_inflate_page_annotation_support(tmp_path):
    from aichiver.page_reward import PageRewardObservation, PageRewardSource
    learner, _, _, updates, settlements, _, words = _learner(tmp_path)
    inherited = PageRewardObservation(1.0, 1.0, PageRewardSource.HUMAN, class_probabilities=(1.0, 0.0, 0.0))
    try:
        learner.observe_fast(SimpleNamespace(url_id=7), inherited, 42)
        learner.observe_fast(SimpleNamespace(url_id=7), inherited, 42)
        assert not updates
        assert learner.priority.labels == 0
        assert len(words) == len(settlements) == 2
        assert all(not call[1]['labeled'] for call in words)
        assert all(call[1] is inherited for call in settlements)
    finally:
        learner.close()


def test_cold_unlabeled_page_still_learns_word_form(tmp_path):
    learner, _, _, updates, settlements, _, words = _learner(tmp_path, trust=0)
    try:
        learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
        assert not updates and not settlements
        assert len(words) == 1 and words[0][1]['weight'] == 0
    finally:
        learner.close()


def test_short_valid_navigation_page_learns_words_without_requesting_label(tmp_path):
    def forbidden(_):
        raise AssertionError("short evidence should not request an independent label")
    learner, _, _, updates, _, labels, words = _learner(tmp_path, provider=SimpleNamespace(label=forbidden))
    features = extract_page_features("<nav>目录 首页 下一页</nav>")
    learner.review.page_evidence = lambda *a, **kw: SimpleNamespace(capture_id=42, features=features)
    try:
        learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
        learner._queue.join()
        assert not updates and not labels
        assert len(words) == 1
    finally:
        learner.close()


def test_async_label_consumes_frozen_event_once_and_does_not_notify_twice(tmp_path):
    provider = SimpleNamespace(label=lambda req: human_page_label_decision(PageLabelChoice.WEAK))
    learner, _, _, updates, settlements, labels, words = _learner(tmp_path, provider=provider)
    try:
        learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
        learner._queue.join()
        assert len(updates) == len(settlements) == len(labels) == len(words) == 1
        assert labels[0]['notify_learning'] is False
        assert labels[0]['expected_capture_id'] == 42
        assert updates[0][0][1] == (0, 1, 0)
        assert words[0][1]['labeled'] is True
        assert settlements[0][1].value == 1
    finally:
        learner.close()


def test_provider_failure_falls_back_to_soft_observation(tmp_path):
    def fail(_):
        raise RuntimeError('provider unavailable')
    learner, _, _, updates, settlements, labels, words = _learner(tmp_path, provider=SimpleNamespace(label=fail))
    try:
        learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
        learner._queue.join()
        assert not updates and not labels
        assert len(words) == len(settlements) == 1
        assert not words[0][1]['labeled']
        status = learner.status_snapshot()
        assert status['state'] == 'degraded'
        assert status['label_failures'] == 1
        assert status['last_label_error'] == {'kind': 'RuntimeError', 'category': None}
    finally:
        learner.close()


def test_label_health_records_safe_failure_details_and_recovers_after_success(tmp_path):
    from aichiver.authoring.llm import LLMError, TurnMetrics
    from aichiver.crawl.learning.providers import ProviderDecisionError

    def fail(_):
        cause = LLMError('provider output containing private credentials', metrics=TurnMetrics(
            adapter='codex', model='test', effort='low', elapsed_seconds=0.1,
            failure_category='invalid_request',
        ))
        raise ProviderDecisionError('request containing private page text') from cause

    provider = SimpleNamespace(label=fail)
    learner, _, _, updates, settlements, labels, words = _learner(tmp_path, provider=provider)
    try:
        assert learner.status_snapshot()['state'] == 'ready'
        for _ in range(2):
            learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
            learner._queue.join()
        status = learner.status_snapshot()
        assert status['state'] == 'degraded'
        assert status['label_failures'] == 2
        assert status['last_label_error'] == {
            'kind': 'ProviderDecisionError', 'category': 'invalid_request',
        }
        assert 'private' not in repr(status)
        assert not updates and not labels
        assert len(words) == len(settlements) == 2

        provider.label = lambda _: human_page_label_decision(PageLabelChoice.WEAK)
        learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
        learner._queue.join()
        recovered = learner.status_snapshot()
        assert recovered['state'] == 'ready'
        assert recovered['label_failures'] == 2
        assert recovered['last_label_error'] == status['last_label_error']
        assert recovered['independent_labels'] == 1
        assert len(updates) == len(labels) == 1
    finally:
        learner.close()
    assert learner.status_snapshot()['state'] == 'stopped'


def test_manual_independent_callback_updates_current_state_without_sample_files(tmp_path):
    learner, features, _, updates, _, _, words = _learner(tmp_path)
    try:
        decision = human_page_label_decision(PageLabelChoice.STRONG)
        learner.observe_label(7, features, decision)
        assert len(updates) == len(words) == 1
        assert not list(tmp_path.iterdir())
    finally:
        learner.close()
    assert set(__import__('json').loads((tmp_path / 'sampling.json').read_text())) == {'labels', 'fast_error', 'slow_error'}


def test_async_learning_failure_is_visible_without_replaying_partial_updates(tmp_path, monkeypatch):
    provider = SimpleNamespace(label=lambda _: human_page_label_decision(PageLabelChoice.WEAK))
    learner, _, _, updates, settlements, labels, words = _learner(tmp_path, provider=provider)
    observe = learner.matcher.observe
    fusions, attempts = [], []
    learner.matcher.update_fusion = lambda *a, **kw: fusions.append((a, kw))

    def fail(*args, **kwargs):
        attempts.append((args, kwargs))
        raise IndexError('private page text and credentials')

    learner.matcher.observe = fail
    try:
        learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
        learner._queue.join()
        failed = learner.status_snapshot()
        assert failed['state'] == 'degraded'
        assert failed['learning_failures'] == 1
        assert failed['last_learning_error'] == {'kind': 'IndexError'}
        assert failed['label_failures'] == 0
        assert 'private' not in repr(failed)
        assert len(updates) == len(labels) == len(fusions) == len(attempts) == failed['independent_labels'] == 1
        assert not words and not settlements

        learner.matcher.observe = observe
        learner.observe_fast(SimpleNamespace(url_id=8), None, 42)
        learner._queue.join()
        recovered = learner.status_snapshot()
        assert recovered['state'] == 'ready'
        assert recovered['learning_failures'] == 1
        assert recovered['last_learning_error'] == failed['last_learning_error']
        assert len(updates) == len(labels) == len(fusions) == recovered['independent_labels'] == 2
        assert len(words) == len(settlements) == 1
        assert labels[-1]['url_id'] == settlements[-1][0].url_id == 8
    finally:
        learner.close()
    assert learner.status_snapshot()['state'] == 'stopped'
    assert set(json.loads((tmp_path / 'sampling.json').read_text())) == {'labels', 'fast_error', 'slow_error'}


@pytest.mark.parametrize('stage', ['word_observation', 'link_settlement'])
def test_synchronous_learning_failure_recovers_only_after_complete_consume(tmp_path, stage):
    learner, features, _, _, _, _, _ = _learner(tmp_path)
    owner, attribute = (learner.matcher, 'observe') if stage == 'word_observation' else (
        learner.learning, 'finish_fast_observation',
    )
    original = getattr(owner, attribute)

    def fail(*args, **kwargs):
        raise RuntimeError('private failure details')

    setattr(owner, attribute, fail)
    try:
        with pytest.raises(RuntimeError, match='private failure details'):
            learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
        status = learner.status_snapshot()
        assert status['state'] == 'degraded'
        assert status['learning_failures'] == 1
        assert status['last_learning_error'] == {'kind': 'RuntimeError'}
        assert status['label_failures'] == 0

        setattr(owner, attribute, original)
        learner.observe_label(7, features, human_page_label_decision(PageLabelChoice.STRONG))
        assert learner.status_snapshot()['state'] == 'degraded'
        learner.observe_fast(SimpleNamespace(url_id=8), None, 42)
        recovered = learner.status_snapshot()
        assert recovered['state'] == 'ready'
        assert recovered['learning_failures'] == 1
    finally:
        learner.close()


def test_label_and_learning_health_recover_independently(tmp_path, monkeypatch):

    def fail_label(_):
        raise RuntimeError('provider unavailable')

    def fail_learning(*args, **kwargs):
        raise IndexError('token unavailable')

    provider = SimpleNamespace(label=fail_label)
    learner, _, _, _, _, _, _ = _learner(tmp_path, provider=provider)
    observe = learner.matcher.observe
    learner.matcher.observe = fail_learning

    def consume():
        learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
        learner._queue.join()
        return learner.status_snapshot()

    try:
        failed = consume()
        assert failed['state'] == 'degraded'
        assert failed['label_failures'] == failed['learning_failures'] == 1
        learner.matcher.observe = observe
        label_degraded = consume()
        assert label_degraded['state'] == 'degraded'
        assert label_degraded['label_failures'] == 2
        assert label_degraded['learning_failures'] == 1

        provider.label = lambda _: human_page_label_decision(PageLabelChoice.WEAK)
        learner.matcher.observe = fail_learning
        learning_degraded = consume()
        assert learning_degraded['state'] == 'degraded'
        assert learning_degraded['label_failures'] == learning_degraded['learning_failures'] == 2
        learner.matcher.observe = observe
        recovered = consume()
        assert recovered['state'] == 'ready'
        assert recovered['label_failures'] == recovered['learning_failures'] == 2
        assert recovered['last_label_error'] == failed['last_label_error']
        assert recovered['last_learning_error'] == failed['last_learning_error']
    finally:
        learner.close()


def test_manual_label_learning_failure_is_visible_and_not_replayed(tmp_path):
    learner, features, _, updates, _, _, _ = _learner(tmp_path)
    observe = learner.matcher.observe

    def fail(*args, **kwargs):
        raise IndexError('invalid token')

    learner.matcher.observe = fail
    try:
        with pytest.raises(IndexError, match='invalid token'):
            learner.observe_label(7, features, human_page_label_decision(PageLabelChoice.STRONG))
        status = learner.status_snapshot()
        assert status['state'] == 'degraded'
        assert status['learning_failures'] == status['independent_labels'] == len(updates) == 1
        assert status['last_learning_error'] == {'kind': 'IndexError'}
        learner.matcher.observe = observe
        learner.observe_fast(SimpleNamespace(url_id=8), None, 42)
        assert learner.status_snapshot()['state'] == 'ready'
        assert len(updates) == 1
    finally:
        learner.close()


def test_no_capture_from_this_fast_call_cannot_learn_archived_history(tmp_path):
    learner, _, _, updates, settlements, _, words = _learner(tmp_path)
    try:
        learner.observe_fast(SimpleNamespace(url_id=7), None, None)
        learner.observe_fast(SimpleNamespace(url_id=7), None, 99)
        assert not updates and not settlements and not words
    finally:
        learner.close()


def test_soft_word_feedback_uses_base_probabilities_excluding_lexical_fusion(tmp_path):
    learner, _, _, updates, settlements, _, words = _learner(tmp_path)
    frozen = learner.learning.predict_page(None)
    fused = replace(frozen, expected_value=0.99, class_probabilities=(0.98, 0.01, 0.01))
    learner.learning.predict_page = lambda _: fused
    try:
        learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
        assert not updates
        assert words[0][0][1] == frozen.base_class_probabilities
        assert settlements[0][1].class_probabilities == frozen.base_class_probabilities
        assert settlements[0][1].value == pytest.approx(0.7)
    finally:
        learner.close()


def test_pending_annotation_keeps_request_time_base_prediction(tmp_path):
    started, release = Event(), Event()

    def label(request):
        started.set()
        assert release.wait(2)
        return human_page_label_decision(PageLabelChoice.WEAK)

    learner, _, _, updates, _, _, _ = _learner(tmp_path, provider=SimpleNamespace(label=label))
    frozen = learner.learning.predict_page(None)
    try:
        learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
        assert started.wait(1)
        learner.learning.predict_page = lambda _: replace(
            frozen, class_probabilities=(0.0, 1.0, 0.0), base_class_probabilities=(0.0, 1.0, 0.0),
        )
        release.set()
        learner._queue.join()
        assert updates[0][1]['prediction'] is frozen
        error = sum((p - y) ** 2 for p, y in zip(frozen.base_class_probabilities, (0, 1, 0))) / 2
        assert learner.priority.fast_error == pytest.approx(0.1 * error)
    finally:
        release.set()
        learner.close()


def test_annotation_queue_is_bounded_and_overflow_uses_soft_feedback(tmp_path, monkeypatch):
    monkeypatch.setattr(stream_module, 'MAX_PENDING_LABELS', 2)
    started, release = Event(), Event()

    def label(request):
        started.set()
        assert release.wait(2)
        return human_page_label_decision(PageLabelChoice.STRONG)

    learner, _, _, updates, settlements, labels, words = _learner(tmp_path, provider=SimpleNamespace(label=label))
    try:
        learner.observe_fast(SimpleNamespace(url_id=1), None, 42)
        assert started.wait(1)
        for url_id in (2, 3, 4):
            learner.observe_fast(SimpleNamespace(url_id=url_id), None, 42)
        assert learner._queue.qsize() == 2
        status = learner.status_snapshot()
        assert status['pending_labels'] == status['pending_label_limit'] == 2
        assert status['independent_labels'] == 0
        assert status['provider_available'] is True
        assert len(words) == len(settlements) == 1
        assert not words[0][1]['labeled']
        assert not updates and not labels
        release.set()
        learner._queue.join()
        assert len(words) == len(settlements) == 4
        assert len(updates) == len(labels) == 3
    finally:
        release.set()
        learner.close()


def test_close_prevents_an_inflight_observer_from_enqueuing_after_shutdown(tmp_path):
    learner, _, _, updates, settlements, _, words = _learner(tmp_path)
    started, release = Event(), Event()
    prediction = learner.learning.predict_page(None)

    def predict(_):
        started.set()
        assert release.wait(2)
        return prediction

    learner.learning.predict_page = predict
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(learner.observe_fast, SimpleNamespace(url_id=7), None, 42)
        try:
            assert started.wait(1)
            learner.close()
        finally:
            release.set()
        pending.result(timeout=1)
    assert not learner._thread.is_alive()
    assert learner._queue.empty()
    assert not updates and not settlements and not words


def test_two_phase_shutdown_cancels_inflight_label_drains_full_queue_and_flushes(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(stream_module, 'MAX_PENDING_LABELS', 2)
    started, cancelled, cleanup, cancel = Event(), Event(), Event(), Event()
    provider_lock = Lock()
    calls, flushes = [], []

    def label(request):
        with provider_lock:
            calls.append(request.url_id)
            if request.url_id == 1:
                return human_page_label_decision(PageLabelChoice.STRONG)
            started.set()
            assert cancel.wait(3)
            cancelled.set()
            assert cleanup.wait(3)
            raise AuthoringProcessCancelled('expected shutdown cancellation')

    def close_provider():
        cancel.set()
        with provider_lock:
            pass

    learner, _, state, updates, settlements, labels, words = _learner(
        tmp_path, provider=SimpleNamespace(label=label),
    )
    learner.matcher.flush = lambda: flushes.append('flushed')

    def shutdown():
        learner.request_stop()
        close_provider()
        learner.close()

    with ThreadPoolExecutor(max_workers=1) as executor:
        try:
            learner.observe_fast(SimpleNamespace(url_id=1), None, 42)
            learner._queue.join()
            learner.observe_fast(SimpleNamespace(url_id=2), None, 42)
            assert started.wait(3)
            for url_id in (3, 4):
                learner.observe_fast(SimpleNamespace(url_id=url_id), None, 42)
            assert learner._queue.full()
            closing = executor.submit(shutdown)
            assert cancelled.wait(3)
            assert not closing.done()
            learner.observe_fast(SimpleNamespace(url_id=5), None, 42)
            cleanup.set()
            closing.result(timeout=3)
        finally:
            cancel.set()
            cleanup.set()
            learner.close()
    assert calls == [1, 2]
    assert len(labels) == len(updates) == learner.priority.labels == 1
    assert labels[0]['url_id'] == 1
    assert state.learning_capture_id == 42
    assert len(words) == len(settlements) == 4
    assert learner._queue.empty() and not learner._thread.is_alive()
    assert learner.status_snapshot()['label_failures'] == 0
    assert 'fast-feedback label unavailable' not in caplog.text
    assert flushes == ['flushed']
    assert json.loads((tmp_path / 'sampling.json').read_text())['labels'] == 1


@pytest.mark.parametrize('error,stopping,expected_failures', [
    (AuthoringProcessCancelled('cancelled'), True, 0),
    (PageLabelProviderClosed('closed'), True, 0),
    (RuntimeError('real provider failure'), True, 1),
    (AuthoringProcessCancelled('unexpected cancellation'), False, 1),
    (PageLabelProviderClosed('unexpected close'), False, 1),
])
def test_only_expected_shutdown_cancellation_is_excluded_from_failure_count(
    tmp_path, error, stopping, expected_failures,
):
    started, release = Event(), Event()

    def label(_):
        started.set()
        assert release.wait(3)
        raise error

    learner, _, _, updates, settlements, labels, words = _learner(
        tmp_path, provider=SimpleNamespace(label=label),
    )
    try:
        learner.observe_fast(SimpleNamespace(url_id=7), None, 42)
        assert started.wait(3)
        if stopping:
            learner.request_stop()
        release.set()
        learner._queue.join()
        assert learner.status_snapshot()['label_failures'] == expected_failures
        assert not updates and not labels
        assert len(words) == len(settlements) == 1
    finally:
        release.set()
        learner.close()


def test_sampler_checkpoint_restores_aggregate_state_without_training_replay(tmp_path):
    first, features, _, updates, _, _, _ = _learner(tmp_path)
    first.observe_label(7, features, human_page_label_decision(PageLabelChoice.STRONG))
    assert len(updates) == 1
    expected = replace(first.priority)
    first.close()
    second, _, _, restored_updates, settlements, _, words = _learner(tmp_path)
    try:
        assert second.priority == expected
        assert not restored_updates and not settlements and not words
    finally:
        second.close()


def test_automatic_labels_run_concurrently_but_learning_and_flush_stay_serial(tmp_path):
    entered = [Event() for _ in range(3)]
    release_labels = Event()
    def label(request):
        entered[request.url_id].set()
        assert release_labels.wait(3)
        return human_page_label_decision(PageLabelChoice.WEAK)
    learner, features, _, updates, settlements, labels, words = _learner(
        tmp_path, provider=SimpleNamespace(label=label), concurrency=3,
    )
    original = learner.matcher.observe
    learning_entered, release_learning = Event(), Event()
    active = peak = 0
    guard = Lock()
    def observe(*args, **kwargs):
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        learning_entered.set()
        try:
            assert release_learning.wait(3)
            original(*args, **kwargs)
        finally:
            with guard:
                active -= 1
    learner.matcher.observe = observe
    # Make the next accepted update exercise the checkpoint path too.
    learner._events = 63
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            for index in range(3):
                learner.observe_fast(SimpleNamespace(url_id=index), None, 42)
            assert all(event.wait(3) for event in entered)
            assert learner.status_snapshot()['active_labels'] == 3
            release_labels.set()
            assert learning_entered.wait(3)
            manual = pool.submit(learner.observe_label, 99, features,
                                 human_page_label_decision(PageLabelChoice.STRONG))
            assert not manual.done()
            release_learning.set()
            learner._queue.join()
            manual.result(timeout=3)
            assert len(updates) == len(words) == 4
            assert len(labels) == len(settlements) == 3
            assert learner.priority.labels == 4
            assert peak == 1
        finally:
            release_labels.set()
            release_learning.set()
            learner.close()
    assert json.loads((tmp_path / 'sampling.json').read_text())['labels'] == 4
    assert not learner._thread.is_alive()
    assert all(not worker.is_alive() for worker in learner._workers)


def test_stream_tracks_live_concurrency_changes_without_cancelling_started_labels(tmp_path):
    limit = [1]
    lowered = Event()
    entered = [Event() for _ in range(4)]
    release = [Event() for _ in range(4)]
    def concurrency_limit():
        if limit[0] == 1 and entered[2].is_set():
            lowered.set()
        return limit[0]
    def label(request):
        entered[request.url_id].set()
        assert release[request.url_id].wait(5)
        return human_page_label_decision(PageLabelChoice.WEAK)
    learner, _, _, updates, settlements, _, _ = _learner(
        tmp_path, provider=SimpleNamespace(label=label, concurrency_limit=concurrency_limit),
    )
    try:
        for index in range(4):
            learner.observe_fast(SimpleNamespace(url_id=index), None, 42)
        assert entered[0].wait(3)
        assert not entered[1].wait(0.1)
        limit[0] = 3
        assert entered[2].wait(3)
        limit[0] = 1
        assert lowered.wait(3)
        release[0].set()
        release[1].set()
        assert not entered[3].wait(0.2)
        release[2].set()
        assert entered[3].wait(3)
        release[3].set()
        learner._queue.join()
        assert len(updates) == len(settlements) == 4
    finally:
        for event in release:
            event.set()
        learner.close()


def test_manual_and_stream_labels_share_provider_slots_and_stop_without_false_failures(tmp_path, caplog):
    from aichiver.authoring.llm import LLMConfig
    from aichiver.crawl.learning.llm_labels import LLMPageLabelProvider
    from aichiver.crawl.learning.providers import PageLabelRequest
    from aichiver.keyword_matcher import KeywordMatcherSnapshot
    entered = [Event(), Event()]
    cancelled = Event()
    active = peak = calls = 0
    guard = Lock()
    def run(scene, request, context, **kwargs):
        nonlocal active, peak, calls
        with guard:
            index = calls
            calls += 1
            active += 1
            peak = max(peak, active)
            entered[index].set()
        try:
            assert context.cancel_event.wait(3)
            cancelled.set()
            raise AuthoringProcessCancelled('normal shutdown')
        finally:
            with guard:
                active -= 1
    provider = LLMPageLabelProvider(
        config=LLMConfig('codex', 'test', 'low'),
        vocabulary=lambda: KeywordMatcherSnapshot(version='test'),
        authoring_cgroup_root=tmp_path / 'cgroup', timeout_seconds=10,
        executor=SimpleNamespace(run=run), concurrency=lambda: 2,
    )
    learner, features, _, updates, settlements, labels, words = _learner(tmp_path, provider=provider)
    with ThreadPoolExecutor(max_workers=1) as pool:
        manual = pool.submit(provider.label, PageLabelRequest(99, features))
        try:
            assert entered[0].wait(3)
            for index in range(3):
                learner.observe_fast(SimpleNamespace(url_id=index), None, 42)
            assert entered[1].wait(3)
            assert calls == peak == 2
            learner.request_stop()
            provider.close()
            learner.close()
            assert cancelled.is_set()
            with pytest.raises(AuthoringProcessCancelled):
                manual.result(timeout=3)
        finally:
            learner.request_stop()
            provider.close()
            learner.close()
    assert calls == 2
    assert not updates and not labels
    assert len(words) == len(settlements) == 3
    assert learner.status_snapshot()['label_failures'] == 0
    assert learner.status_snapshot()['active_labels'] == 0
    assert 'fast-feedback label unavailable' not in caplog.text
    assert all(not worker.is_alive() for worker in learner._workers)


def test_dispatch_policy_failure_is_visible_and_recovers_without_losing_queued_work(tmp_path, caplog):
    unavailable, called = Event(), Event()
    unavailable.set()
    def concurrency_limit():
        if unavailable.is_set():
            raise RuntimeError('private configuration details')
        return 2
    def label(request):
        called.set()
        return human_page_label_decision(PageLabelChoice.WEAK)
    learner, _, _, updates, settlements, _, _ = _learner(
        tmp_path, provider=SimpleNamespace(label=label, concurrency_limit=concurrency_limit),
    )
    try:
        learner.observe_fast(SimpleNamespace(url_id=1), None, 42)
        deadline = monotonic() + 3
        while not learner.status_snapshot()['scheduling_failures']:
            assert monotonic() < deadline
            Event().wait(0.01)
        status = learner.status_snapshot()
        assert status['state'] == 'degraded'
        assert status['last_scheduling_error'] == {'kind': 'RuntimeError'}
        assert 'private' not in repr(status)
        assert status['label_failures'] == 0
        assert learner._thread.is_alive()
        assert not called.is_set()
        unavailable.clear()
        assert called.wait(3)
        learner._queue.join()
        assert learner.status_snapshot()['state'] == 'ready'
        assert len(updates) == len(settlements) == 1
        assert 'fast-feedback label scheduling unavailable' in caplog.text
    finally:
        learner.close()


def test_close_during_policy_failure_drains_queue_and_joins_all_workers(tmp_path):
    unavailable = Event()
    entered = [Event(), Event()]
    release = Event()
    def concurrency_limit():
        if unavailable.is_set():
            raise RuntimeError('policy unavailable')
        return 2
    def label(request):
        entered[request.url_id].set()
        assert release.wait(3)
        return human_page_label_decision(PageLabelChoice.WEAK)
    learner, _, _, updates, settlements, labels, words = _learner(
        tmp_path, provider=SimpleNamespace(label=label, concurrency_limit=concurrency_limit),
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            for index in range(2):
                learner.observe_fast(SimpleNamespace(url_id=index), None, 42)
            assert all(event.wait(3) for event in entered)
            unavailable.set()
            learner.observe_fast(SimpleNamespace(url_id=2), None, 42)
            deadline = monotonic() + 3
            while not learner.status_snapshot()['scheduling_failures']:
                assert monotonic() < deadline
                Event().wait(0.01)
            learner.request_stop()
            closing = pool.submit(learner.close)
            assert not closing.done()
            release.set()
            closing.result(timeout=3)
        finally:
            release.set()
            learner.close()
    assert not updates and not labels
    assert len(words) == len(settlements) == 3
    assert learner._queue.empty() and not learner._thread.is_alive()
    assert all(not worker.is_alive() for worker in learner._workers)
    assert learner.status_snapshot()['active_labels'] == 0
    assert learner.status_snapshot()['label_failures'] == 0


def test_discovery_only_auto_label_updates_discovery_without_page_classification(tmp_path):
    from aichiver.db.enums import PageDiscoveryLabel
    provider = SimpleNamespace(label=lambda req: human_page_label_decision(
        PageLabelChoice.ABSTAIN, discovery=PageDiscoveryLabel.USEFUL,
    ))
    learner, _, _, updates, settlements, labels, words = _learner(tmp_path, provider=provider)
    discoveries = []
    learner.learning.record_link_discovery = lambda *args: discoveries.append(args)
    ticket = SimpleNamespace(url_id=7)
    try:
        learner.observe_fast(ticket, None, 42)
        learner._queue.join()
        assert not updates
        assert learner.priority.labels == 0
        assert len(labels) == 1
        assert discoveries == [(ticket, PageDiscoveryLabel.USEFUL)]
        assert not words[0][1]['labeled']
        assert not settlements[0][1].authoritative
        assert learner.status_snapshot()['state'] == 'ready'
    finally:
        learner.close()


def test_label_heap_takes_highest_score_and_breaks_ties_in_arrival_order(tmp_path, monkeypatch):
    started, release = Event(), Event()
    calls = []
    def label(request):
        calls.append(request.url_id)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
        return human_page_label_decision(PageLabelChoice.RELEVANT)
    learner, *_ = _learner(tmp_path, provider=SimpleNamespace(label=label))
    scores = iter([0.1, 0.2, 0.9, 0.9])
    monkeypatch.setattr(AdaptiveLabelPriority, "score", lambda *args, **kw: next(scores))
    try:
        learner.observe_fast(SimpleNamespace(url_id=1), None, 42)
        assert started.wait(3)
        for identity in (2, 3, 4):
            learner.observe_fast(SimpleNamespace(url_id=identity), None, 42)
        assert learner._queue.qsize() == 3
        release.set()
        learner._queue.join()
        assert calls == [1, 3, 4, 2]
    finally:
        release.set()
        learner.close()
