from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event, Lock, current_thread
from time import monotonic
from types import SimpleNamespace

import pytest

from aichiver.authoring.execution import SceneExecutor
from aichiver.authoring.execution_policy import Scene, default_execution_policy, default_profile
from aichiver.authoring.llm import AdapterContext, LLMConfig, LLMError, LLMRequest, LLMResult, TurnMetrics
from aichiver.authoring.shared_conversations import SharedConversationCache
from aichiver.infra.process.tree import AuthoringProcessCancelled


def request(tmp_path, prompt='page one', **changes):
    return LLMRequest(tmp_path, prompt, {}, LLMConfig('codex', 'model', 'low'), monotonic() + 5, **changes)


def result(turn, identity, tokens):
    return LLMResult({'direct': 'abstain', 'discovery': 'unknown'}, TurnMetrics(
        turn.config.adapter, turn.config.model, turn.config.effort, 0.1,
        input_tokens=tokens, model_invoked=True,
    ), identity)


def test_five_pages_share_one_completed_base_and_fork_independently(tmp_path):
    cache = SharedConversationCache(tmp_path / 'fixed-workspace')
    prefix = cache.prefix('Rules and keywords. Confirm understanding with abstain/unknown.')
    policy = default_execution_policy()
    lock, ready, release = Lock(), Event(), Event()
    calls, sessions, events = [], [], []
    children = 0

    def factory(name, context):
        def run(turn):
            nonlocal children
            with lock:
                calls.append(turn)
            if turn.fork_from is None:
                assert context.on_session is None
                return result(turn, 'base', 10)
            assert turn.fork_from == 'base' and turn.continuation is None
            with lock:
                children += 1
                if children == 5:
                    ready.set()
            assert release.wait(3)
            identity = 'child-' + turn.prompt
            context.on_session(identity)
            return result(turn, identity, 3)
        return SimpleNamespace(run=run)

    executor = SceneExecutor(lambda: policy, adapter_factory=factory)
    context = AdapterContext({}, on_session=sessions.append, on_event=events.append)
    with ThreadPoolExecutor(max_workers=5) as pool:
        pending = [pool.submit(executor.run, Scene.AUTO_LABELS, request(tmp_path, f'page-{i}'),
                               context, shared_prefix=prefix) for i in range(5)]
        try:
            assert ready.wait(3), 'forks serialized despite completed shared initialization'
        finally:
            release.set()
        outcomes = [call.result(timeout=3) for call in pending]
    assert len(calls) == 6
    assert sum(call.fork_from is None for call in calls) == 1
    assert {call.prompt for call in calls if call.fork_from} == {f'page-{i}' for i in range(5)}
    assert len({call.workspace for call in calls}) == 1
    assert calls[0].workspace.parent == cache.workspace_root
    assert set(sessions) == {f'child-page-{i}' for i in range(5)}
    assert {outcome.continuation for outcome in outcomes} == set(sessions)
    assert sum(outcome.metrics.input_tokens for outcome in outcomes) == 25
    assert sum(outcome.metrics.attempt_count for outcome in outcomes) == 6
    assert sum(event.get('created', False) for event in events) == 1


@pytest.mark.parametrize('change', ['prefix', 'schema', 'model', 'effort', 'command', 'extra_args', 'environment'])
def test_changed_effective_inputs_build_a_new_base(tmp_path, change):
    cache, calls = SharedConversationCache(tmp_path), []
    prefix = cache.prefix('rules version one')
    turn, context = request(tmp_path), AdapterContext({})

    def factory(name, context):
        def run(turn):
            calls.append(turn)
            return result(turn, f'base-{len(calls)}', 1)
        return SimpleNamespace(run=run)

    first, cost = prefix.prepare(turn, context, factory)
    repeated, repeated_cost = prefix.prepare(replace(turn, prompt='another page'), context, factory)
    assert first.fork_from == repeated.fork_from and repeated_cost is None
    if change == 'prefix':
        prefix = cache.prefix('rules version two')
    elif change == 'schema':
        turn = replace(turn, schema={'type': 'object'})
    elif change == 'environment':
        context = AdapterContext({'LABEL_CONFIG_REVISION': 'two'})
    else:
        turn = replace(turn, config=replace(turn.config, **{
            change: ('--stable-tool-setting',) if change == 'extra_args' else 'different',
        }))
    changed, cost = prefix.prepare(turn, context, factory)
    assert changed.fork_from != first.fork_from and cost.input_tokens == 1
    assert len(calls) == 2


