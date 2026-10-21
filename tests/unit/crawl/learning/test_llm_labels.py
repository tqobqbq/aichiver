from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event, Lock
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest

from aichiver.authoring.llm import LLMConfig, LLMError, LLMResult, TurnMetrics
from aichiver.crawl.learning.llm_labels import LLMPageLabelProvider
from aichiver.crawl.learning.providers import PageLabelChoice, PageLabelRequest, ProviderDecisionError
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.features import extract_page_features


def _request(text="Rosarium has sufficient readable primary content for a reliable topic relevance decision."):
    return PageLabelRequest(7, extract_page_features(f"<main><p>{text}</p></main>"))


def _provider(tmp_path, run, adapter="codex", *, initializations=None, **options):
    contexts = []

    def adapter_factory(name, context):
        assert name == adapter
        contexts.append(context)
        def invoke(request):
            if request.fork_from is None:
                if initializations is not None:
                    initializations.append(request)
                return LLMResult(
                    {"direct": "abstain", "discovery": "unknown"},
                    TurnMetrics(name, request.config.model, request.config.effort, 0.1),
                    continuation=str(uuid4()),
                )
            result = run(request)
            return LLMResult(result.value, TurnMetrics(name, request.config.model, request.config.effort, 0.1),
                             continuation=str(uuid4()))
        return SimpleNamespace(run=invoke)

    provider = LLMPageLabelProvider(
        config=LLMConfig(adapter, "fixed-model", "low"),
        vocabulary=lambda: KeywordMatcherSnapshot(version="v1", primary_terms=("rosarium",)),
        authoring_cgroup_root=tmp_path / "cgroup", timeout_seconds=30,
        adapter_factory=adapter_factory,
        **options,
    )
    return provider, contexts


def _result(**changes):
    return SimpleNamespace(value={
        "direct": "weak", "discovery": "useful",
        **changes,
    })


def test_parallel_label_usage_remains_attributed_after_temporary_sessions_close(tmp_path):
    log = tmp_path / "persistent" / "usage.jsonl"
    provider, _ = _provider(tmp_path, lambda _: _result(), usage_log=log)
    requests = [replace(_request(), url_id=identity, capture_id=100 + identity) for identity in range(3)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(provider.label, requests))
    provider.close()
    events = [json.loads(line) for line in log.read_text().splitlines()]
    completed = [event for event in events if event.get("event") == "label_finished"]
    prefixes = [event for event in events if event.get("event") == "llm_shared_prefix"]
    assert {event["url_id"] for event in completed} == {0, 1, 2}
    assert len({event["request_id"] for event in completed}) == 3
    assert len({event["session_id"] for event in completed}) == 3
    assert len({event["base_session_id"] for event in prefixes}) == 1
    assert sum(event["initialization_metrics"] is not None for event in prefixes) == 1
    assert all(event["capture_id"] == str(100 + event["url_id"]) for event in completed)
    assert all("prompt" not in event and "text" not in event for event in events)
    page = provider.usage_events(limit=2)
    assert page["items"] == events[:2]
    assert provider.usage_events(offset=page["next_offset"], limit=100)["items"] == events[2:]


def test_native_child_usage_is_kept_with_page_identity_after_session_cleanup(tmp_path):
    native = {"method": "thread/tokenUsage/updated", "params": {
        "threadId": "child", "turnId": "child-turn", "tokenUsage": {
            "last": {"inputTokens": 80, "cachedInputTokens": 32},
            "total": {"inputTokens": 480, "cachedInputTokens": 160},
        },
    }}
    def run(request):
        contexts[-1].on_event(native)
        return _result()
    log = tmp_path / "usage.jsonl"
    provider, contexts = _provider(tmp_path, run, usage_log=log)
    provider.label(replace(_request(), capture_id=123))
    provider.close()

    entries = [json.loads(line) for line in log.read_text().splitlines()]
    recorded = next(event for event in entries if event.get("method") == native["method"])
    assert recorded["params"] == native["params"]
    assert recorded["url_id"] == 7 and recorded["capture_id"] == "123"
    assert recorded["request_id"] == next(e for e in entries if e.get("event") == "label_finished")["request_id"]


@pytest.mark.parametrize("adapter", ["codex", "claude"])
def test_provider_uses_fixed_configuration_and_host_provenance(tmp_path, adapter):
    calls = []

    def run(request):
        calls.append(request)
        assert request.workspace.is_dir()
        return _result()

    initializations = []
    provider, contexts = _provider(tmp_path, run, adapter, initializations=initializations)
    decision = provider.label(_request())
    assert decision.label is PageLabelChoice.WEAK
    assert decision.discovery.value == "useful"
    assert decision.provenance.model == "fixed-model"
    assert decision.provenance.provider == adapter
    assert calls[0].config.model == "fixed-model"
    assert calls[0].config.effort == "low"
    base_payload = json.loads(initializations[0].prompt.split("\n", 1)[1])
    assert base_payload["topic"]["primary_terms"] == ["rosarium"]
    payload = json.loads(calls[0].prompt.split("\n", 1)[1])
    assert "url_id" not in payload and "score" not in payload
    assert "Rosarium" in payload["text"]
    assert calls[0].workspace == initializations[0].workspace
    assert calls[0].workspace.exists()
    assert contexts[0].authoring_cgroup_root == tmp_path / "cgroup"
    provider.close()
    assert not calls[0].workspace.exists()
    assert contexts[0].cancel_event.is_set()
    with pytest.raises(ProviderDecisionError, match="closed"):
        provider.label(_request())


def test_insufficient_evidence_abstains_without_invoking_the_model(tmp_path):
    provider, _ = _provider(tmp_path, lambda _: pytest.fail("no model call"))
    assert provider.label(_request("tiny")).should_persist is False


