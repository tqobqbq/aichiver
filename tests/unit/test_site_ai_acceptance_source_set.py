from __future__ import annotations

import hashlib
import os
from pathlib import Path
import struct

import pytest

from webarchiver.site_ai import acceptance_source_set as source_set


def _write(root: Path, relative: str, payload: bytes) -> None:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    target.chmod(0o644)


def _manual_digest(values: tuple[tuple[str, bytes], ...]) -> str:
    digest = hashlib.sha256()
    digest.update(b"webarchiver-site-ai-acceptance-source-set-v2\x00")
    digest.update(struct.pack("!Q", len(values)))
    for path, payload in values:
        encoded_path = path.encode("utf-8")
        digest.update(struct.pack("!Q", len(encoded_path)))
        digest.update(encoded_path)
        digest.update(struct.pack("!Q", len(payload)))
        digest.update(payload)
    return digest.hexdigest()


def test_source_set_uses_stable_path_and_content_length_framing(
    tmp_path: Path,
) -> None:
    values = (
        ("a.py", b"print('a')\n"),
        ("nested/b.py", b"print('b')\n"),
    )
    for path, payload in values:
        _write(tmp_path, path, payload)

    captured = source_set._capture_acceptance_source_set(
        tmp_path,
        tuple(path for path, _payload in values),
    )

    assert captured.profile == source_set.ACCEPTANCE_SOURCE_SET_PROFILE
    assert captured.sha256 == _manual_digest(values)
    assert captured.file_count == 2
    assert captured.total_bytes == sum(len(payload) for _path, payload in values)
    assert tuple(entry.path for entry in captured.entries) == (
        "a.py",
        "nested/b.py",
    )
    assert captured.entries[0].sha256 == hashlib.sha256(values[0][1]).hexdigest()


