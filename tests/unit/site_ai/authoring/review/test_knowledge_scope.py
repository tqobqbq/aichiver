from __future__ import annotations

from pathlib import Path
from threading import Event, Thread

import pytest

from aichiver.site_ai.authoring.review import assets as review_assets
from aichiver.site_ai.authoring.review import budgets as review_budgets
from aichiver.site_ai.authoring.review import paths as review_paths
from aichiver.site_ai.authoring.review import promotion as review_promotion
from aichiver.site_ai.authoring.review import snapshots as review_snapshots
from aichiver.site_ai.authoring.tools.context import SiteAiToolContext
from aichiver.site_ai.authoring.tools.facade import build_site_ai_tool_executor


_DEFAULT_CANDIDATE_SCOPE_ID = "job-test"


@pytest.mark.parametrize(
    "content",
    (
        "apex_id=-2147483648 was inspected",
        "package_id=-1 was selected",
        "job id: -7 completed",
    ),
)
def test_candidate_noise_detects_signed_run_specific_identifiers(
    content: str,
) -> None:
    assert "run_specific_identifier" in review_budgets.candidate_knowledge_noise_issues(
        content
    )


def test_default_knowledge_index_matches_checked_in_human_promotion_policy(
    tmp_path,
    monkeypatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: scripts_root)

    review_assets.ensure_global_knowledge()

    actual = review_assets.read_global_knowledge("index.md")["content"]
    expected = (
        Path(__file__).resolve().parents[5]
        / "scripts"
        / "site_packages"
        / "knowledge"
        / "index.md"
    ).read_text(encoding="utf-8")
    assert actual == expected
    assert "human-reviewed cross-site or site-type knowledge" in actual
    assert "supplements the canonical prompt and generation guide" in actual
    assert "may list or read these topics whenever they are useful" in actual
    assert "only explicit promotion by a human reviewer" in actual
    assert "future generation input" in actual
    assert "prior-run candidates are never input" in actual


def _executor(
    apex_domain_id: int,
    *,
    candidate_scope_id: str = _DEFAULT_CANDIDATE_SCOPE_ID,
):
    context = SiteAiToolContext(
        db=object(),  # Knowledge operations do not query the database.
        apex_domain_id=apex_domain_id,
        apex_hostname=f"apex-{apex_domain_id}.test",
        phase="build",
        candidate_knowledge_scope_id=candidate_scope_id,
    )
    executor = build_site_ai_tool_executor(context)
    assert executor is not None
    return executor


def test_candidate_knowledge_is_apex_private_with_virtual_paths(
    tmp_path,
    monkeypatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: scripts_root)
    first = _executor(11)
    second = _executor(22)

    candidate_path = "candidate/principles/general.md"
    assert first(
        "update_notes", {"path": candidate_path, "content": "first apex evidence"}
    )["path"] == candidate_path
    assert second(
        "update_notes", {"path": candidate_path, "content": "second apex evidence"}
    )["path"] == candidate_path

    knowledge_root = scripts_root / "site_packages" / "knowledge"
    assert (
        knowledge_root
        / "candidate"
        / "apex-11"
        / "scope-job-test"
        / "principles"
        / "general.md"
    ).read_text() == (
        "first apex evidence"
    )
    assert (
        knowledge_root
        / "candidate"
        / "apex-22"
        / "scope-job-test"
        / "principles"
        / "general.md"
    ).read_text() == (
        "second apex evidence"
    )
    assert not (knowledge_root / "candidate" / "general.md").exists()

    assert first("read_knowledge", {"path": candidate_path})["content"] == (
        "first apex evidence"
    )
    assert second("read_knowledge", {"path": candidate_path})["content"] == (
        "second apex evidence"
    )
    assert first("list_knowledge", {"scope": "candidate"})["items"] == [
        {
            "path": candidate_path,
            "bytes": len("first apex evidence"),
            "scope": "candidate",
        }
    ]
    assert second("list_knowledge", {"scope": "candidate"})["items"] == [
        {
            "path": candidate_path,
            "bytes": len("second apex evidence"),
            "scope": "candidate",
        }
    ]


