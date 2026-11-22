from __future__ import annotations

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event, Lock
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4
from pathlib import Path

import pytest

from aichiver.authoring.llm import LLMConfig, LLMError, LLMResult, TurnMetrics
from aichiver.crawl.learning.llm_labels import LLMPageLabelProvider
from aichiver.authoring.execution import SceneExecutor
from aichiver.authoring.execution_policy import default_execution_policy
from aichiver.crawl.learning.providers import PageLabelChoice, PageLabelRequest, ProviderDecisionError
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from tests.helpers.crawl import extract_page_features


def _request(text="Rosarium has sufficient readable primary content for a reliable topic relevance decision."):
    return PageLabelRequest(7, extract_page_features(f"<main><p>{text}</p></main>"))


def _payload(request):
    return json.loads(request.prompt.split("\n", 1)[1])


def _provider(tmp_path, run, adapter="codex", **options):
    contexts = []

    def adapter_factory(name, context):
        assert name == adapter
        contexts.append(context)
        def invoke(request):
            result = run(request)
            return LLMResult(request.response_model.model_validate(result.value), TurnMetrics(name, request.config.model, request.config.effort, 0.1),
                             continuation=str(uuid4()))
        return SimpleNamespace(run=invoke)

    provider = LLMPageLabelProvider(
        executor=SceneExecutor(lambda: default_execution_policy(LLMConfig(adapter, "fixed-model", "low"), 30),
                               adapter_factory=adapter_factory),
        vocabulary=lambda: KeywordMatcherSnapshot(version="v1", primary_terms=("rosarium",)),
        authoring_cgroup_root=tmp_path / "cgroup",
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
    assert {event["url_id"] for event in completed} == {0, 1, 2}
    assert len({event["request_id"] for event in completed}) == 3
    assert len({event["session_id"] for event in completed}) == 3
    assert all(event["capture_id"] == str(100 + event["url_id"]) for event in completed)
    assert all("prompt" not in event and "text" not in event for event in events)
    page = provider.usage_events(limit=2)
    assert page["items"] == events[:2]
    assert provider.usage_events(offset=page["next_offset"], limit=100)["items"] == events[2:]


@pytest.mark.parametrize("raw", [
    ' {"direct":"abstain", "discovery":"unknown"}\n',
    '{"direct":"irrelevant","discovery":"not_useful"}',
    '{"direct":"abstain","discovery":"useful"}',
    '{"direct":',
])
def test_raw_and_parsed_label_audit_survives_real_adapter_cleanup(tmp_path, monkeypatch, raw):
    from aichiver.authoring.adapters import cli

    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        kwargs["stdout_line_observer"](json.dumps({"type": "thread.started", "thread_id": "session"}))
        kwargs["stdout_line_observer"](json.dumps({"type": "turn.completed", "usage": {}}))
        Path(argv[argv.index("--output-last-message") + 1]).write_text(raw)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(cli, "run_process_tree", run)
    provider = LLMPageLabelProvider(
        executor=SceneExecutor(default_execution_policy),
        vocabulary=lambda: KeywordMatcherSnapshot(version="fixed", primary_terms=("rosarium",)),
        authoring_cgroup_root=tmp_path / "cgroup", usage_log=tmp_path / "audit.jsonl",
    )
    request = replace(_request(), capture_id=123)
    try:
        if raw.endswith(':'):
            with pytest.raises(ProviderDecisionError):
                provider.label(request)
        else:
            decision = provider.label(request)
            decision.record_outcome(outcome="discarded", reason="stale_capture")
    finally:
        provider.close()
    events = provider.usage_events(limit=100)["items"]
    assert {event["capture_id"] for event in events} == {"123"}
    assert len({event["request_id"] for event in events}) == 1
    assert len(calls) == 1 and calls[0][1] == "exec"
    sent = json.loads(events[0]["input"].split("\n", 1)[1])
    assert sent["topic"]["primary_terms"] == ["rosarium"] and sent["page"] == request.prompt_payload()
    responses = [event for event in events if event.get("event") == "llm_response"]
    assert [event["phase"] for event in responses] == ["task"]
    assert responses[0]["raw_response"] == raw and responses[0]["executor_attempt"] == 1
    assert responses[0]["config"]["model"]
    if raw.endswith(':'):
        assert events[-1]["event"] == "label_failed"
        assert events[-1]["discard_reason"] == "invalid_output"
    else:
        finished = next(event for event in events if event.get("event") == "label_finished")
        assert finished["parsed"] == json.loads(raw)
        assert finished["eligible_for_persistence"] is decision.should_persist
        assert events[-1]["event"] == "label_outcome" and events[-1]["reason"] == "stale_capture"


@pytest.mark.parametrize("document,reason", [
    ("<p>Rosarium topic evidence has enough readable words.</p>" + " " * 500_000, "html_character_limit"),
    ("word " * 40_000 + "x", "label_text_character_limit"),
])
def test_oversized_evidence_skips_llm_before_initializing_a_session(tmp_path, document, reason):
    def forbidden(*args, **kwargs):
        pytest.fail("oversized evidence must never initialize or call the LLM")

    provider = LLMPageLabelProvider(
        executor=SimpleNamespace(run=forbidden), vocabulary=forbidden,
        authoring_cgroup_root=tmp_path / "cgroup", usage_log=tmp_path / "usage.jsonl",
    )
    try:
        decision = provider.label(PageLabelRequest(7, extract_page_features(document), capture_id=123))
    finally:
        provider.close()
    assert not decision.should_persist
    assert decision.provenance.provider == "not-invoked"
    events = provider.usage_events()["items"]
    assert len(events) == 1
    assert events[0]["event"] == "label_skipped" and events[0]["reason"] == reason
    assert events[0]["capture_id"] == "123"


def test_large_allowed_label_sends_the_complete_text_including_its_tail(tmp_path):
    text = ("word " * 40_000)[:-4] + "tail"
    assert len(text) == 200_000
    calls = []

    def run(request):
        calls.append(_payload(request)["page"])
        return _result(direct="irrelevant", discovery="not_useful")

    provider, _ = _provider(tmp_path, run)
    try:
        decision = provider.label(PageLabelRequest(7, extract_page_features(text)))
    finally:
        provider.close()
    assert calls == [{"text": text}]
    assert decision.label is PageLabelChoice.IRRELEVANT



def test_retry_starts_a_fresh_single_turn_exec_for_each_attempt(tmp_path, monkeypatch):
    from tests.helpers.llm import fake_retry_clock
    from aichiver.authoring.adapters import cli

    calls = []
    _, delays = fake_retry_clock(monkeypatch)
    def run(argv, **kwargs):
        calls.append(argv)
        index = len(calls)
        observer = kwargs["stdout_line_observer"]
        observer(json.dumps({"type": "thread.started", "thread_id": f"session-{index}"}))
        Path(argv[argv.index("--output-last-message") + 1]).write_text(
            '{"direct":"abstain","discovery":"unknown"}',
        )
        if index == 1:
            observer(json.dumps({"type": "turn.failed", "error": {"message": "Selected model is at capacity."}}))
        else:
            observer(json.dumps({"type": "turn.completed", "usage": {}}))
        return subprocess.CompletedProcess(argv, 1 if index == 1 else 0, "", "")

    monkeypatch.setattr(cli, "run_process_tree", run)
    provider = LLMPageLabelProvider(
        executor=SceneExecutor(default_execution_policy),
        vocabulary=lambda: KeywordMatcherSnapshot(version="fixed", primary_terms=("rosarium",)),
        authoring_cgroup_root=tmp_path / "cgroup", usage_log=tmp_path / "audit.jsonl",
    )
    try:
        decision = provider.label(replace(_request(), capture_id=123))
    finally:
        provider.close()
    assert not decision.should_persist and delays == [60]
    assert len(calls) == 2
    assert all(argv[1] == "exec" and "resume" not in argv for argv in calls)
    assert calls[0][-1] == calls[1][-1] == "-"
    events = provider.usage_events(limit=100)["items"]
    responses = [event for event in events if event.get("event") == "llm_response"]
    assert [(event["phase"], event["executor_attempt"]) for event in responses] == [("task", 1), ("task", 2)]
    assert [event["session_id"] for event in responses] == ["session-1", "session-2"]
    finished = next(event for event in events if event.get("event") == "label_finished")
    assert finished["metrics"]["attempt_count"] == 2


@pytest.mark.parametrize("adapter", ["codex", "claude"])
def test_provider_uses_fixed_configuration_and_host_provenance(tmp_path, adapter):
    calls = []

    def run(request):
        calls.append(request)
        assert request.workspace.is_dir()
        return _result()

    provider, contexts = _provider(tmp_path, run, adapter)
    decision = provider.label(_request())
    assert decision.label is PageLabelChoice.WEAK
    assert decision.discovery.value == "useful"
    assert decision.provenance.model == "fixed-model"
    assert decision.provenance.provider == adapter
    assert calls[0].config.model == "fixed-model"
    assert calls[0].config.effort == "low"
    payload = _payload(calls[0])
    assert payload["topic"]["primary_terms"] == ["rosarium"]
    assert set(payload["page"]) == {"text"} and "Rosarium" in payload["page"]["text"]
    assert calls[0].workspace.exists()
    assert contexts[0].authoring_cgroup_root == tmp_path / "cgroup"
    provider.close()
    assert not calls[0].workspace.exists()
    assert contexts[0].cancel_event.is_set()
    with pytest.raises(ProviderDecisionError, match="closed"):
        provider.label(_request())


def test_insufficient_evidence_abstains_without_invoking_the_model(tmp_path):
    provider, _ = _provider(tmp_path, lambda _: pytest.fail("no model call"))
    decision = provider.label(_request("tiny"))
    assert decision.should_persist is False
    assert decision.provenance.model is None
    assert decision.provenance.provider == "not-invoked"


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
