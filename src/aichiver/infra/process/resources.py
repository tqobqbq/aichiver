"""One cgroup per authoring command, with cleanup after a host restart."""

from __future__ import annotations

import os
import re
import stat
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

_GROUP_NAME = re.compile(r"authoring-(?:p(?:0|-?[1-9][0-9]*)|discovery)-[0-9a-f]{32}")


class AuthoringProcessResourceError(RuntimeError):
    """An authoring process tree could not be contained or cleaned up."""


@dataclass(frozen=True, slots=True)
class AuthoringProcessResources:
    path: Path

    @classmethod
    def create(
        cls, delegated_root: str | Path, *, package_id: int | None
    ) -> AuthoringProcessResources:
        root = _anchored_root(delegated_root)
        owner = "discovery" if package_id is None else f"p{package_id}"
        path = root / f"authoring-{owner}-{uuid4().hex}"
        try:
            path.mkdir(mode=0o700)
            _require_controls(path)
        except (OSError, AuthoringProcessResourceError) as exc:
            with suppress(OSError):
                path.rmdir()
            raise AuthoringProcessResourceError("authoring cgroup could not be created") from exc
        return cls(path)

    def settle(self, *, deadline: float) -> None:
        """Kill all members and remove the now-empty cgroup tree."""
        _settle(self.path, deadline=deadline)


def settle_all_authoring_cgroups(delegated_root: str | Path, *, deadline: float) -> int:
    """Recover abandoned commands after acquiring the sole serve leadership."""
    targets = _authoring_groups(_anchored_root(delegated_root))
    for path in targets:
        _settle(path, deadline=deadline)
    return len(targets)


def cleanup_deadline(seconds: float = 5.0) -> float:
    return time.monotonic() + seconds


def _anchored_root(value: str | Path) -> Path:
    requested = Path(os.path.abspath(Path(value).expanduser()))
    try:
        if requested.resolve(strict=True) != requested or requested == Path("/sys/fs/cgroup"):
            raise AuthoringProcessResourceError("authoring cgroup root must be an anchored subtree")
        if not _is_cgroup2_mount_subtree(requested):
            raise AuthoringProcessResourceError("authoring cgroup root must be beneath a cgroup-v2 mount")
        _require_controls(requested)
    except OSError as exc:
        raise AuthoringProcessResourceError("authoring delegated cgroup root is unavailable") from exc
    return requested


def _is_cgroup2_mount_subtree(path: Path) -> bool:
    for line in Path("/proc/self/mountinfo").read_text(encoding="ascii").splitlines():
        fields = line.split()
        separator = fields.index("-")
        if fields[separator + 1] != "cgroup2":
            continue
        mount = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), fields[4])
        if path.is_relative_to(Path(mount)):
            return True
    return False


def _require_controls(path: Path) -> None:
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise AuthoringProcessResourceError("authoring cgroup must be a plain directory")
    for name in ("cgroup.events", "cgroup.procs", "cgroup.kill"):
        if not stat.S_ISREG((path / name).lstat().st_mode):
            raise AuthoringProcessResourceError("authoring cgroup control must be a regular pseudo-file")


def _authoring_groups(root: Path) -> tuple[Path, ...]:
    groups: list[Path] = []
    for path in root.iterdir():
        if not path.name.startswith("authoring-"):
            continue
        if _GROUP_NAME.fullmatch(path.name) is None:
            raise AuthoringProcessResourceError("authoring cgroup has an unknown identity")
        _require_controls(path)
        groups.append(path)
    return tuple(groups)


def _settle(path: Path, *, deadline: float) -> None:
    try:
        if not path.exists():
            return
        _require_controls(path)
        (path / "cgroup.kill").write_text("1", encoding="ascii")
        while True:
            values = dict(line.split() for line in (path / "cgroup.events").read_text(encoding="ascii").splitlines())
            if values.get("populated") == "0":
                break
            if values.get("populated") != "1":
                raise AuthoringProcessResourceError("authoring cgroup populated state is invalid")
            if time.monotonic() >= deadline:
                raise AuthoringProcessResourceError("authoring cgroup remained populated")
            time.sleep(0.01)
        _remove_empty_tree(path, deadline=deadline)
    except FileNotFoundError as exc:
        if not path.exists():
            return
        raise AuthoringProcessResourceError("authoring cgroup control is unavailable") from exc
    except (OSError, ValueError) as exc:
        raise AuthoringProcessResourceError("authoring cgroup cleanup failed") from exc


def _remove_empty_tree(path: Path, *, deadline: float) -> None:
    for entry in path.iterdir():
        mode = entry.lstat().st_mode
        if stat.S_ISLNK(mode):
            raise AuthoringProcessResourceError("authoring cgroup contains a symlink")
        if stat.S_ISDIR(mode):
            _remove_empty_tree(entry, deadline=deadline)
    while True:
        try:
            path.rmdir()
            return
        except FileNotFoundError:
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)