def test_candidate_listing_never_exposes_other_apex_or_physical_namespace(
    tmp_path,
    monkeypatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: scripts_root)
    review_assets.ensure_global_knowledge([("shared.md", "approved guidance")])
    current_session = _executor(11)
    candidate_path = "candidate/principles/general.md"
    current_session(
        "update_notes", {"path": candidate_path, "content": "private evidence"}
    )

    unseen = _executor(22)
    assert unseen("list_knowledge", {"scope": "candidate"})["items"] == []
    assert unseen("read_knowledge", {"path": candidate_path})[
        "error"
    ] == "knowledge_not_found"

    visible = current_session("list_knowledge", {"scope": "all"})["items"]
    paths = [item["path"] for item in visible]
    assert paths == [candidate_path, "index.md", "shared.md"]
    assert all("apex-11" not in path and "apex-22" not in path for path in paths)


def test_prior_run_candidate_is_hidden_until_current_session_replaces_it(
    tmp_path,
    monkeypatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: scripts_root)
    review_assets.ensure_global_knowledge(
        [("principles/provenance.md", "approved provenance guidance")]
    )

    first_session = _executor(11, candidate_scope_id="job-first")
    first = "# Retry policy\n\nVerify a stable failure class before changing transport."
    assert first_session(
        "update_notes",
        {"path": "candidate/principles/retries.md", "content": first},
    )["status"] == "ok"
    assert first_session(
        "read_knowledge",
        {"path": "candidate/principles/retries.md"},
    )["content"] == first

    second_session = _executor(11, candidate_scope_id="job-second")
    initial_notes = second_session("read_notes", {})
    assert first not in str(initial_notes)
    assert "candidate/principles/retries.md" not in str(initial_notes)
    assert second_session(
        "list_knowledge",
        {"scope": "candidate"},
    )["items"] == []
    assert second_session(
        "list_knowledge",
        {"scope": "all"},
    )["items"] == [
        {
            "path": "index.md",
            "bytes": len(
                (
                    scripts_root
                    / "site_packages"
                    / "knowledge"
                    / "index.md"
                ).read_bytes()
            ),
            "scope": "approved",
        },
        {
            "path": "principles/provenance.md",
            "bytes": len("approved provenance guidance"),
            "scope": "approved",
        },
    ]
    hidden = second_session(
        "read_knowledge",
        {"path": "candidate/principles/retries.md"},
    )
    assert hidden == {
        "status": "error",
        "error": "knowledge_not_found",
        "message": "candidate topic is unavailable in this session",
    }
    assert second_session(
        "read_knowledge",
        {"path": "principles/provenance.md"},
    )["content"] == "approved provenance guidance"

    replacement = "# Retry policy\n\nBound retries and verify the alternate route independently."
    assert second_session(
        "update_notes",
        {"path": "candidate/principles/retries.md", "content": replacement},
    )["status"] == "ok"
    assert second_session(
        "read_knowledge",
        {"path": "candidate/principles/retries.md"},
    )["content"] == replacement


def test_reviewed_candidate_promotes_to_approved_with_digest_cas(
    tmp_path,
    monkeypatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: scripts_root)
    candidate_path = "candidate/principles/retries.md"
    session = _executor(11)
    assert session(
        "update_notes",
        {
            "path": candidate_path,
            "content": "Bound retries by failure class and preserve durable progress.",
        },
    )["status"] == "ok"
    digest = review_snapshots.candidate_knowledge_snapshot(
        apex_domain_id=11,
        candidate_scope_id=_DEFAULT_CANDIDATE_SCOPE_ID,
    )[
        candidate_path
    ]

    promoted = review_promotion.promote_candidate_knowledge(
        candidate_path,
        "principles/retries.md",
        "Bound retries by stable failure class and checkpoint completed work.",
        apex_domain_id=11,
        candidate_scope_id=_DEFAULT_CANDIDATE_SCOPE_ID,
        expected_candidate_sha256=digest,
    )

    assert promoted.endswith("knowledge/principles/retries.md")
    assert review_assets.read_global_knowledge("principles/retries.md")[
        "content"
    ].startswith("Bound retries")
    with pytest.raises(ValueError, match="changed during review"):
        review_promotion.promote_candidate_knowledge(
            candidate_path,
            "principles/retries.md",
            "A second reviewed value.",
            apex_domain_id=11,
            candidate_scope_id=_DEFAULT_CANDIDATE_SCOPE_ID,
            expected_candidate_sha256="0" * 64,
        )


