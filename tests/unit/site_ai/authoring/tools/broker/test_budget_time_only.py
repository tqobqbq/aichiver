from __future__ import annotations

from tests.unit.site_ai.authoring.tools.broker.support import (
    AUTHORING_STAGE_NOTICE_POLICY,
    AuthoringToolBroker,
    AuthoringToolBrokerError,
    Path,
    SimpleNamespace,
    ThreadPoolExecutor,
    VALIDATION_REVISION_CAPABILITY_PROFILE,
    _assert_terminal_next_action,
    _failed_stage_response,
    _payload,
    _request,
    _stage_test_broker,
    _successful_stage_response,
    bind_execution_scope,
    broker_module,
    budget_module,
    capabilities_module,
    contextmanager,
    forward_request_from_env,
    json,
    project_sealed_authoring_audit,
    pytest,
    sha256,
)
def test_time_only_stage_and_validation_live_fetch_have_no_count_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
        tool_call_limit=12,
        wall_time_limit_seconds=1.0,
    )
    assert broker._time_only is True
    assert broker._restricted_tool_call_gate("fetch_live_url") is None
    assert broker._restricted_tool_call_gate("fetch_live_url") is None

    stage = budget_module._AuthoringStageBudget(
        limit=12,
        draft_established=False,
        time_only=True,
        wall_time_limit_seconds=1.0,
        clock=lambda: 10_000.0,
    )
    tool = capabilities_module._AuthoringStageTool(
        effective_name="fetch_live_url",
        draft=False,
        post_discovery=False,
        finish=False,
        mutation=False,
    )
    for ticket in range(1, 301):
        assert stage.block_reason(ticket, tool) is None
        response, close_closure, transition = stage.record_result(
            ticket,
            tool,
            _successful_stage_response(),
            required_skeleton_present=False,
            mutation_changed=None,
        )
        assert _payload(response)["status"] == "ok"
        assert close_closure is False
        assert transition is None


def test_time_only_wall_advisories_are_monotonic_once_and_never_gate() -> None:
    now = [0.0]
    stage = budget_module._AuthoringStageBudget(
        limit=12,
        draft_established=False,
        time_only=True,
        wall_time_limit_seconds=100.0,
        clock=lambda: now[0],
    )
    tools = (
        capabilities_module._AuthoringStageTool(
            effective_name="fetch_live_url",
            draft=False,
            post_discovery=False,
            finish=False,
            mutation=False,
        ),
        capabilities_module._AuthoringStageTool(
            effective_name="write_draft_files",
            draft=True,
            post_discovery=True,
            finish=True,
            mutation=True,
        ),
        capabilities_module._AuthoringStageTool(
            effective_name="read_generation_guide",
            draft=False,
            post_discovery=True,
            finish=False,
            mutation=False,
        ),
    )

    notices: list[str] = []
    request_id = 0
    for now_value, tool in (
        (29.999, tools[0]),
        (30.0, tools[0]),
        (49.999, tools[1]),
        (50.0, tools[2]),
        (69.999, tools[1]),
        (70.0, tools[0]),
        (99.999, tools[0]),
    ):
        request_id += 1
        now[0] = now_value
        assert stage.block_reason(request_id, tool) is None
        response, close_closure, transition = stage.record_result(
            request_id,
            tool,
            _successful_stage_response(),
            required_skeleton_present=(tool.mutation),
            mutation_changed=(True if tool.mutation else None),
        )
        payload = _payload(response)
        if "authoring_stage_notice" in payload:
            notices.append(payload["authoring_stage_notice"])
        assert close_closure is False
        assert transition is None

    assert notices == [
        budget_module._TIME_ONLY_SKELETON_NOTICE,
        budget_module._TIME_ONLY_CONVERGE_NOTICE,
        budget_module._TIME_ONLY_URGENT_NOTICE,
    ]
    for notice in notices:
        assert "All authoring tools remain available until the sole deadline" in notice
        assert "adds no gate" in notice
        assert "example.test" not in notice
        assert "validate early" not in notice
        assert "validate now" not in notice
        assert "semantic" in notice


