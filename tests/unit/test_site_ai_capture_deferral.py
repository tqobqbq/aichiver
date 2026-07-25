from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from webarchiver.script_runtime.contracts import CaptureDeferred
from webarchiver.site_ai.records import PRODUCTION_STAGE, STAGING_STAGE


@pytest.mark.parametrize("stage", [STAGING_STAGE, PRODUCTION_STAGE])
def test_capture_policy_deferral_never_mutates_package_governance(
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    from webarchiver.site_ai import execution

    staging = stage == STAGING_STAGE
    staging_run_id = "run-1" if staging else None
    package = SimpleNamespace(
        id=11,
        apex_domain_id=2,
        script_id=7,
        package_path="/tmp/pkg",
        staging_run_id=staging_run_id,
        status="staging" if staging else "approved",
    )
    trial = SimpleNamespace(
        id=13,
        site_package_id=11,
        apex_domain_id=2,
        script_id=7,
        staging_run_id="run-1",
    )
    events: list[str] = []

    def defer(*_args: object, **_kwargs: object) -> object:
        raise CaptureDeferred(reason="recent_failure_backoff")

    service = execution.SiteAiExecutionService(
        load_script_module_fn=lambda _path: None,
        execute_with_script=defer,
    )
    service.route_package_script = lambda *_args, **_kwargs: execution.SiteAiRouteSelection(
        route_name="0",
        script=SimpleNamespace(id=7, script_path="/tmp/pkg/0.py"),
    )
    service.trial_context = lambda *_args, **_kwargs: nullcontext()
    monkeypatch.setattr(execution, "current_trial_run", lambda *_args: trial)
    monkeypatch.setattr(execution, "load_template_contract", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        execution,
        "record_trial_failure",
        lambda *_args, **_kwargs: events.append("trial_failure"),
    )
    monkeypatch.setattr(
        execution,
        "freeze_package_for_failure",
        lambda *_args, **_kwargs: events.append("freeze"),
    )
    db = SimpleNamespace(
        rollback=lambda: events.append("rollback"),
        commit=lambda: events.append("commit"),
    )

    with pytest.raises(CaptureDeferred, match="recent_failure_backoff"):
        service.execute_package(
            db,
            url="https://example.com/a",
            package=package,
            stage=stage,
        )

    assert events == ["rollback"]
