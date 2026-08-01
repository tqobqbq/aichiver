from __future__ import annotations

import hashlib
import json
import stat
from pathlib import Path

import pytest

from webarchiver.site_ai import induction_state
from webarchiver.site_ai.induction_state import (
    INDUCTION_COMPLETION_PROFILE,
    INDUCTION_STATE_ENV,
    INDUCTION_STATE_PROFILE,
    InductionStateError,
    audit_induction_completion,
    empty_induction_state,
    evidence_sha256,
    initialize_induction_state,
    read_induction_state,
    write_induction_state,
)


def _groups(
    *,
    group_id: str = "structure-test",
    capture_ids: tuple[int, ...] = (11, 12),
    urls: tuple[str, ...] = (
        "https://sensitive.example/items/11",
        "https://sensitive.example/items/12",
    ),
) -> tuple[dict[str, object], ...]:
    return (
        {
            "structure_group_id": group_id,
            "capture_ids": capture_ids,
            "instance_urls": urls,
        },
    )


def _certification(codec: bytes, groups: object) -> dict[str, str]:
    return {
        "codec_sha256": hashlib.sha256(codec).hexdigest(),
        "evidence_sha256": evidence_sha256(groups),
    }


def _state(
    *,
    codec_name: str = "0.codec.html",
    codec: bytes = b"codec-zero",
) -> dict[str, object]:
    groups = _groups()
    return {
        "profile": INDUCTION_STATE_PROFILE,
        "evidence": {codec_name: groups},
        "certifications": {codec_name: _certification(codec, groups)},
    }


def test_empty_and_none_modes_are_fresh_and_side_effect_free() -> None:
    assert INDUCTION_STATE_ENV == "WEBARCHIVER_SITE_AI_MCP_INDUCTION_STATE_PATH"
    assert empty_induction_state() == {
        "profile": INDUCTION_STATE_PROFILE,
        "evidence": {},
        "certifications": {},
    }
    first = read_induction_state(None)
    first["evidence"] = {"changed": []}
    assert read_induction_state(None) == empty_induction_state()
    assert initialize_induction_state(None) == empty_induction_state()
    assert write_induction_state(None, empty_induction_state()) == (
        empty_induction_state()
    )


def test_initialize_is_private_create_if_absent_and_preserves_valid_state(
    tmp_path: Path,
) -> None:
    path = tmp_path / "runtime" / "induction.json"

    assert initialize_induction_state(path) == empty_induction_state()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    expected = write_induction_state(path, _state())
    assert initialize_induction_state(path) == expected
    assert read_induction_state(path) == expected
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_write_normalizes_sequences_and_atomically_round_trips(
    tmp_path: Path,
) -> None:
    path = tmp_path / "induction.json"
    normalized = write_induction_state(path, _state())

    assert normalized["evidence"]["0.codec.html"][0]["capture_ids"] == [
        11,
        12,
    ]
    assert read_induction_state(path) == normalized
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert list(tmp_path.glob(".induction.json.*.tmp")) == []


