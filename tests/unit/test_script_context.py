from types import SimpleNamespace

from webarchiver.script_context import ScriptContext


def test_script_context_type_exists() -> None:
    assert ScriptContext is not None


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