def test_promotion_rechecks_site_noise_after_human_edit(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: tmp_path / "scripts")
    candidate_path = "candidate/site-types/forums/checkpoints.md"
    session = _executor(11)
    session(
        "update_notes",
        {
            "path": candidate_path,
            "content": "Checkpoint nested replies independently from thread pages.",
        },
    )
    digest = review_snapshots.candidate_knowledge_snapshot(
        apex_domain_id=11,
        candidate_scope_id=_DEFAULT_CANDIDATE_SCOPE_ID,
    )[
        candidate_path
    ]

    with pytest.raises(review_budgets.CandidateKnowledgeNoiseError):
        review_promotion.promote_candidate_knowledge(
            candidate_path,
            "site-types/forums/checkpoints.md",
            "Use currenttopic as the concrete schema key.",
            apex_domain_id=11,
            candidate_scope_id=_DEFAULT_CANDIDATE_SCOPE_ID,
            expected_candidate_sha256=digest,
            forbidden_terms=("currenttopic",),
        )


def test_candidate_virtual_path_cannot_select_an_apex_namespace(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: tmp_path / "scripts")
    result = _executor(11)(
        "update_notes",
        {"path": "candidate/apex-22/general.md", "content": "cross-apex attempt"},
    )

    assert result["status"] == "error"
    assert result["error"] == "invalid_knowledge_path"
    assert _executor(11)(
        "update_notes",
        {"path": "candidate/apex-performance.md", "content": "generic topic name"},
    )["error"] == "invalid_knowledge_path"
    assert _executor(11)(
        "update_notes",
        {
            "path": "candidate/principles/apex-performance.md",
            "content": "generic topic name",
        },
    )["status"] == "ok"


def test_knowledge_paths_reject_backslashes_before_storage(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: tmp_path / "scripts")

    result = _executor(11)(
        "update_notes",
        {
            "path": "candidate/principles/foo\\bar.md",
            "content": "reusable bounded guidance",
        },
    )

    assert result["status"] == "error"
    assert result["error"] == "invalid_knowledge_path"
    with pytest.raises(ValueError, match="forward slashes"):
        review_promotion.write_global_knowledge(
            "principles/foo\\bar.md",
            "approved guidance",
        )


@pytest.mark.parametrize(
    "path",
    [
        "candidate/general.md",
        "candidate/principles.md",
        "candidate/site-types/forums.md",
        "candidate/other/topic.md",
    ],
)
def test_candidate_writes_require_a_categorized_topic_path(
    tmp_path,
    monkeypatch,
    path: str,
) -> None:
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: tmp_path / "scripts")

    result = _executor(11)(
        "update_notes",
        {"path": path, "content": "reusable bounded guidance"},
    )

    assert result["status"] == "error"
    assert result["error"] == "invalid_knowledge_path"


def test_uncategorized_candidate_files_are_not_generation_visible(
    tmp_path,
    monkeypatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: scripts_root)
    uncategorized = (
        scripts_root
        / "site_packages"
        / "knowledge"
        / "candidate"
        / "apex-11"
        / "scope-job-test"
        / "general.md"
    )
    uncategorized.parent.mkdir(parents=True)
    uncategorized.write_text("uncategorized candidate secret", encoding="utf-8")

    assert review_snapshots.candidate_knowledge_snapshot(
        apex_domain_id=11,
        candidate_scope_id=_DEFAULT_CANDIDATE_SCOPE_ID,
    ) == {}
    assert review_assets.list_global_knowledge(
        scope="candidate",
        candidate_apex_domain_id=11,
        candidate_scope_id=_DEFAULT_CANDIDATE_SCOPE_ID,
    ) == []

    monkeypatch.setattr(review_budgets, "CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX", 1)
    executor = _executor(11)
    result = executor(
        "update_notes",
        {
            "path": "candidate/principles/general.md",
            "content": "new categorized guidance",
        },
    )
    assert result["status"] == "ok"
    assert executor("list_knowledge", {"scope": "candidate"})["items"] == [
        {
            "path": "candidate/principles/general.md",
            "bytes": len("new categorized guidance"),
            "scope": "candidate",
        }
    ]