def test_failed_atomic_replace_preserves_prior_document(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "induction.json"
    original = write_induction_state(path, empty_induction_state())

    def fail_replace(_source: object, _target: object) -> None:
        raise OSError("dynamic host detail")

    monkeypatch.setattr(induction_state.os, "replace", fail_replace)
    with pytest.raises(InductionStateError) as error:
        write_induction_state(path, _state())

    assert "dynamic host detail" not in str(error.value)
    assert read_induction_state(path) == original
    assert list(tmp_path.glob(".induction.json.*.tmp")) == []


@pytest.mark.parametrize(
    "payload",
    [
        b"not-json",
        json.dumps({"profile": "wrong", "evidence": {}, "certifications": {}}).encode(),
        json.dumps(
            {
                "profile": INDUCTION_STATE_PROFILE,
                "evidence": {"../secret.codec.html": []},
                "certifications": {},
            }
        ).encode(),
        json.dumps(
            {
                "profile": INDUCTION_STATE_PROFILE,
                "evidence": {
                    "0.codec.html": [
                        {
                            "structure_group_id": "structure-secret",
                            "capture_ids": [11, True],
                            "instance_urls": ["https://secret.example/11"],
                        }
                    ]
                },
                "certifications": {},
            }
        ).encode(),
        (
            '{"profile":"'
            + INDUCTION_STATE_PROFILE
            + '","profile":"duplicate","evidence":{},"certifications":{}}'
        ).encode(),
    ],
)
def test_read_fails_closed_without_echoing_path_or_dynamic_values(
    tmp_path: Path,
    payload: bytes,
) -> None:
    path = tmp_path / "sensitive-state-name.json"
    path.write_bytes(payload)

    with pytest.raises(InductionStateError) as error:
        read_induction_state(path)

    message = str(error.value)
    assert "sensitive-state-name" not in message
    assert "secret" not in message
    assert "duplicate" not in message


def test_read_write_and_initialize_reject_state_symlink_without_touching_target(
    tmp_path: Path,
) -> None:
    target = tmp_path / "outside.json"
    target.write_text("outside-secret", encoding="utf-8")
    linked = tmp_path / "state.json"
    linked.symlink_to(target)

    for operation in (
        lambda: read_induction_state(linked),
        lambda: write_induction_state(linked, empty_induction_state()),
        lambda: initialize_induction_state(linked),
    ):
        with pytest.raises(InductionStateError) as error:
            operation()
        assert str(linked) not in str(error.value)

    assert target.read_text(encoding="utf-8") == "outside-secret"
    assert linked.is_symlink()


def test_evidence_digest_is_canonical_and_content_bound() -> None:
    groups = _groups()
    reordered_keys = (
        {
            "instance_urls": groups[0]["instance_urls"],
            "capture_ids": groups[0]["capture_ids"],
            "structure_group_id": groups[0]["structure_group_id"],
        },
    )
    changed = _groups(capture_ids=(11, 13))

    assert evidence_sha256(groups) == evidence_sha256(reordered_keys)
    assert evidence_sha256(groups) != evidence_sha256(changed)
    assert len(evidence_sha256(groups)) == 64


def test_completion_requires_only_declared_codecs_with_evidence(
    tmp_path: Path,
) -> None:
    codec = b"codec-zero"
    (tmp_path / "0.codec.html").write_bytes(codec)
    (tmp_path / "1.codec.html").write_bytes(b"preexisting-one")
    state = _state(codec=codec)
    undeclared_groups = _groups(group_id="structure-undeclared")
    state["evidence"]["2.codec.html"] = undeclared_groups

    report = audit_induction_completion(
        tmp_path,
        ["0.codec.html", "1.codec.html"],
        state,
    )

    assert report == {
        "profile": INDUCTION_COMPLETION_PROFILE,
        "declared_codec_count": 2,
        "required_codec_count": 1,
        "certified_codec_count": 1,
        "repair_codec_count": 0,
        "repair_codec_names": [],
        "violation_count": 0,
        "category_counts": {},
        "passed": True,
    }


def test_completion_reports_only_low_cardinality_categories_and_basenames(
    tmp_path: Path,
) -> None:
    nested = tmp_path / "nested-sensitive"
    nested.mkdir()
    (nested / "0.codec.html").write_bytes(b"changed-codec")
    state = _state(codec_name="nested-sensitive/0.codec.html")
    state["certifications"]["nested-sensitive/0.codec.html"][
        "evidence_sha256"
    ] = "0" * 64

    report = audit_induction_completion(
        tmp_path,
        ["nested-sensitive/0.codec.html"],
        state,
    )

    assert report["passed"] is False
    assert report["repair_codec_names"] == ["0.codec.html"]
    assert report["category_counts"] == {
        "codec_binding_mismatch": 1,
        "evidence_binding_mismatch": 1,
    }
    serialized = json.dumps(report, sort_keys=True)
    for sensitive in (
        "nested-sensitive",
        "sensitive.example",
        "structure-test",
        str(tmp_path),
        "11",
        "12",
        "0000000000000000000000000000000000000000000000000000000000000000",
    ):
        assert sensitive not in serialized


def test_completion_missing_certification_or_unsafe_codec_needs_repair(
    tmp_path: Path,
) -> None:
    codec = b"codec-zero"
    outside = tmp_path / "outside.codec.html"
    outside.write_bytes(codec)
    linked = tmp_path / "0.codec.html"
    linked.symlink_to(outside)
    state = _state(codec=codec)

    unsafe_report = audit_induction_completion(
        tmp_path, ["0.codec.html"], state
    )
    assert unsafe_report["category_counts"] == {"codec_unavailable": 1}
    assert unsafe_report["repair_codec_names"] == ["0.codec.html"]

    state["certifications"] = {}
    missing_report = audit_induction_completion(
        tmp_path, ["0.codec.html"], state
    )
    assert missing_report["category_counts"] == {"certification_missing": 1}
    assert missing_report["repair_codec_names"] == ["0.codec.html"]
