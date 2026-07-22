from __future__ import annotations

import pytest

from webarchiver.site_ai import review_assets
from webarchiver.site_ai.tools import SiteAiToolContext, build_site_ai_tool_executor


def _executor(apex_domain_id: int):
    context = SiteAiToolContext(
        db=object(),  # Knowledge operations do not query the database.
        apex_domain_id=apex_domain_id,
        apex_hostname=f"apex-{apex_domain_id}.test",
        phase="select",
    )
    executor = build_site_ai_tool_executor(context)
    assert executor is not None
    return executor


def test_candidate_knowledge_is_apex_private_with_virtual_paths(
    tmp_path,
    monkeypatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "get_script_root", lambda: scripts_root)
    first = _executor(11)
    second = _executor(22)

    assert first("update_notes", {"content": "first apex evidence"})["path"] == (
        "candidate/general.md"
    )
    assert second("update_notes", {"content": "second apex evidence"})["path"] == (
        "candidate/general.md"
    )

    knowledge_root = scripts_root / "site_packages" / "knowledge"
    assert (knowledge_root / "candidate" / "apex-11" / "general.md").read_text() == (
        "first apex evidence"
    )
    assert (knowledge_root / "candidate" / "apex-22" / "general.md").read_text() == (
        "second apex evidence"
    )
    assert not (knowledge_root / "candidate" / "general.md").exists()

    assert first("read_knowledge", {"path": "candidate/general.md"})["content"] == (
        "first apex evidence"
    )
    assert second("read_knowledge", {"path": "candidate/general.md"})["content"] == (
        "second apex evidence"
    )
    assert first("list_knowledge", {"scope": "candidate"})["items"] == [
        {
            "path": "candidate/general.md",
            "bytes": len("first apex evidence"),
            "scope": "candidate",
        }
    ]
    assert second("list_knowledge", {"scope": "candidate"})["items"] == [
        {
            "path": "candidate/general.md",
            "bytes": len("second apex evidence"),
            "scope": "candidate",
        }
    ]


def test_candidate_listing_never_exposes_other_apex_or_physical_namespace(
    tmp_path,
    monkeypatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "get_script_root", lambda: scripts_root)
    review_assets.ensure_global_knowledge([("shared.md", "approved guidance")])
    _executor(11)("update_notes", {"content": "private evidence"})

    unseen = _executor(22)
    assert unseen("list_knowledge", {"scope": "candidate"})["items"] == []
    assert unseen("read_knowledge", {"path": "candidate/general.md"})["content"] == ""

    visible = _executor(11)("list_knowledge", {"scope": "all"})["items"]
    paths = [item["path"] for item in visible]
    assert paths == ["candidate/general.md", "index.md", "shared.md"]
    assert all("apex-11" not in path and "apex-22" not in path for path in paths)


def test_candidate_virtual_path_cannot_select_an_apex_namespace(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(review_assets, "get_script_root", lambda: tmp_path / "scripts")
    result = _executor(11)(
        "update_notes",
        {"path": "candidate/apex-22/general.md", "content": "cross-apex attempt"},
    )

    assert result["status"] == "error"
    assert result["error"] == "invalid_knowledge_path"
    assert _executor(11)(
        "update_notes",
        {"path": "candidate/apex-performance.md", "content": "generic topic name"},
    )["status"] == "ok"


def test_candidate_storage_helpers_fail_closed_without_apex_scope(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(review_assets, "get_script_root", lambda: tmp_path / "scripts")

    with pytest.raises(ValueError, match="listing requires an apex scope"):
        review_assets.list_global_knowledge(scope="candidate")
    with pytest.raises(ValueError, match="reading requires an apex scope"):
        review_assets.read_global_knowledge("candidate/general.md")


def test_read_notes_never_exposes_the_physical_draft_path(
    tmp_path,
    monkeypatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    draft = tmp_path / "runs" / "secret-evaluation" / "drafts" / "new"
    draft.mkdir(parents=True)
    monkeypatch.setattr(review_assets, "get_script_root", lambda: scripts_root)
    context = SiteAiToolContext(
        db=object(),
        apex_domain_id=11,
        apex_hostname="example.test",
        phase="build",
        package_path=str(draft),
    )
    executor = build_site_ai_tool_executor(context)
    assert executor is not None

    result = executor("read_notes", {})

    assert result["status"] == "ok"
    assert "package_path" not in result
    assert str(draft) not in str(result)