def test_failed_initialization_wakes_waiters_without_double_counting_and_can_retry(tmp_path, monkeypatch):
    cache = SharedConversationCache(tmp_path)
    prefix = cache.prefix('rules')
    started, waiter, release = Event(), Event(), Event()
    calls = []
    check = cache._check_wait

    def observed_check(turn, context):
        if current_thread().name.startswith('waiting'):
            waiter.set()
        check(turn, context)

    monkeypatch.setattr(cache, '_check_wait', observed_check)

    def factory(name, context):
        def run(turn):
            calls.append(turn)
            if len(calls) == 1:
                started.set()
                assert release.wait(3)
                raise LLMError('provider unavailable', metrics=replace(
                    result(turn, 'unused', 7).metrics, failure_category='provider_unavailable',
                ))
            return result(turn, 'recovered-base', 5)
        return SimpleNamespace(run=run)

    with ThreadPoolExecutor(max_workers=1) as owner, ThreadPoolExecutor(max_workers=1, thread_name_prefix='waiting') as waiting:
        creating = owner.submit(prefix.prepare, request(tmp_path), AdapterContext({}), factory)
        assert started.wait(3)
        following = waiting.submit(prefix.prepare, request(tmp_path), AdapterContext({}), factory)
        try:
            assert waiter.wait(3)
        finally:
            release.set()
        errors = []
        for pending in (creating, following):
            with pytest.raises(LLMError) as caught:
                pending.result(timeout=3)
            errors.append(caught.value)
    assert [error.metrics.input_tokens for error in errors] == [7, 0]
    assert all(error.metrics.failure_category == 'provider_unavailable' for error in errors)
    assert sum(error.metrics.attempt_count for error in errors) == 1
    repaired, cost = prefix.prepare(request(tmp_path), AdapterContext({}), factory)
    assert repaired.fork_from == 'recovered-base' and cost.input_tokens == 5


def test_waiter_can_cancel_without_corrupting_the_base_creator(tmp_path):
    cache = SharedConversationCache(tmp_path)
    prefix = cache.prefix('rules')
    started, release = Event(), Event()
    waiting_context = AdapterContext({})

    def factory(name, context):
        def run(turn):
            started.set()
            assert release.wait(3)
            return result(turn, 'base', 7)
        return SimpleNamespace(run=run)

    with ThreadPoolExecutor(max_workers=2) as pool:
        creating = pool.submit(prefix.prepare, request(tmp_path), AdapterContext({}), factory)
        assert started.wait(3)
        following = pool.submit(prefix.prepare, request(tmp_path), waiting_context, factory)
        waiting_context.cancel_event.set()
        try:
            with pytest.raises(AuthoringProcessCancelled):
                following.result(timeout=2)
        finally:
            release.set()
        assert creating.result(timeout=3)[0].fork_from == 'base'
    assert prefix.prepare(request(tmp_path), AdapterContext({}), factory)[1] is None


def test_provider_fallback_builds_its_own_base_without_carrying_a_failed_child(tmp_path):
    policy = default_execution_policy()
    policy.profiles.append(default_profile('claude').model_copy(update={'id': 'fallback'}))
    policy.scenes[Scene.AUTO_LABELS].profiles.append('fallback')
    calls = []

    def factory(name, context):
        def run(turn):
            calls.append(turn)
            if turn.fork_from is None:
                return result(turn, name + '-base', 10)
            assert turn.fork_from == name + '-base' and turn.prompt == 'page one'
            if name == 'codex':
                context.on_session('failed-child')
                raise LLMError('quota', metrics=replace(
                    result(turn, 'failed-child', 7).metrics, failure_category='usage_limit',
                ))
            return result(turn, 'claude-child', 3)
        return SimpleNamespace(run=run)

    outcome = SceneExecutor(lambda: policy, adapter_factory=factory).run(
        Scene.AUTO_LABELS, request(tmp_path), AdapterContext({}),
        shared_prefix=SharedConversationCache(tmp_path).prefix('rules'),
    )
    assert len(calls) == 4
    assert outcome.continuation == 'claude-child'
    assert outcome.metrics.input_tokens == 30 and outcome.metrics.attempt_count == 4


def test_missing_base_identity_is_not_cached(tmp_path):
    prefix = SharedConversationCache(tmp_path).prefix('rules')
    factory = lambda name, context: SimpleNamespace(run=lambda turn: result(turn, None, 4))
    for _ in range(2):
        with pytest.raises(LLMError, match='no session identity') as caught:
            prefix.prepare(request(tmp_path), AdapterContext({}), factory)
        assert caught.value.metrics.input_tokens == 4
        assert caught.value.metrics.failure_category == 'invalid_output'