def test_unscoped_global_helpers_cannot_seed_or_write_candidate_topics(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: tmp_path / "scripts")

    with pytest.raises(ValueError, match="apex-scoped candidate writer"):
        review_promotion.write_global_knowledge(
            "candidate/principles/general.md",
            "unscoped candidate",
        )
    with pytest.raises(ValueError, match="approved knowledge seed"):
        review_assets.ensure_global_knowledge(
            [("candidate/principles/general.md", "candidate disguised as approved")]
        )


def test_candidate_storage_helpers_fail_closed_without_apex_scope(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: tmp_path / "scripts")

    with pytest.raises(ValueError, match="listing requires an apex scope"):
        review_assets.list_global_knowledge(scope="candidate")
    with pytest.raises(ValueError, match="reading requires an apex scope"):
        review_assets.read_global_knowledge("candidate/general.md")


def test_topic_prefix_progressively_lists_approved_and_current_candidate(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: tmp_path / "scripts")
    review_assets.ensure_global_knowledge(
        [
            ("principles/provenance.md", "approved provenance guidance"),
            ("site-types/forums/pagination.md", "approved forum guidance"),
            ("site-types/search/results.md", "approved search guidance"),
        ]
    )
    executor = _executor(11)
    written = executor(
        "update_notes",
        {
            "path": "candidate/site-types/forums/incremental.md",
            "content": (
                "# Incremental forum discovery\n\n"
                "Use stable thread identity and verify ordering before stopping pagination."
            ),
        },
    )
    assert written["status"] == "ok"

    approved = executor(
        "list_knowledge",
        {"scope": "approved", "prefix": "site-types/forums"},
    )
    assert [row["path"] for row in approved["items"]] == [
        "site-types/forums/pagination.md"
    ]
    combined = executor(
        "list_knowledge",
        {"scope": "all", "prefix": "candidate/site-types/forums"},
    )
    assert [row["path"] for row in combined["items"]] == [
        "candidate/site-types/forums/incremental.md",
        "site-types/forums/pagination.md",
    ]
    assert executor(
        "read_knowledge",
        {"path": "candidate/site-types/forums/incremental.md", "max_chars": 28},
    )["has_more"] is True
    assert executor(
        "list_knowledge",
        {"scope": "approved", "prefix": "../private"},
    )["error"] == "invalid_knowledge_request"


def test_candidate_replacement_is_de_noised_and_never_mutates_approved(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: tmp_path / "scripts")
    approved_path = "site-types/forums/pagination.md"
    candidate_path = "candidate/site-types/forums/pagination.md"
    review_assets.ensure_global_knowledge([(approved_path, "frozen approved")])
    executor = _executor(11)

    assert executor(
        "update_notes",
        {"path": approved_path, "content": "attempt to edit approved"},
    )["error"] == "invalid_knowledge_path"
    noisy = executor(
        "update_notes",
        {
            "path": candidate_path,
            "content": (
                "Current run failed at https://apex-11.test/thread/1234 on 2026-07-25; "
                "selector: .thread-card and capture_id=42."
            ),
        },
    )
    assert noisy["error"] == "candidate_knowledge_noise"
    assert set(noisy["issues"]) == {
        "current_site_term",
        "literal_selector",
        "literal_url",
        "run_specific_identifier",
        "run_specific_timestamp",
        "transient_run_log",
    }

    first = "# Forum pagination\n\nA longer reusable principle with limits and verification."
    compact = "# Forum pagination\n\nVerify ordering before an incremental stop."
    assert executor(
        "update_notes",
        {"path": candidate_path, "content": first},
    )["status"] == "ok"
    assert executor(
        "update_notes",
        {"path": candidate_path, "content": compact},
    )["status"] == "ok"
    assert executor(
        "read_knowledge",
        {"path": candidate_path},
    )["content"] == compact
    assert executor(
        "read_knowledge",
        {"path": approved_path},
    )["content"] == "frozen approved"