def test_source_set_framing_rejects_concatenation_ambiguity(
    tmp_path: Path,
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    _write(first, "a", b"bc")
    _write(second, "ab", b"c")

    first_set = source_set._capture_acceptance_source_set(first, ("a",))
    second_set = source_set._capture_acceptance_source_set(second, ("ab",))

    assert b"a" + b"bc" == b"ab" + b"c"
    assert first_set.sha256 != second_set.sha256


def test_source_set_content_or_path_change_changes_digest(tmp_path: Path) -> None:
    _write(tmp_path, "a.py", b"one\n")
    initial = source_set._capture_acceptance_source_set(tmp_path, ("a.py",))
    _write(tmp_path, "a.py", b"two\n")
    changed_content = source_set._capture_acceptance_source_set(
        tmp_path,
        ("a.py",),
    )
    _write(tmp_path, "b.py", b"two\n")
    changed_path = source_set._capture_acceptance_source_set(
        tmp_path,
        ("b.py",),
    )

    assert changed_content.sha256 != initial.sha256
    assert changed_path.sha256 != changed_content.sha256


@pytest.mark.parametrize(
    "paths",
    [
        ("b.py", "a.py"),
        ("a.py", "a.py"),
        ("../a.py",),
        ("/a.py",),
        ("a\\b.py",),
        ("./a.py",),
    ],
)
def test_source_set_rejects_noncanonical_manifest(
    tmp_path: Path,
    paths: tuple[str, ...],
) -> None:
    _write(tmp_path, "a.py", b"a\n")
    _write(tmp_path, "b.py", b"b\n")

    with pytest.raises(source_set.AcceptanceSourceSetError):
        source_set._capture_acceptance_source_set(tmp_path, paths)


def test_source_set_rejects_leaf_symlink(tmp_path: Path) -> None:
    _write(tmp_path, "real.py", b"source\n")
    (tmp_path / "alias.py").symlink_to("real.py")

    with pytest.raises(source_set.AcceptanceSourceSetError):
        source_set._capture_acceptance_source_set(tmp_path, ("alias.py",))


def test_source_set_rejects_intermediate_symlink(tmp_path: Path) -> None:
    _write(tmp_path, "real/source.py", b"source\n")
    (tmp_path / "alias").symlink_to("real", target_is_directory=True)

    with pytest.raises(source_set.AcceptanceSourceSetError):
        source_set._capture_acceptance_source_set(
            tmp_path,
            ("alias/source.py",),
        )


def test_source_set_rejects_hardlink(tmp_path: Path) -> None:
    _write(tmp_path, "real.py", b"source\n")
    os.link(tmp_path / "real.py", tmp_path / "linked.py")

    with pytest.raises(source_set.AcceptanceSourceSetError):
        source_set._capture_acceptance_source_set(tmp_path, ("real.py",))


def test_source_set_rejects_group_writable_source(tmp_path: Path) -> None:
    _write(tmp_path, "source.py", b"source\n")
    (tmp_path / "source.py").chmod(0o664)

    with pytest.raises(source_set.AcceptanceSourceSetError):
        source_set._capture_acceptance_source_set(tmp_path, ("source.py",))


def test_source_set_rejects_fifo(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "source.py", mode=0o600)

    with pytest.raises(source_set.AcceptanceSourceSetError):
        source_set._capture_acceptance_source_set(tmp_path, ("source.py",))


def test_require_source_set_recomputes_and_compares(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _write(tmp_path, "source.py", b"source\n")
    captured = source_set._capture_acceptance_source_set(
        tmp_path,
        ("source.py",),
    )
    monkeypatch.setattr(
        source_set,
        "capture_acceptance_source_set",
        lambda: captured,
    )

    assert source_set.require_acceptance_source_set(captured.sha256) is captured
    with pytest.raises(
        source_set.AcceptanceSourceSetError,
        match="changed",
    ):
        source_set.require_acceptance_source_set("0" * 64)


def test_code_owned_manifest_covers_host_acceptance_authority() -> None:
    paths = source_set.acceptance_source_set_paths()

    assert paths == tuple(sorted(paths))
    assert len(paths) == len(set(paths))
    assert {
        "scripts/benchmark_site_ai_real_generation.py",
        "src/webarchiver/site_ai/acceptance_source_set.py",
        "src/webarchiver/site_ai/disposable_acceptance.py",
        "src/webarchiver/site_ai/production_acceptance_oracle.py",
        "src/webarchiver/site_ai/production_disposable_acceptance.py",
        "src/webarchiver/site_ai/production_disposable_fixture.py",
        "src/webarchiver/site_ai/production_disposable_guardian.py",
        "src/webarchiver/site_ai/production_trial_readback.py",
        "migrations/versions/0001_fresh_schema.py",
        "src/webarchiver/application/archive_capture.py",
        "src/webarchiver/capture/escalation/proxy_pool.py",
        "src/webarchiver/capture/network_policy.py",
        "src/webarchiver/capture/persistence.py",
        "src/webarchiver/capture/requests_capture.py",
        "src/webarchiver/db/model_site_ai.py",
        "src/webarchiver/db/roles.py",
        "src/webarchiver/db/session.py",
        "src/webarchiver/request_identity.py",
        "src/webarchiver/settings.py",
        "src/webarchiver/site_ai/package_execution.py",
        "src/webarchiver/site_ai/runtime_composition.py",
        "src/webarchiver/storage/local_backend.py",
        "src/webarchiver/storage/shared.py",
    }.issubset(paths)


@pytest.mark.parametrize(
    "dependency",
    [
        "migrations/versions/0001_fresh_schema.py",
        "src/webarchiver/application/archive_capture.py",
        "src/webarchiver/capture/escalation/proxy_pool.py",
        "src/webarchiver/capture/network_policy.py",
        "src/webarchiver/capture/persistence.py",
        "src/webarchiver/capture/requests_capture.py",
        "src/webarchiver/db/model_site_ai.py",
        "src/webarchiver/db/roles.py",
        "src/webarchiver/db/session.py",
        "src/webarchiver/request_identity.py",
        "src/webarchiver/settings.py",
        "src/webarchiver/site_ai/package_execution.py",
        "src/webarchiver/site_ai/runtime_composition.py",
        "src/webarchiver/storage/local_backend.py",
        "src/webarchiver/storage/shared.py",
    ],
)
def test_qualification_dependency_mutation_fails_revalidation(
    dependency: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path, "anchor.py", b"anchor\n")
    _write(tmp_path, dependency, b"trusted dependency\n")
    manifest = tuple(sorted(("anchor.py", dependency)))
    admitted = source_set._capture_acceptance_source_set(tmp_path, manifest)

    _write(tmp_path, dependency, b"weakened dependency\n")
    changed = source_set._capture_acceptance_source_set(tmp_path, manifest)
    monkeypatch.setattr(
        source_set,
        "capture_acceptance_source_set",
        lambda: changed,
    )

    assert changed.sha256 != admitted.sha256
    with pytest.raises(source_set.AcceptanceSourceSetError, match="changed"):
        source_set.require_acceptance_source_set(admitted.sha256)
