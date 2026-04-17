import webarchiver.script_context as script_context_module
from webarchiver.script_context import ScriptContext


def test_script_context_type_exists() -> None:
    assert ScriptContext is not None


def test_script_context_trial_methods_delegate_to_governance_service(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    calls: list[tuple[str, tuple[object, ...]]] = []

    class FakeGovernanceService:
        def record_trial(self, db_arg, script_id, **kwargs):
            calls.append(("record_trial", (db_arg, script_id, kwargs)))
            return "trial-row"

        def get_trial_summary(self, db_arg, script_id):
            calls.append(("get_trial_summary", (db_arg, script_id)))
            return {"script_id": script_id}

        def can_enable_ddl(self, db_arg, script_id):
            calls.append(("can_enable_ddl", (db_arg, script_id)))
            return True

    monkeypatch.setattr(script_context_module, "GovernanceService", FakeGovernanceService)

    assert (
        ctx.record_trial(
            capture_kind="get",
            capture_id=1,
            success=True,
            self_validation_passed=True,
            validation_report_json=None,
        )
        == "trial-row"
    )
    assert ctx.trial_summary() == {"script_id": 7}
    assert ctx.can_enable_real_ddl() is True
    assert calls == [
        (
            "record_trial",
            (
                db,
                7,
                {
                    "capture_kind": "get",
                    "capture_id": 1,
                    "success": True,
                    "self_validation_passed": True,
                    "validation_report_json": None,
                },
            ),
        ),
        ("get_trial_summary", (db, 7)),
        ("can_enable_ddl", (db, 7)),
    ]


def test_script_context_uses_storage_helpers_without_workspace_id(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    calls: list[tuple[str, tuple[object, ...]]] = []

    monkeypatch.setattr(
        "webarchiver.script_context.get_or_create_apex_domain",
        lambda *args: calls.append(("apex", args)) or "apex-row",
    )
    monkeypatch.setattr(
        "webarchiver.script_context.get_or_create_full_domain",
        lambda *args: calls.append(("full", args)) or "full-row",
    )
    monkeypatch.setattr(
        "webarchiver.script_context.get_or_create_url",
        lambda *args: calls.append(("url", args)) or "url-row",
    )
    monkeypatch.setattr(
        "webarchiver.script_context.store_get_artifact",
        lambda *args: calls.append(("artifact", args)) or "artifact-row",
    )

    assert ctx.get_or_create_apex_domain("https://example.com") == "apex-row"
    assert ctx.get_or_create_full_domain("https://example.com") == "full-row"
    assert ctx.get_or_create_url("https://example.com", "post") == "url-row"
    assert ctx.store_get_artifact(b"data", "text/html") == "artifact-row"

    assert calls == [
        ("apex", (db, "https://example.com")),
        ("full", (db, "https://example.com")),
        ("url", (db, "https://example.com", "post")),
        ("artifact", (db, b"data", "text/html")),
    ]