def test_time_only_first_late_success_emits_only_urgent_advisory() -> None:
    now = [0.0]
    stage = budget_module._AuthoringStageBudget(
        limit=12,
        draft_established=True,
        time_only=True,
        wall_time_limit_seconds=100.0,
        clock=lambda: now[0],
    )
    now[0] = 70.0
    tool = capabilities_module._AuthoringStageTool(
        effective_name="list_draft_files",
        draft=True,
        post_discovery=True,
        finish=True,
        mutation=False,
    )

    notices: list[str] = []
    for ticket in range(1, 4):
        assert stage.block_reason(ticket, tool) is None
        response, close_closure, transition = stage.record_result(
            ticket,
            tool,
            _successful_stage_response(),
            required_skeleton_present=False,
            mutation_changed=None,
        )
        payload = _payload(response)
        if "authoring_stage_notice" in payload:
            notices.append(payload["authoring_stage_notice"])
        assert close_closure is False
        assert transition is None

    assert notices == [budget_module._TIME_ONLY_URGENT_NOTICE]


def test_time_only_skeleton_advisory_tracks_current_tree_without_gating() -> None:
    now = [0.0]
    stage = budget_module._AuthoringStageBudget(
        limit=12,
        draft_established=True,
        time_only=True,
        wall_time_limit_seconds=100.0,
        clock=lambda: now[0],
    )
    tool = capabilities_module._AuthoringStageTool(
        effective_name="list_draft_files",
        draft=True,
        post_discovery=True,
        finish=True,
        mutation=False,
    )

    now[0] = 30.0
    assert stage.block_reason(1, tool) is None
    response, close_closure, transition = stage.record_result(
        1,
        tool,
        _successful_stage_response(),
        required_skeleton_present=True,
        mutation_changed=None,
    )
    assert "authoring_stage_notice" not in _payload(response)
    assert close_closure is False
    assert transition is None

    now[0] = 40.0
    assert stage.block_reason(2, tool) is None
    response, close_closure, transition = stage.record_result(
        2,
        tool,
        _successful_stage_response(),
        required_skeleton_present=False,
        mutation_changed=None,
    )
    assert _payload(response)["authoring_stage_notice"] == (
        budget_module._TIME_ONLY_SKELETON_NOTICE
    )
    assert close_closure is False
    assert transition is None


def test_time_only_advisory_waits_for_success_and_skips_validation() -> None:
    now = [0.0]
    stage = budget_module._AuthoringStageBudget(
        limit=12,
        draft_established=True,
        time_only=True,
        wall_time_limit_seconds=100.0,
        clock=lambda: now[0],
    )
    now[0] = 50.0
    ordinary = capabilities_module._AuthoringStageTool(
        effective_name="list_draft_files",
        draft=True,
        post_discovery=True,
        finish=True,
        mutation=False,
    )
    validation = capabilities_module._AuthoringStageTool(
        effective_name="validate_candidate",
        draft=True,
        post_discovery=True,
        finish=True,
        mutation=False,
    )

    assert stage.block_reason(1, ordinary) is None
    failed, close_closure, transition = stage.record_result(
        1,
        ordinary,
        _failed_stage_response(),
        required_skeleton_present=False,
        mutation_changed=None,
    )
    assert "authoring_stage_notice" not in _payload(failed)
    assert close_closure is False
    assert transition is None

    assert stage.block_reason(2, validation) is None
    validated, close_closure, transition = stage.record_result(
        2,
        validation,
        _successful_stage_response(),
        required_skeleton_present=False,
        mutation_changed=None,
    )
    assert "authoring_stage_notice" not in _payload(validated)
    assert close_closure is False
    assert transition is None

    assert stage.block_reason(3, ordinary) is None
    noticed, close_closure, transition = stage.record_result(
        3,
        ordinary,
        _successful_stage_response(),
        required_skeleton_present=False,
        mutation_changed=None,
    )
    assert _payload(noticed)["authoring_stage_notice"] == (
        budget_module._TIME_ONLY_CONVERGE_NOTICE
    )
    assert close_closure is False
    assert transition is None


def test_time_only_broker_passes_wall_limit_to_advisory_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    now = [0.0]
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 50.0
        noticed = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 1))
        )
        assert noticed["authoring_stage_notice"] == (
            budget_module._TIME_ONLY_CONVERGE_NOTICE
        )
        now[0] = 70.0
        urgent = _payload(forward_request_from_env(_request("list_draft_files", {}, 2)))
        assert urgent["authoring_stage_notice"] == (
            budget_module._TIME_ONLY_URGENT_NOTICE
        )
        after = _payload(
            forward_request_from_env(_request("read_generation_guide", {}, 3))
        )
        assert after["status"] == "ok"
        assert "stage" not in after
