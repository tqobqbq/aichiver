"""Read-only accepted Git source identity resolution."""

from __future__ import annotations

import math
import os
import stat
import subprocess

from aichiver.site_ai.package.layout import (
    PackageLayout,
    nondefault_package_id,
    normalize_object_id,
)
from aichiver.site_ai.source.contracts import AcceptedSource


class AcceptedSourceError(RuntimeError):
    """The accepted package source could not be read reliably."""


class AcceptedSourceTimeout(AcceptedSourceError):
    """A bounded accepted-source Git read exceeded its deadline."""


class AcceptedSourceReader:
    """Expose only accepted commit and tree identities to execution."""

    __slots__ = ("__git_timeout_seconds", "__layout")

    def __init__(
        self,
        layout: PackageLayout,
        *,
        git_timeout_seconds: float = 30.0,
    ) -> None:
        if not isinstance(layout, PackageLayout):
            raise TypeError("layout must be PackageLayout")
        if (
            isinstance(git_timeout_seconds, bool)
            or not isinstance(git_timeout_seconds, (int, float))
            or not math.isfinite(float(git_timeout_seconds))
            or git_timeout_seconds <= 0
        ):
            raise ValueError("git_timeout_seconds must be positive and finite")
        self.__layout = layout
        self.__git_timeout_seconds = float(git_timeout_seconds)

    def accepted(self, package_id: object) -> AcceptedSource | None:
        package = nondefault_package_id(package_id)
        commit = read_accepted_commit(
            self.__layout,
            package,
            timeout_seconds=self.__git_timeout_seconds,
        )
        if commit is None:
            return None
        tree_result = _run_git_read(
            self.__layout,
            self.__git_timeout_seconds,
            "show",
            "-s",
            "--format=%T",
            commit,
        )
        tree = _single_line(tree_result.stdout, label="accepted Git tree")
        try:
            tree = normalize_object_id(tree)
        except ValueError as exc:
            raise AcceptedSourceError("accepted Git tree identity is invalid") from exc
        return AcceptedSource(package, commit, tree)


def read_accepted_commit(
    layout: PackageLayout,
    package_id: object,
    *,
    timeout_seconds: float,
) -> str | None:
    """Canonical accepted-ref read shared by governance and execution."""

    package = nondefault_package_id(package_id)
    ref = layout.accepted_ref(package)
    try:
        metadata = layout.repository.lstat()
    except OSError as exc:
        raise AcceptedSourceError("package repository is not initialized") from exc
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise AcceptedSourceError("package repository is not initialized")

    result = _run_git_read(
        layout,
        timeout_seconds,
        "for-each-ref",
        "--format=%(refname)%00%(objectname)%00%(symref)%00%(objecttype)",
        "--count=2",
        ref,
    )
    records = result.stdout.splitlines()
    if not records:
        symbolic = _run_git_read(
            layout,
            timeout_seconds,
            "symbolic-ref",
            "--quiet",
            "--no-recurse",
            ref,
            check=False,
        )
        if symbolic.returncode == 0:
            raise AcceptedSourceError(
                f"accepted package ref must not be symbolic: {ref}"
            )
        if symbolic.returncode != 1:
            raise AcceptedSourceError(_error_text(symbolic))
        return None
    if len(records) != 1:
        raise AcceptedSourceError(f"accepted Git ref lookup is ambiguous: {ref}")
    try:
        observed_ref, commit, symbolic_ref, object_type = (
            value.decode("ascii") for value in records[0].split(b"\0")
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise AcceptedSourceError("accepted Git ref output is invalid") from exc
    if observed_ref != ref:
        raise AcceptedSourceError("accepted Git ref lookup escaped its target")
    if symbolic_ref:
        raise AcceptedSourceError("accepted package ref must not be symbolic")
    try:
        commit = normalize_object_id(commit)
    except ValueError as exc:
        raise AcceptedSourceError("accepted Git commit identity is invalid") from exc
    if object_type != "commit":
        raise AcceptedSourceError("accepted package ref does not point to a commit")
    return commit


def _run_git_read(
    layout: PackageLayout,
    timeout_seconds: float,
    *arguments: str,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    try:
        result = subprocess.run(
            ["git", f"--git-dir={layout.repository}", *arguments],
            cwd=layout.state_root,
            env=_git_environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise AcceptedSourceTimeout(
            f"accepted Git read exceeded {timeout_seconds:g}s"
        ) from exc
    except OSError as exc:
        raise AcceptedSourceError(f"could not execute accepted Git read: {exc}") from exc
    if len(result.stdout) > 64 * 1024 or len(result.stderr) > 64 * 1024:
        raise AcceptedSourceError("accepted Git output exceeds its read limit")
    if check and result.returncode != 0:
        raise AcceptedSourceError(_error_text(result))
    return result


def _git_environment() -> dict[str, str]:
    environment = os.environ.copy()
    for name in tuple(environment):
        if name.startswith("GIT_"):
            environment.pop(name, None)
    environment.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_COUNT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "LC_ALL": "C",
            "TZ": "UTC",
        }
    )
    return environment


def _single_line(payload: bytes, *, label: str) -> str:
    try:
        lines = payload.decode("ascii").strip().splitlines()
    except UnicodeDecodeError as exc:
        raise AcceptedSourceError(f"{label} output is not ASCII") from exc
    if len(lines) != 1 or not lines[0]:
        raise AcceptedSourceError(f"{label} output is invalid")
    return lines[0]


def _error_text(result: subprocess.CompletedProcess[bytes]) -> str:
    payload = result.stderr or result.stdout or b"unknown accepted Git failure"
    return payload.decode("utf-8", errors="replace").strip()[:1000]


__all__ = [
    "AcceptedSourceError",
    "AcceptedSourceReader",
    "AcceptedSourceTimeout",
    "read_accepted_commit",
]