@pytest.mark.parametrize("changes", [
    {"direct": "maybe"}, {"discovery": True}, {"evidence": []}, {"source": "human"},
])
def test_invalid_provider_outputs_are_errors_not_training_labels(tmp_path, changes):
    provider, _ = _provider(tmp_path, lambda _: _result(**changes))
    with pytest.raises(ProviderDecisionError):
        provider.label(_request())


def test_failed_model_call_is_not_an_irrelevant_label(tmp_path):
    def unavailable(request):
        raise LLMError("provider unavailable")

    provider, _ = _provider(tmp_path, unavailable)
    with pytest.raises(ProviderDecisionError, match="LLMError"):
        provider.label(_request())


def test_close_waits_for_cancelled_label_call_cleanup(tmp_path):
    started, cancelled, cleanup = Event(), Event(), Event()
    contexts = []

    def run(request):
        started.set()
        assert contexts[0].cancel_event.wait(3)
        cancelled.set()
        assert cleanup.wait(3)
        return _result()

    provider, contexts = _provider(tmp_path, run)
    with ThreadPoolExecutor(max_workers=2) as pool:
        label = pool.submit(provider.label, _request())
        try:
            assert started.wait(3)
            closing = pool.submit(provider.close)
            assert cancelled.wait(3)
            assert not closing.done()
        finally:
            cleanup.set()
        label.result(timeout=3)
        closing.result(timeout=3)


def test_default_five_slots_are_shared_by_manual_and_automatic_calls(tmp_path):
    lock = Lock()
    entered = [Event() for _ in range(6)]
    release = [Event() for _ in range(6)]
    active = peak = started = 0

    def run(_):
        nonlocal active, peak, started
        with lock:
            index = started
            started += 1
            active += 1
            peak = max(peak, active)
            entered[index].set()
        try:
            assert release[index].wait(3)
            return _result()
        finally:
            with lock:
                active -= 1

    provider, _ = _provider(tmp_path, run)
    with ThreadPoolExecutor(max_workers=6) as pool:
        calls = [pool.submit(provider.label, replace(_request(), automatic=bool(i % 2))) for i in range(6)]
        try:
            assert entered[4].wait(3)
            assert not entered[5].wait(0.15)
            release[0].set()
            assert entered[5].wait(3)
        finally:
            for event in release:
                event.set()
        for call in calls:
            assert call.result(timeout=3).should_persist
    provider.close()
    assert peak == 5


def test_live_limit_increase_and_decrease_does_not_cancel_existing_calls(tmp_path):
    limit = [1]
    lock = Lock()
    entered = [Event() for _ in range(4)]
    release = [Event() for _ in range(4)]
    started = 0

    def run(_):
        nonlocal started
        with lock:
            index = started
            started += 1
            entered[index].set()
        assert release[index].wait(5)
        return _result()

    provider, contexts = _provider(tmp_path, run, concurrency=lambda: limit[0])
    with ThreadPoolExecutor(max_workers=4) as pool:
        calls = [pool.submit(provider.label, _request()) for _ in range(4)]
        try:
            assert entered[0].wait(3)
            assert not entered[1].wait(0.15)
            limit[0] = 3
            assert entered[2].wait(3)
            limit[0] = 1
            # Wait for the shared cached limit to observe the saved decrease.
            deadline = monotonic() + 3
            while provider.concurrency_limit() != 1:
                assert monotonic() < deadline
                Event().wait(0.05)
            release[0].set()
            release[1].set()
            assert not entered[3].wait(0.2)
            assert all(not context.cancel_event.is_set() for context in contexts)
            release[2].set()
            assert entered[3].wait(3)
        finally:
            for event in release:
                event.set()
        for call in calls:
            call.result(timeout=3)
    provider.close()


def test_concurrency_limit_uses_one_shared_short_cache(tmp_path, monkeypatch):
    import aichiver.crawl.learning.llm_labels as module
    clock, reads = [100.0], []
    def limit():
        reads.append(clock[0])
        return 2
    monkeypatch.setattr(module, 'monotonic', lambda: clock[0])
    provider, _ = _provider(tmp_path, lambda _: _result(), concurrency=limit)
    assert [provider.concurrency_limit() for _ in range(8)] == [2] * 8
    assert reads == [100.0]
    clock[0] += 0.5
    assert provider.concurrency_limit() == 2
    assert reads == [100.0, 100.5]
    provider.close()


def test_close_wakes_waiting_requests_and_cleans_every_running_workspace(tmp_path):
    from aichiver.crawl.learning.providers import PageLabelProviderClosed
    from aichiver.infra.process.tree import AuthoringProcessCancelled
    started, cleanup = Event(), Event()
    workspaces = []
    contexts = []
    def run(request):
        workspaces.append(request.workspace)
        started.set()
        assert contexts[0].cancel_event.wait(3)
        assert cleanup.wait(3)
        raise AuthoringProcessCancelled('closed')
    provider, contexts = _provider(tmp_path, run, concurrency=lambda: 1)
    with ThreadPoolExecutor(max_workers=3) as pool:
        running = pool.submit(provider.label, _request())
        assert started.wait(3)
        waiting = pool.submit(provider.label, _request())
        closing = pool.submit(provider.close)
        try:
            with pytest.raises(PageLabelProviderClosed):
                waiting.result(timeout=3)
            assert not closing.done()
        finally:
            cleanup.set()
        with pytest.raises(AuthoringProcessCancelled):
            running.result(timeout=3)
        closing.result(timeout=3)
    assert len(workspaces) == 1
    assert not workspaces[0].exists()
