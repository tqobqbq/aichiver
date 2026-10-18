from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from aichiver.authoring.llm import LLMConfig, LLMError, LLMResult, TurnMetrics
from aichiver.crawl.learning.llm_labels import LLMPageLabelProvider
from aichiver.crawl.learning.providers import PageLabelChoice, PageLabelRequest, ProviderDecisionError
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.features import extract_page_features


def _request(text="Rosarium has sufficient readable primary content for a reliable topic relevance decision."):
    return PageLabelRequest(7, extract_page_features(f"<main><p>{text}</p></main>"))


def _provider(tmp_path, run, adapter="codex"):
    contexts = []

    def adapter_factory(name, context):
        assert name == adapter
        contexts.append(context)
        def invoke(request):
            result = run(request)
            return LLMResult(result.value, TurnMetrics(name, request.config.model, request.config.effort, 0.1))
        return SimpleNamespace(run=invoke)

    provider = LLMPageLabelProvider(
        config=LLMConfig(adapter, "fixed-model", "low"),
        vocabulary=lambda: KeywordMatcherSnapshot(version="v1", primary_terms=("rosarium",)),
        authoring_cgroup_root=tmp_path / "cgroup", timeout_seconds=30,
        adapter_factory=adapter_factory,
    )
    return provider, contexts


def _result(**changes):
    return SimpleNamespace(value={
        "label": "weak", "confidence": 0.7, "reason_codes": ["partial_topic"],
        "evidence": [{"code": "primary_content", "excerpt": "Rosarium has sufficient readable primary content"}],
        **changes,
    })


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
    assert decision.confidence == 0.7
    assert decision.provenance.model == "fixed-model"
    assert decision.provenance.provider == adapter
    assert calls[0].config.model == "fixed-model"
    assert calls[0].config.effort == "low"
    payload = json.loads(calls[0].prompt.split("\n", 1)[1])
    assert payload["topic"]["primary_terms"] == ["rosarium"]
    assert "url_id" not in payload["page"]
    assert "score" not in payload["page"]
    assert not calls[0].workspace.exists()
    assert contexts[0].authoring_cgroup_root == tmp_path / "cgroup"
    provider.close()
    assert contexts[0].cancel_event.is_set()
    with pytest.raises(ProviderDecisionError, match="closed"):
        provider.label(_request())


def test_insufficient_evidence_abstains_without_invoking_the_model(tmp_path):
    provider, _ = _provider(tmp_path, lambda _: pytest.fail("no model call"))
    assert provider.label(_request("tiny")).should_persist is False


@pytest.mark.parametrize("changes", [
    {"confidence": 0}, {"confidence": True}, {"evidence": []}, {"source": "human"},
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