def test_candidate_knowledge_enforces_host_byte_and_apex_budgets(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: tmp_path / "scripts")
    executor = _executor(11)

    monkeypatch.setattr(review_budgets, "CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES", 8)
    assert executor(
        "update_notes",
        {"path": "candidate/principles/large.md", "content": "é" * 5},
    )["error"] == "candidate_knowledge_budget"

    monkeypatch.setattr(review_budgets, "CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES", 100)
    monkeypatch.setattr(review_budgets, "CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX", 2)
    monkeypatch.setattr(review_budgets, "CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX", 100)
    assert executor(
        "update_notes", {"path": "candidate/principles/alpha.md", "content": "aaaaaa"}
    )["status"] == "ok"
    assert executor(
        "update_notes", {"path": "candidate/principles/beta.md", "content": "bbbb"}
    )["status"] == "ok"
    assert executor(
        "update_notes", {"path": "candidate/principles/gamma.md", "content": "cccc"}
    )["error"] == "candidate_knowledge_budget"

    monkeypatch.setattr(review_budgets, "CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX", 10)
    assert executor(
        "update_notes", {"path": "candidate/principles/alpha.md", "content": "aaaaaaa"}
    )["error"] == "candidate_knowledge_budget"
    assert executor(
        "update_notes", {"path": "candidate/principles/alpha.md", "content": "aaaaa"}
    )["status"] == "ok"


def test_candidate_knowledge_snapshot_uses_virtual_paths(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: tmp_path / "scripts")
    executor = _executor(11)
    written = executor(
        "update_notes",
        {"path": "candidate/principles/content.md", "content": "bounded guidance"},
    )

    assert written == {
        "status": "ok",
        "asset": "candidate_knowledge",
        "path": "candidate/principles/content.md",
        "bytes": len("bounded guidance".encode()),
    }
    snapshot = review_snapshots.candidate_knowledge_snapshot(
        apex_domain_id=11,
        candidate_scope_id=_DEFAULT_CANDIDATE_SCOPE_ID,
    )
    assert list(snapshot) == ["candidate/principles/content.md"]
    assert len(snapshot["candidate/principles/content.md"]) == 64


def test_same_apex_candidate_scopes_are_physically_isolated_and_cleanup_is_exact(
    tmp_path,
    monkeypatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: scripts_root)
    review_assets.ensure_global_knowledge(
        [("principles/approved.md", "approved guidance")]
    )
    first = _executor(11, candidate_scope_id="job-first")
    second = _executor(11, candidate_scope_id="job-second")
    path = "candidate/principles/isolation.md"

    assert first("update_notes", {"path": path, "content": "first guidance"})[
        "status"
    ] == "ok"
    assert second("update_notes", {"path": path, "content": "second guidance"})[
        "status"
    ] == "ok"
    assert first("read_knowledge", {"path": path})["content"] == "first guidance"
    assert second("read_knowledge", {"path": path})["content"] == "second guidance"

    first_listing = first("list_knowledge", {"scope": "all"})
    assert "scope-job-" not in str(first_listing)
    assert "apex-11" not in str(first_listing)
    assert review_assets.remove_candidate_knowledge_scope(
        apex_domain_id=11,
        candidate_scope_id="job-first",
    ) is True
    assert review_assets.remove_candidate_knowledge_scope(
        apex_domain_id=11,
        candidate_scope_id="job-first",
    ) is False
    assert review_snapshots.candidate_knowledge_snapshot(
        apex_domain_id=11,
        candidate_scope_id="job-first",
    ) == {}
    assert second("read_knowledge", {"path": path})["content"] == "second guidance"
    assert review_assets.read_global_knowledge("principles/approved.md")[
        "content"
    ] == "approved guidance"


