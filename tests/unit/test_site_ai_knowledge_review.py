from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from scripts import benchmark_site_ai_real_generation as benchmark
from scripts import review_site_ai_candidate_knowledge as review_cli
from webarchiver.site_ai import knowledge_review, review_assets


_CANDIDATE_SCOPE_ID = "job-test"


def _seed_candidate(
    scripts_root: Path,
    *,
    apex_id: int = 11,
) -> tuple[str, str, review_assets.CandidateKnowledgeBaseline]:
    baseline = review_assets.capture_candidate_knowledge_baseline(
        apex_domain_id=apex_id,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    candidate_path = "candidate/site-types/forums/incremental.md"
    review_assets.write_candidate_knowledge(
        candidate_path,
        "# Incremental discovery\n\nVerify stable ordering before an incremental stop.",
        apex_domain_id=apex_id,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    digest = review_assets.candidate_knowledge_snapshot(
        apex_domain_id=apex_id,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )[
        candidate_path
    ]
    return candidate_path, digest, baseline


def test_review_snapshot_survives_fresh_candidate_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    candidate_path, candidate_sha256, baseline = _seed_candidate(scripts_root)
    review_assets.write_candidate_knowledge(
        "candidate/principles/other-job.md",
        "This guidance belongs to a different workflow.",
        apex_domain_id=11,
        candidate_scope_id="job-other",
    )
    destination = tmp_path / "round-r77" / "candidate-knowledge-review"
    forbidden_literals = (
        "Example.Test",
        "current subject",
        "http://127.0.0.1:20171",
        "sk-test-only-never-real-credential",
        "Straße",
    )

    summary = knowledge_review.capture_candidate_review_snapshot(
        destination,
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
        candidate_baseline=baseline,
        forbidden_terms=forbidden_literals,
        captured_at="2026-08-09T00:00:00+00:00",
    )
    manifest_payload = (destination / "manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(manifest_payload)
    assert review_assets.remove_candidate_knowledge_scope(
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    ) is True
    snapshot = knowledge_review.load_candidate_review_snapshot(
        destination / "manifest.json",
        expected_snapshot_sha256=str(summary["snapshot_sha256"]),
    )

    assert review_assets.candidate_knowledge_snapshot(
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    ) == {}
    assert set(
        review_assets.candidate_knowledge_snapshot(
            apex_domain_id=11,
            candidate_scope_id="job-other",
        )
    ) == {"candidate/principles/other-job.md"}
    assert snapshot.apex_domain_id == 11
    assert summary["profile"] == "webarchiver-site-ai-candidate-knowledge-review-v3"
    assert manifest["candidate_baseline"] == summary["candidate_baseline"]
    assert manifest["candidate_baseline"]["topic_count"] == 0
    assert snapshot.candidate_baseline_sha256 == baseline.sha256
    assert snapshot.candidate_baseline_topic_count == 0
    assert _CANDIDATE_SCOPE_ID not in manifest_payload
    assert "job-other" not in manifest_payload
    assert "scope-job-" not in manifest_payload
    assert "review_forbidden_terms" not in manifest
    assert manifest["review_forbidden_literal_digests"]["profile"] == (
        "webarchiver-site-ai-forbidden-literal-digests-v1"
    )
    assert len(manifest["review_forbidden_literal_digests"]["checks"]) == len(
        forbidden_literals
    )
    assert len(snapshot.forbidden_literal_salt) == 32
    assert len(snapshot.forbidden_literal_digests) == len(forbidden_literals)
    for literal in forbidden_literals:
        assert literal not in manifest_payload
        assert literal.casefold() not in manifest_payload
    assert [(topic.candidate_path, topic.sha256) for topic in snapshot.topics] == [
        (candidate_path, candidate_sha256)
    ]
    assert b"Verify stable ordering" in snapshot.topics[0].payload
    assert summary["automatic_promotion"] is False
    assert summary["requires_explicit_review"] is True


def test_empty_review_snapshot_is_durable_and_loadable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(review_assets, "scripts_root", lambda: tmp_path / "scripts")
    destination = tmp_path / "empty-snapshot"
    baseline = review_assets.capture_candidate_knowledge_baseline(
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )

    summary = knowledge_review.capture_candidate_review_snapshot(
        destination,
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
        candidate_baseline=baseline,
        captured_at="2026-08-09T00:00:00+00:00",
    )
    snapshot = knowledge_review.load_candidate_review_snapshot(
        destination / "manifest.json",
        expected_snapshot_sha256=str(summary["snapshot_sha256"]),
    )

    assert summary["topic_count"] == 0
    assert summary["bytes"] == 0
    assert snapshot.topics == ()


def test_review_snapshot_contains_only_topics_changed_after_sealed_baseline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(review_assets, "scripts_root", lambda: tmp_path / "scripts")
    unchanged_path = "candidate/principles/unchanged.md"
    changed_path = "candidate/principles/changed.md"
    new_path = "candidate/site-types/forums/new.md"
    for path, content in (
        (unchanged_path, "Keep this earlier proposal unchanged."),
        (changed_path, "Earlier proposal before this invocation."),
    ):
        review_assets.write_candidate_knowledge(
            path,
            content,
            apex_domain_id=11,
            candidate_scope_id=_CANDIDATE_SCOPE_ID,
        )
    baseline = review_assets.capture_candidate_knowledge_baseline(
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    review_assets.write_candidate_knowledge(
        changed_path,
        "Replacement generic guidance from this invocation.",
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    review_assets.write_candidate_knowledge(
        new_path,
        "New generic forum guidance from this invocation.",
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )

    destination = tmp_path / "delta-snapshot"
    summary = knowledge_review.capture_candidate_review_snapshot(
        destination,
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
        candidate_baseline=baseline,
        captured_at="2026-08-09T00:00:00+00:00",
    )
    snapshot = knowledge_review.load_candidate_review_snapshot(
        destination / "manifest.json",
        expected_snapshot_sha256=str(summary["snapshot_sha256"]),
    )

    assert baseline.topic_count == 2
    assert summary["candidate_baseline"] == {
        "profile": "webarchiver-site-ai-candidate-knowledge-baseline-summary-v1",
        "topic_count": 2,
        "sha256": baseline.sha256,
    }
    assert [topic.candidate_path for topic in snapshot.topics] == [
        changed_path,
        new_path,
    ]
    assert unchanged_path not in (destination / "manifest.json").read_text(
        encoding="utf-8"
    )


def test_invocation_baseline_seal_is_durable_and_hidden_from_knowledge_listing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    old_path = "candidate/principles/earlier.md"
    review_assets.write_candidate_knowledge(
        old_path,
        "Reusable guidance from before the invocation.",
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    sealed = review_assets.seal_candidate_knowledge_invocation_baseline(
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    review_assets.write_candidate_knowledge(
        "candidate/principles/new.md",
        "Reusable guidance proposed after the seal.",
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )

    loaded = review_assets.load_candidate_knowledge_invocation_baseline(
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    listed = review_assets.list_global_knowledge(
        scope="candidate",
        candidate_apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    seal_path = (
        scripts_root
        / "site_packages"
        / "knowledge"
        / "candidate"
        / "apex-11"
        / "scope-job-test"
        / ".invocation-baseline.json"
    )

    assert loaded == sealed
    assert set(sealed.as_dict()) == {old_path}
    assert {str(item["path"]) for item in listed} == {
        old_path,
        "candidate/principles/new.md",
    }
    assert _CANDIDATE_SCOPE_ID not in seal_path.read_text(encoding="utf-8")


def test_review_snapshot_rejects_a_baseline_from_another_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(review_assets, "scripts_root", lambda: tmp_path / "scripts")
    baseline = review_assets.capture_candidate_knowledge_baseline(
        apex_domain_id=11,
        candidate_scope_id="job-other",
    )

    with pytest.raises(ValueError, match="baseline scope does not match"):
        knowledge_review.capture_candidate_review_snapshot(
            tmp_path / "wrong-scope",
            apex_domain_id=11,
            candidate_scope_id=_CANDIDATE_SCOPE_ID,
            candidate_baseline=baseline,
        )


def test_capture_self_validation_refuses_unmanifested_topic_before_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(review_assets, "scripts_root", lambda: tmp_path / "scripts")
    destination = tmp_path / "snapshot"
    baseline = review_assets.capture_candidate_knowledge_baseline(
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    original_write = knowledge_review._write_new_file

    def write_with_unmanifested_topic(path: Path, payload: bytes) -> None:
        original_write(path, payload)
        if path.name == "manifest.json":
            extra = path.parent / "topics" / "principles" / "unmanifested.md"
            original_write(extra, b"unmanifested")

    monkeypatch.setattr(knowledge_review, "_write_new_file", write_with_unmanifested_topic)

    with pytest.raises(ValueError, match="unmanifested topic files"):
        knowledge_review.capture_candidate_review_snapshot(
            destination,
            apex_domain_id=11,
            candidate_scope_id=_CANDIDATE_SCOPE_ID,
            candidate_baseline=baseline,
        )

    assert not destination.exists()


def test_review_snapshot_digest_and_topic_bytes_are_both_cas_bound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(review_assets, "scripts_root", lambda: tmp_path / "scripts")
    _candidate_path, _candidate_sha256, baseline = _seed_candidate(
        tmp_path / "scripts"
    )
    destination = tmp_path / "snapshot"
    summary = knowledge_review.capture_candidate_review_snapshot(
        destination,
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
        candidate_baseline=baseline,
    )
    digest = str(summary["snapshot_sha256"])

    with pytest.raises(ValueError, match="snapshot changed"):
        knowledge_review.load_candidate_review_snapshot(
            destination / "manifest.json",
            expected_snapshot_sha256="0" * 64,
        )

    topic = destination / "topics" / "site-types" / "forums" / "incremental.md"
    topic.write_text("tampered", encoding="utf-8")
    with pytest.raises(ValueError, match="topic changed"):
        knowledge_review.load_candidate_review_snapshot(
            destination / "manifest.json",
            expected_snapshot_sha256=digest,
        )


def test_legacy_v2_review_snapshot_remains_loadable_for_manual_promotion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(review_assets, "scripts_root", lambda: tmp_path / "scripts")
    candidate_path, candidate_sha256, baseline = _seed_candidate(
        tmp_path / "scripts"
    )
    destination = tmp_path / "legacy-snapshot"
    summary = knowledge_review.capture_candidate_review_snapshot(
        destination,
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
        candidate_baseline=baseline,
        captured_at="2026-08-09T00:00:00+00:00",
    )
    manifest_path = destination / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert summary["profile"] == "webarchiver-site-ai-candidate-knowledge-review-v3"
    manifest["profile"] = "webarchiver-site-ai-candidate-knowledge-review-v2"
    manifest.pop("candidate_baseline")
    payload = knowledge_review._json_bytes(manifest)
    manifest_path.write_bytes(payload)

    snapshot = knowledge_review.load_candidate_review_snapshot(
        manifest_path,
        expected_snapshot_sha256=hashlib.sha256(payload).hexdigest(),
    )

    assert snapshot.profile == "webarchiver-site-ai-candidate-knowledge-review-v2"
    assert snapshot.candidate_baseline_sha256 is None
    assert snapshot.candidate_baseline_topic_count is None
    assert [(topic.candidate_path, topic.sha256) for topic in snapshot.topics] == [
        (candidate_path, candidate_sha256)
    ]


def test_review_snapshot_rejects_oversized_live_topic_before_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    baseline = review_assets.capture_candidate_knowledge_baseline(
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    topic = (
        scripts_root
        / "site_packages"
        / "knowledge"
        / "candidate"
        / "apex-11"
        / "scope-job-test"
        / "principles"
        / "oversized.md"
    )
    topic.parent.mkdir(parents=True)
    topic.write_text("界" * 4097, encoding="utf-8")
    destination = tmp_path / "snapshot"

    with pytest.raises(ValueError, match="topic exceeds its byte budget"):
        knowledge_review.capture_candidate_review_snapshot(
            destination,
            apex_domain_id=11,
            candidate_scope_id=_CANDIDATE_SCOPE_ID,
            candidate_baseline=baseline,
        )

    assert not destination.exists()


def test_review_snapshot_rejects_live_count_and_total_budget_violations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    baseline = review_assets.capture_candidate_knowledge_baseline(
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    review_assets.write_candidate_knowledge(
        "candidate/principles/alpha.md",
        "aaaaaa",
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    review_assets.write_candidate_knowledge(
        "candidate/principles/beta.md",
        "bbbbbb",
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )

    monkeypatch.setattr(knowledge_review, "CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX", 1)
    with pytest.raises(ValueError, match="topic-count budget"):
        knowledge_review.capture_candidate_review_snapshot(
            tmp_path / "count-snapshot",
            apex_domain_id=11,
            candidate_scope_id=_CANDIDATE_SCOPE_ID,
            candidate_baseline=baseline,
        )

    monkeypatch.setattr(knowledge_review, "CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX", 8)
    monkeypatch.setattr(
        knowledge_review,
        "CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX",
        10,
    )
    with pytest.raises(ValueError, match="total byte budget"):
        knowledge_review.capture_candidate_review_snapshot(
            tmp_path / "total-snapshot",
            apex_domain_id=11,
            candidate_scope_id=_CANDIDATE_SCOPE_ID,
            candidate_baseline=baseline,
        )


def test_snapshot_promotion_requires_review_attestation_and_all_cas_states(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    candidate_path, candidate_sha256, baseline = _seed_candidate(scripts_root)
    destination = tmp_path / "snapshot"
    summary = knowledge_review.capture_candidate_review_snapshot(
        destination,
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
        candidate_baseline=baseline,
        forbidden_terms=("example.test", "current subject", "Straße"),
    )
    snapshot_sha256 = str(summary["snapshot_sha256"])
    manifest = destination / "manifest.json"
    assert review_assets.remove_candidate_knowledge_scope(
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    ) is True
    kwargs = {
        "expected_snapshot_sha256": snapshot_sha256,
        "candidate_path": candidate_path,
        "expected_candidate_sha256": candidate_sha256,
        "approved_path": "site-types/forums/incremental.md",
        "reviewed_content": (
            "Verify exampleXtest ordering and checkpoint durable progress."
        ),
        "expected_approved_sha256": "absent",
    }

    with pytest.raises(ValueError, match="attestation"):
        knowledge_review.promote_candidate_review_snapshot(
            manifest,
            reviewed_generic_attestation=False,
            **kwargs,
        )
    with pytest.raises(ValueError, match="topic changed"):
        knowledge_review.promote_candidate_review_snapshot(
            manifest,
            reviewed_generic_attestation=True,
            **{**kwargs, "expected_candidate_sha256": "0" * 64},
        )
    with pytest.raises(review_assets.CandidateKnowledgeNoiseError) as noisy:
        knowledge_review.promote_candidate_review_snapshot(
            manifest,
            reviewed_generic_attestation=True,
            **{**kwargs, "reviewed_content": "Use EXAMPLE.TEST for this subject."},
        )
    assert "current_site_term" in noisy.value.issues
    with pytest.raises(review_assets.CandidateKnowledgeNoiseError) as unicode_noisy:
        knowledge_review.promote_candidate_review_snapshot(
            manifest,
            reviewed_generic_attestation=True,
            **{**kwargs, "reviewed_content": "Apply STRASSE handling."},
        )
    assert "current_site_term" in unicode_noisy.value.issues

    receipt = knowledge_review.promote_candidate_review_snapshot(
        manifest,
        reviewed_generic_attestation=True,
        **kwargs,
    )
    assert receipt["status"] == "promoted"
    assert receipt["candidate_sha256"] == candidate_sha256
    assert receipt["previous_approved_sha256"] == "absent"
    assert review_assets.read_global_knowledge(
        "site-types/forums/incremental.md"
    )["content"] == kwargs["reviewed_content"]
    with pytest.raises(ValueError, match="approved knowledge topic changed"):
        knowledge_review.promote_candidate_review_snapshot(
            manifest,
            reviewed_generic_attestation=True,
            **kwargs,
        )


def test_snapshot_promotion_fails_closed_when_digest_scan_exceeds_work_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    candidate_path, candidate_sha256, baseline = _seed_candidate(scripts_root)
    destination = tmp_path / "snapshot"
    summary = knowledge_review.capture_candidate_review_snapshot(
        destination,
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
        candidate_baseline=baseline,
        forbidden_terms=("x",),
    )
    monkeypatch.setattr(
        knowledge_review,
        "_MAX_FORBIDDEN_LITERAL_HASH_CHARACTERS",
        1,
    )

    with pytest.raises(ValueError, match="work budget"):
        knowledge_review.promote_candidate_review_snapshot(
            destination / "manifest.json",
            expected_snapshot_sha256=str(summary["snapshot_sha256"]),
            candidate_path=candidate_path,
            expected_candidate_sha256=candidate_sha256,
            approved_path="site-types/forums/incremental.md",
            reviewed_content="Verify stable ordering and durable progress.",
            expected_approved_sha256="absent",
            reviewed_generic_attestation=True,
        )

    assert review_assets.approved_knowledge_sha256(
        "site-types/forums/incremental.md"
    ) == "absent"


def test_inspect_reports_the_approved_target_cas_without_promoting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    candidate_path, _candidate_sha256, baseline = _seed_candidate(scripts_root)
    approved_content = "Existing frozen generic guidance."
    review_assets.write_global_knowledge(
        "site-types/forums/incremental.md",
        approved_content,
    )
    destination = tmp_path / "snapshot"
    summary = knowledge_review.capture_candidate_review_snapshot(
        destination,
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
        candidate_baseline=baseline,
    )

    inspected = knowledge_review.inspect_candidate_review_snapshot(
        destination / "manifest.json",
        expected_snapshot_sha256=str(summary["snapshot_sha256"]),
    )

    assert inspected["status"] == "ready"
    assert inspected["topics"][0]["candidate_path"] == candidate_path
    assert inspected["topics"][0]["expected_approved_sha256"] == hashlib.sha256(
        approved_content.encode("utf-8")
    ).hexdigest()
    assert review_assets.read_global_knowledge(
        "site-types/forums/incremental.md"
    )["content"] == approved_content

    replacement = "Replacement generic guidance with an explicit checkpoint."
    receipt = knowledge_review.promote_candidate_review_snapshot(
        destination / "manifest.json",
        expected_snapshot_sha256=str(summary["snapshot_sha256"]),
        candidate_path=candidate_path,
        expected_candidate_sha256=str(
            inspected["topics"][0]["candidate_sha256"]
        ),
        approved_path="site-types/forums/incremental.md",
        reviewed_content=replacement,
        expected_approved_sha256=str(
            inspected["topics"][0]["expected_approved_sha256"]
        ),
        reviewed_generic_attestation=True,
    )
    assert receipt["approved_sha256"] == hashlib.sha256(
        replacement.encode("utf-8")
    ).hexdigest()


def test_reviewed_approved_cas_refuses_symlink_targets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    outside = tmp_path / "outside.md"
    outside.write_text("must remain untouched", encoding="utf-8")
    target = (
        scripts_root
        / "site_packages"
        / "knowledge"
        / "principles"
        / "linked.md"
    )
    target.parent.mkdir(parents=True)
    target.symlink_to(outside)

    with pytest.raises(ValueError, match="plain regular file"):
        review_assets.write_reviewed_global_knowledge(
            "principles/linked.md",
            "reviewed generic content",
            expected_approved_sha256="absent",
        )
    assert outside.read_text(encoding="utf-8") == "must remain untouched"


@pytest.mark.parametrize("linked_component", ["site_packages", "knowledge"])
def test_reviewed_approved_cas_refuses_symlinked_storage_ancestors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    linked_component: str,
) -> None:
    scripts_root = tmp_path / "scripts"
    outside = tmp_path / "outside"
    outside.mkdir()
    if linked_component == "site_packages":
        scripts_root.mkdir()
        (scripts_root / "site_packages").symlink_to(
            outside,
            target_is_directory=True,
        )
    else:
        site_packages = scripts_root / "site_packages"
        site_packages.mkdir(parents=True)
        (site_packages / "knowledge").symlink_to(
            outside,
            target_is_directory=True,
        )
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)

    with pytest.raises(ValueError, match="must not contain symlinks"):
        review_assets.write_reviewed_global_knowledge(
            "principles/generic.md",
            "reviewed generic content",
            expected_approved_sha256="absent",
        )

    assert list(outside.rglob("*")) == []


def test_review_cli_promotes_a_reviewed_file_and_writes_a_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    candidate_path, candidate_sha256, baseline = _seed_candidate(scripts_root)
    destination = tmp_path / "snapshot"
    summary = knowledge_review.capture_candidate_review_snapshot(
        destination,
        apex_domain_id=11,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
        candidate_baseline=baseline,
    )
    reviewed = tmp_path / "reviewed.md"
    reviewed.write_text("Verify ordering before stopping discovery.\n", encoding="utf-8")

    exit_code = review_cli.main(
        [
            "promote",
            "--manifest",
            str(destination / "manifest.json"),
            "--expected-snapshot-sha256",
            str(summary["snapshot_sha256"]),
            "--candidate-path",
            candidate_path,
            "--expected-candidate-sha256",
            candidate_sha256,
            "--approved-path",
            "site-types/forums/incremental.md",
            "--reviewed-file",
            str(reviewed),
            "--expected-approved-sha256",
            "absent",
            "--confirm-reviewed-generic",
        ]
    )
    output = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert output["status"] == "promoted"
    assert Path(output["receipt"]).is_file()
    assert json.loads(Path(output["receipt"]).read_text(encoding="utf-8"))[
        "approved_sha256"
    ] == output["approved_sha256"]


def test_real_round_review_section_is_host_only_and_points_to_durable_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    review_assets.seal_candidate_knowledge_invocation_baseline(
        apex_domain_id=7,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    _seed_candidate(scripts_root, apex_id=7)
    paths = benchmark.RoundPaths(
        root=tmp_path / "temp",
        package_store=tmp_path / "temp" / "packages",
        agent_runs=tmp_path / "temp" / "agent-runs",
        invocation_state=tmp_path / "temp" / "invocations",
        artifacts=tmp_path / "temp" / "artifacts",
        report_dir=tmp_path / "reports" / "r77",
    )
    paths.report_dir.mkdir(parents=True)

    section = benchmark._candidate_knowledge_review_snapshot(
        paths,
        apex_domain_id=7,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )

    assert section["status"] == "ready"
    assert section["manifest"] == "candidate-knowledge-review/manifest.json"
    assert section["automatic_promotion"] is False
    assert (paths.report_dir / str(section["manifest"])).is_file()
    serialized_section = json.dumps(section, ensure_ascii=False)
    assert benchmark.TARGET_APEX not in serialized_section
    assert benchmark.TARGET_SUBJECT not in serialized_section
    assert benchmark.PROXY_URL not in serialized_section


def test_real_round_global_note_gate_includes_distinctive_hostname_labels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)
    approved = tmp_path / "scripts" / "site_packages" / "knowledge" / "principles"
    approved.mkdir(parents=True)
    (approved / "site-specific.md").write_text(
        "Use Pixiv's current response shape.",
        encoding="utf-8",
    )

    assert "pixiv" in benchmark._target_knowledge_forbidden_terms()
    result = benchmark._approved_knowledge_preflight()
    assert result["status"] == "failed"
    assert result["forbidden_hits"] == ["principles/site-specific.md"]


def test_real_round_global_note_gate_scans_paths_and_only_skips_candidate_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)
    root = tmp_path / "scripts" / "site_packages" / "knowledge"
    path_leak = root / "principles" / "pixiv.md"
    nested_candidate = root / "principles" / "candidate" / "leak.md"
    private_candidate = root / "candidate" / "apex-1" / "principles" / "note.md"
    for path, content in (
        (path_leak, "Reusable generic text."),
        (nested_candidate, "Use Pixiv response evidence."),
        (private_candidate, "Pixiv private candidate evidence."),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    result = benchmark._approved_knowledge_preflight()

    assert result["status"] == "failed"
    assert result["files"] == 2
    assert result["forbidden_hits"] == [
        "principles/candidate/leak.md",
        "principles/pixiv.md",
    ]


def test_real_round_global_note_gate_can_bind_the_exact_runtime_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    review_assets.ensure_global_knowledge(
        [("principles/stable.md", "Generic round-start guidance.")]
    )
    snapshot = review_assets.capture_approved_knowledge_snapshot()
    review_assets.write_reviewed_global_knowledge(
        "principles/stable.md",
        "Use Pixiv response evidence.",
        expected_approved_sha256=review_assets.approved_knowledge_sha256(
            "principles/stable.md"
        ),
    )

    bound = benchmark._approved_knowledge_preflight(snapshot=snapshot)

    assert bound["status"] == "ready"
    assert bound["aggregate_sha256"] == snapshot.sha256
    assert bound["runtime_binding"] == "not_constructed"