@pytest.mark.parametrize(
    "candidate_scope_id",
    [None, "", "../job", "job/one", "job.one", "Job-one", "job_one", "a" * 97, 7, True],
)
def test_candidate_scope_ids_fail_closed(candidate_scope_id: object) -> None:
    with pytest.raises(ValueError, match="bounded host scope"):
        review_snapshots.candidate_knowledge_snapshot(
            apex_domain_id=11,
            candidate_scope_id=candidate_scope_id,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("link_level", ["candidate-root", "scope-root"])
def test_candidate_scope_cleanup_refuses_symlinked_roots(
    tmp_path,
    monkeypatch,
    link_level: str,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: scripts_root)
    knowledge_root = scripts_root / "site_packages" / "knowledge"
    external = tmp_path / "outside"
    external.mkdir()
    sentinel = external / "sentinel.md"
    sentinel.write_text("must survive", encoding="utf-8")

    if link_level == "candidate-root":
        knowledge_root.mkdir(parents=True)
        (knowledge_root / "candidate").symlink_to(external, target_is_directory=True)
    else:
        apex_root = knowledge_root / "candidate" / "apex-11"
        apex_root.mkdir(parents=True)
        (apex_root / "scope-job-test").symlink_to(
            external,
            target_is_directory=True,
        )

    with pytest.raises(ValueError, match="symlink"):
        review_assets.remove_candidate_knowledge_scope(
            apex_domain_id=11,
            candidate_scope_id=_DEFAULT_CANDIDATE_SCOPE_ID,
        )
    assert sentinel.read_text(encoding="utf-8") == "must survive"


def test_read_notes_never_exposes_the_physical_draft_path(
    tmp_path,
    monkeypatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    draft = tmp_path / "runs" / "secret-evaluation" / "drafts" / "new"
    draft.mkdir(parents=True)
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: scripts_root)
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


def test_round_snapshot_seals_replaced_added_and_deleted_approved_bytes(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: tmp_path / "scripts")
    review_assets.ensure_global_knowledge(
        [
            ("principles/stable.md", "stable before"),
            ("principles/deleted.md", "deleted before"),
        ]
    )
    executor = _executor(11)
    original_notes = executor("read_notes", {})

    review_promotion.write_reviewed_global_knowledge(
        "principles/stable.md",
        "stable after",
        expected_approved_sha256=review_promotion.approved_knowledge_sha256(
            "principles/stable.md"
        ),
    )
    review_promotion.write_reviewed_global_knowledge(
        "principles/added.md",
        "added after",
        expected_approved_sha256=review_promotion.APPROVED_KNOWLEDGE_ABSENT,
    )
    review_promotion.write_reviewed_global_knowledge(
        "index.md",
        "replacement index",
        expected_approved_sha256=review_promotion.approved_knowledge_sha256(
            "index.md"
        ),
    )
    knowledge_root = tmp_path / "scripts" / "site_packages" / "knowledge"
    (knowledge_root / "principles" / "deleted.md").unlink()

    listed = executor("list_knowledge", {"scope": "approved"})
    assert [row["path"] for row in listed["items"]] == [
        "index.md",
        "principles/deleted.md",
        "principles/stable.md",
    ]
    assert executor(
        "read_knowledge", {"path": "principles/stable.md"}
    )["content"] == "stable before"
    assert executor(
        "read_knowledge", {"path": "principles/deleted.md"}
    )["content"] == "deleted before"
    assert executor(
        "read_knowledge", {"path": "principles/added.md"}
    )["content"] == ""
    assert executor("read_notes", {}) == original_notes


def test_snapshot_capture_waits_for_inflight_approved_replacement(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(review_paths, "scripts_root", lambda _configured=None: tmp_path / "scripts")
    review_assets.ensure_global_knowledge([("principles/stable.md", "before")])
    expected = review_promotion.approved_knowledge_sha256("principles/stable.md")
    replacement_entered = Event()
    release_replacement = Event()
    real_replace = review_paths.atomic_replace_plain_file

    def blocked_replace(path, payload):
        replacement_entered.set()
        assert release_replacement.wait(timeout=5)
        real_replace(path, payload)

    monkeypatch.setattr(review_promotion, "atomic_replace_plain_file", blocked_replace)
    failures: list[BaseException] = []
    captured: list[review_snapshots.ApprovedKnowledgeSnapshot] = []

    def promote() -> None:
        try:
            review_promotion.write_reviewed_global_knowledge(
                "principles/stable.md",
                "after",
                expected_approved_sha256=expected,
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            failures.append(exc)

    def capture() -> None:
        try:
            captured.append(review_snapshots.capture_approved_knowledge_snapshot())
        except BaseException as exc:  # pragma: no cover - surfaced below
            failures.append(exc)

    promotion_thread = Thread(target=promote)
    capture_thread = Thread(target=capture)
    promotion_thread.start()
    assert replacement_entered.wait(timeout=5)
    capture_thread.start()
    try:
        capture_thread.join(timeout=0.1)
        assert capture_thread.is_alive()
    finally:
        release_replacement.set()
    promotion_thread.join(timeout=5)
    capture_thread.join(timeout=5)

    assert not promotion_thread.is_alive()
    assert not capture_thread.is_alive()
    assert failures == []
    assert captured[0].get("principles/stable.md").payload == b"after"
