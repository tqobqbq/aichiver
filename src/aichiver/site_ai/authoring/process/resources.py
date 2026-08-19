"""Durable, package-bound cgroup-v2 containment for authoring commands.

Authoring is deliberately separate from package-runtime resource accounting.
The delegated operator limits still apply, but this module adds no per-turn
memory or PID ceiling.  Its only job is to make every authoring descendant
discoverable and killable after either host process is abruptly terminated.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import re
import stat
import subprocess
import time
from uuid import uuid4

from aichiver.integer_limits import validate_nonzero_signed_int32


AUTHORING_CGROUP_ROOT_ENV = "AICHIVER_SITE_AI_AUTHORING_CGROUP_ROOT"


_RUNTIME_PARENT_RE = re.compile(r"invocation-[0-9a-f]{32}").fullmatch
_AUTHORING_ID_RE = re.compile(
    r"p(?P<package>-?[1-9][0-9]*)-(?P<nonce>[0-9a-f]{32})"
).fullmatch
_AUTHORING_PARENT_RE = re.compile(
    r"authoring-p(?P<package>-?[1-9][0-9]*)-(?P<nonce>[0-9a-f]{32})"
).fullmatch
_AUTHORING_LEAF_RE = re.compile(
    r"(?P<kind>guard|model)-(?P<worker>[0-9a-f]{32})"
).fullmatch

# A cgroup directory exposes pseudo-files rather than ordinary application
# data.  Explicitly reject every symlink and every non-control filename so a
# mistaken ordinary directory cannot silently broaden a cleanup scan.
_CGROUP_CONTROL_RE = re.compile(
    r"(?:cgroup|cpu|cpuset|io|memory|pids|hugetlb|rdma|misc)"
    r"(?:\.[A-Za-z0-9_.-]+)+"
).fullmatch


def authoring_run_root() -> str:
    from aichiver.settings import authoring_settings

    return authoring_settings().site_ai_authoring_run_root


def agent_repo_root() -> str:
    """Resolve the real Git toplevel used as the agent draft boundary."""
    configured = os.environ.get("AICHIVER_LLM_CLI_ROOT", "").strip() or "."
    return git_toplevel(configured) or configured


def git_toplevel(start: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", start, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    top = result.stdout.strip()
    return top if result.returncode == 0 and top else None


class AuthoringProcessResourceError(RuntimeError):
    """An authoring process tree could not be contained or proved empty."""


class AuthoringProcessResources:
    """Host/guardian handles for one package-bound authoring cgroup tree.

    The guardian and model use sibling leaves.  Consequently the guardian can
    settle a model tree without killing itself, while the host or startup
    recovery can kill the aggregate parent after an arbitrary fork/setsid.
    """

    __slots__ = (
        "_guard_path",
        "_model_path",
        "_parent_path",
        "delegated_root",
        "invocation_id",
        "package_id",
        "worker_id",
    )

    def __init__(
        self,
        *,
        delegated_root: Path,
        invocation_id: str,
        package_id: int,
        worker_id: str,
    ) -> None:
        self.delegated_root = delegated_root
        self.invocation_id = invocation_id
        self.package_id = package_id
        self.worker_id = worker_id
        self._parent_path = delegated_root / f"authoring-{invocation_id}"
        self._guard_path = self._parent_path / f"guard-{worker_id}"
        self._model_path = self._parent_path / f"model-{worker_id}"

    @classmethod
    def create(
        cls,
        delegated_root: str | Path,
        *,
        package_id: int,
    ) -> AuthoringProcessResources:
        """Create both leaves before any guardian is spawned."""

        root = _anchored_root(delegated_root)
        package = _package_id(package_id)
        invocation_id = f"p{package}-{uuid4().hex}"
        worker_id = uuid4().hex
        resources = cls(
            delegated_root=root,
            invocation_id=invocation_id,
            package_id=package,
            worker_id=worker_id,
        )
        created: list[Path] = []
        try:
            resources._parent_path.mkdir(mode=0o700)
            created.append(resources._parent_path)
            _require_cgroup_directory(resources._parent_path, aggregate=True)
            for leaf in (resources._guard_path, resources._model_path):
                leaf.mkdir(mode=0o700)
                created.append(leaf)
                _require_cgroup_directory(leaf, aggregate=False)
            resources._require_shape(allow_missing=False)
            return resources
        except BaseException as exc:
            _remove_partial_empty_tree(created)
            if isinstance(exc, (AuthoringProcessResourceError, ValueError)):
                raise
            raise AuthoringProcessResourceError(
                "authoring cgroup could not be created"
            ) from exc

    @classmethod
    def open(
        cls,
        delegated_root: str | Path,
        *,
        invocation_id: str,
        worker_id: str,
    ) -> AuthoringProcessResources:
        """Open the exact opaque identities handed to the host guardian."""

        root = _anchored_root(delegated_root)
        package = _package_from_invocation_id(invocation_id)
        worker = _worker_id(worker_id)
        resources = cls(
            delegated_root=root,
            invocation_id=invocation_id,
            package_id=package,
            worker_id=worker,
        )
        resources._require_shape(allow_missing=False)
        return resources

    @property
    def parent_path(self) -> Path:
        return self._parent_path

    @property
    def guard_path(self) -> Path:
        return self._guard_path

    @property
    def model_path(self) -> Path:
        return self._model_path

    def attach(self, pid: int) -> None:
        """Attach and read back the host guardian before launch-gate GO."""

        self._require_shape(allow_missing=False)
        try:
            _attach_process(self._guard_path, pid)
        except (OSError, ValueError, AuthoringProcessResourceError) as exc:
            raise AuthoringProcessResourceError(
                "authoring guardian cgroup attachment failed"
            ) from exc

    def attach_model(self, pid: int) -> None:
        """Attach and read back a gated model child before it may execute."""

        self._require_shape(allow_missing=False)
        try:
            _attach_process(self._model_path, pid)
        except (OSError, ValueError, AuthoringProcessResourceError) as exc:
            raise AuthoringProcessResourceError(
                "authoring model cgroup attachment failed"
            ) from exc

    def settle_model(self, *, deadline: float) -> None:
        """Kill and prove empty every model descendant, retaining the leaf.

        The sibling leaf remains until the guardian has exited.  This lets the
        guardian independently repeat the same proof before releasing its
        package flock; only the later aggregate cleanup removes either leaf.
        """

        _finite_deadline(deadline)
        try:
            self._require_shape(allow_missing=True)
            _settle_model_leaf(self._model_path, deadline=deadline)
        except (OSError, ValueError, AuthoringProcessResourceError) as exc:
            raise AuthoringProcessResourceError(
                "authoring model cgroup could not be proved empty"
            ) from exc

    def settle(self, *, deadline: float) -> None:
        """Kill the aggregate, prove it empty, and remove its exact tree."""

        _finite_deadline(deadline)
        try:
            _settle_authoring_parent(
                self._parent_path,
                deadline=deadline,
                expected_worker=self.worker_id,
            )
        except (OSError, ValueError, AuthoringProcessResourceError) as exc:
            raise AuthoringProcessResourceError(
                "authoring cgroup could not be proved empty"
            ) from exc

    def _require_shape(self, *, allow_missing: bool) -> None:
        if not _require_anchored_directory(
            self._parent_path,
            expected_parent=self.delegated_root,
            allow_missing=allow_missing,
        ):
            return
        children = _directory_entries(
            self._parent_path,
            label="authoring cgroup",
        )
        expected = {self._guard_path.name, self._model_path.name}
        names = {child.name for child in children}
        if not names.issubset(expected) or (not allow_missing and names != expected):
            raise AuthoringProcessResourceError(
                "authoring cgroup contains an unknown or missing leaf"
            )
        for child in children:
            if not _require_anchored_directory(
                child,
                expected_parent=self._parent_path,
                allow_missing=allow_missing,
            ):
                continue
            _require_cgroup_directory(child, aggregate=False)


def settle_package_authoring_cgroups(
    delegated_root: str | Path,
    package_id: int,
    *,
    deadline: float,
) -> int:
    """Settle all durable authoring identities for exactly one package.

    Callers serialize this scan with the package asset flock.  The loop is
    still deliberate: a concurrently exiting guardian may remove one exact
    group while the scanner is observing it.
    """

    root = _anchored_root(delegated_root)
    package = _package_id(package_id)
    _finite_deadline(deadline)
    settled = 0
    while True:
        targets: list[Path] = []
        for parent in _managed_root_directories(root):
            observed_package = authoring_cgroup_package_id(parent.name)
            if observed_package == package:
                targets.append(parent)
        if not targets:
            return settled
        for parent in targets:
            if not parent.exists():
                continue
            _settle_authoring_parent(parent, deadline=deadline)
            settled += 1


def settle_all_authoring_cgroups(
    delegated_root: str | Path,
    *,
    deadline: float,
) -> int:
    """Startup recovery for every strictly named authoring aggregate."""

    root = _anchored_root(delegated_root)
    _finite_deadline(deadline)
    settled = 0
    while True:
        targets = [
            parent
            for parent in _managed_root_directories(root)
            if authoring_cgroup_package_id(parent.name) is not None
        ]
        if not targets:
            return settled
        for parent in targets:
            if not parent.exists():
                continue
            _settle_authoring_parent(parent, deadline=deadline)
            settled += 1


def authoring_cgroup_package_id(name: object) -> int | None:
    """Parse a managed authoring parent name without accepting aliases."""

    if not isinstance(name, str):
        return None
    matched = _AUTHORING_PARENT_RE(name)
    if matched is None:
        return None
    try:
        return _package_id(int(matched.group("package")))
    except (TypeError, ValueError):
        return None


def is_runtime_invocation_cgroup_name(name: object) -> bool:
    """Return whether a sibling is owned by package-runtime containment."""

    return isinstance(name, str) and _RUNTIME_PARENT_RE(name) is not None


def cleanup_deadline(seconds: float = 5.0) -> float:
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise ValueError("authoring cleanup seconds must be finite and positive")
    value = float(seconds)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("authoring cleanup seconds must be finite and positive")
    return time.monotonic() + value


def _anchored_root(value: str | Path) -> Path:
    requested = Path(os.path.abspath(os.fspath(Path(value).expanduser())))
    try:
        resolved = requested.resolve(strict=True)
    except OSError as exc:
        raise AuthoringProcessResourceError(
            "authoring delegated cgroup root is unavailable"
        ) from exc
    if (
        resolved != requested
        or requested == Path("/sys/fs/cgroup")
        or requested.is_symlink()
        or not requested.is_dir()
    ):
        raise AuthoringProcessResourceError(
            "authoring delegated cgroup root must be an anchored subtree"
        )
    if not _is_cgroup2_mount_subtree(requested):
        raise AuthoringProcessResourceError(
            "authoring delegated cgroup root must be beneath a cgroup-v2 mount"
        )
    _require_cgroup_directory(requested, aggregate=True)
    return requested


def _is_cgroup2_mount_subtree(path: Path) -> bool:
    """Prove ``path`` belongs to a real cgroup2 mount, not forged files."""

    try:
        mountinfo = Path("/proc/self/mountinfo").read_text(encoding="ascii")
    except (OSError, UnicodeError) as exc:
        raise AuthoringProcessResourceError(
            "authoring cgroup mount identity is unreadable"
        ) from exc
    candidates: list[Path] = []
    for line in mountinfo.splitlines():
        fields = line.split()
        try:
            separator = fields.index("-")
        except ValueError:
            continue
        if separator + 1 >= len(fields) or fields[separator + 1] != "cgroup2":
            continue
        if len(fields) <= 4:
            continue
        # Linux mountinfo escapes spaces/tabs/newlines/backslashes as octal.
        raw_mountpoint = fields[4]
        for encoded, decoded in (
            ("\\040", " "),
            ("\\011", "\t"),
            ("\\012", "\n"),
            ("\\134", "\\"),
        ):
            raw_mountpoint = raw_mountpoint.replace(encoded, decoded)
        mountpoint = Path(raw_mountpoint)
        if path == mountpoint or path.is_relative_to(mountpoint):
            candidates.append(mountpoint)
    return bool(candidates)


def _package_id(value: object) -> int:
    return validate_nonzero_signed_int32(value, label="authoring package id")


def _package_from_invocation_id(value: object) -> int:
    if not isinstance(value, str):
        raise ValueError("authoring invocation identity is invalid")
    matched = _AUTHORING_ID_RE(value)
    if matched is None:
        raise ValueError("authoring invocation identity is invalid")
    package = _package_id(int(matched.group("package")))
    if value != f"p{package}-{matched.group('nonce')}":
        raise ValueError("authoring invocation identity is invalid")
    return package


def _worker_id(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{32}", value) is None:
        raise ValueError("authoring worker identity is invalid")
    return value


def _finite_deadline(deadline: float) -> None:
    if (
        isinstance(deadline, bool)
        or not isinstance(deadline, (int, float))
        or not math.isfinite(float(deadline))
    ):
        raise ValueError("authoring cleanup deadline must be finite")


def _require_cgroup_directory(path: Path, *, aggregate: bool) -> None:
    required = {"cgroup.events", "cgroup.procs", "cgroup.kill"}
    if aggregate:
        required.add("cgroup.controllers")
    for name in required:
        control = path / name
        try:
            metadata = control.lstat()
        except OSError as exc:
            raise AuthoringProcessResourceError(
                "authoring cgroup control is unavailable"
            ) from exc
        if stat.S_ISLNK(metadata.st_mode) or stat.S_ISDIR(metadata.st_mode):
            raise AuthoringProcessResourceError(
                "authoring cgroup control is not a pseudo-file"
            )


def _require_anchored_directory(
    path: Path,
    *,
    expected_parent: Path,
    allow_missing: bool,
) -> bool:
    try:
        metadata = path.lstat()
        resolved = path.resolve(strict=True)
    except FileNotFoundError:
        if allow_missing:
            return False
        raise AuthoringProcessResourceError(
            "authoring cgroup identity is unavailable"
        ) from None
    except OSError as exc:
        raise AuthoringProcessResourceError(
            "authoring cgroup identity is unavailable"
        ) from exc
    if (
        path.parent != expected_parent
        or resolved != path
        or stat.S_ISLNK(metadata.st_mode)
        or not stat.S_ISDIR(metadata.st_mode)
    ):
        raise AuthoringProcessResourceError(
            "authoring cgroup identity is not an anchored directory"
        )
    return True


def _managed_root_directories(root: Path) -> tuple[Path, ...]:
    directories = _directory_entries(root, label="authoring delegated cgroup root")
    validated: list[Path] = []
    for entry in directories:
        if not (
            is_runtime_invocation_cgroup_name(entry.name)
            or authoring_cgroup_package_id(entry.name) is not None
        ):
            raise AuthoringProcessResourceError(
                "authoring delegated cgroup root contains an unknown identity"
            )
        if not _require_anchored_directory(
            entry,
            expected_parent=root,
            allow_missing=True,
        ):
            continue
        validated.append(entry)
    return tuple(validated)


def _directory_entries(path: Path, *, label: str) -> tuple[Path, ...]:
    try:
        entries = tuple(path.iterdir())
    except OSError as exc:
        raise AuthoringProcessResourceError(f"{label} cannot be scanned") from exc
    directories: list[Path] = []
    for entry in entries:
        try:
            metadata = entry.lstat()
        except OSError as exc:
            raise AuthoringProcessResourceError(f"{label} entry is unreadable") from exc
        if stat.S_ISLNK(metadata.st_mode):
            raise AuthoringProcessResourceError(f"{label} contains a symlink")
        if stat.S_ISDIR(metadata.st_mode):
            directories.append(entry)
            continue
        if _CGROUP_CONTROL_RE(entry.name) is None:
            raise AuthoringProcessResourceError(
                f"{label} contains an unknown non-directory entry"
            )
    return tuple(directories)


def _settle_authoring_parent(
    parent: Path,
    *,
    deadline: float,
    expected_worker: str | None = None,
) -> None:
    _finite_deadline(deadline)
    package = authoring_cgroup_package_id(parent.name)
    if package is None:
        raise AuthoringProcessResourceError(
            "authoring cgroup parent identity is invalid"
        )
    if not _require_anchored_directory(
        parent,
        expected_parent=parent.parent,
        allow_missing=True,
    ):
        return
    children = _directory_entries(parent, label="authoring cgroup")
    kinds: set[str] = set()
    workers: set[str] = set()
    for child in children:
        matched = _AUTHORING_LEAF_RE(child.name)
        if matched is None:
            raise AuthoringProcessResourceError(
                "authoring cgroup contains an unknown worker leaf"
            )
        kinds.add(matched.group("kind"))
        workers.add(matched.group("worker"))
        _require_anchored_directory(
            child,
            expected_parent=parent,
            allow_missing=False,
        )
    if len(kinds) != len(children) or len(workers) > 1:
        raise AuthoringProcessResourceError(
            "authoring cgroup worker leaves are inconsistent"
        )
    if expected_worker is not None and workers and workers != {_worker_id(expected_worker)}:
        raise AuthoringProcessResourceError(
            "authoring cgroup worker identity changed"
        )
    _kill_if_populated(parent)
    _wait_empty_or_absent(parent, deadline=deadline)
    # cgroup.kill on the aggregate covers descendants created during a fork
    # storm.  Rescan after populated=0 before removing every now-empty leaf.
    children = _directory_entries(parent, label="authoring cgroup")
    for child in children:
        matched = _AUTHORING_LEAF_RE(child.name)
        if matched is None or (
            expected_worker is not None
            and matched.group("worker") != expected_worker
        ):
            raise AuthoringProcessResourceError(
                "authoring cgroup worker identity changed during settlement"
            )
        _settle_leaf(child, deadline=deadline)
    _wait_empty_or_absent(parent, deadline=deadline)
    _remove_empty_cgroup(parent, deadline=deadline)


def _settle_leaf(path: Path, *, deadline: float) -> None:
    _kill_if_populated(path)
    _wait_empty_or_absent(path, deadline=deadline)
    _remove_empty_cgroup(path, deadline=deadline)


def _settle_model_leaf(path: Path, *, deadline: float) -> None:
    """Prove a model boundary empty without removing its rendezvous leaf."""

    _kill_if_populated(path)
    _wait_empty_or_absent(path, deadline=deadline)


def _populated(path: Path) -> bool | None:
    try:
        payload = (path / "cgroup.events").read_text(encoding="ascii")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise AuthoringProcessResourceError(
            "authoring cgroup populated state is unreadable"
        ) from exc
    values: dict[str, str] = {}
    for line in payload.splitlines():
        fields = line.split()
        if len(fields) != 2 or fields[0] in values:
            raise AuthoringProcessResourceError(
                "authoring cgroup events are malformed"
            )
        values[fields[0]] = fields[1]
    if values.get("populated") not in {"0", "1"}:
        raise AuthoringProcessResourceError(
            "authoring cgroup populated state is invalid"
        )
    return values["populated"] == "1"


def _kill_if_populated(path: Path) -> None:
    if _populated(path) is not True:
        return
    try:
        (path / "cgroup.kill").write_text("1", encoding="ascii")
    except FileNotFoundError:
        # Exact disappearance is a valid concurrent-settlement proof: cgroup
        # v2 cannot remove a populated directory.
        return
    except OSError as exc:
        raise AuthoringProcessResourceError(
            "authoring cgroup kill could not be issued"
        ) from exc


def _wait_empty_or_absent(path: Path, *, deadline: float) -> None:
    while _populated(path) is True:
        remaining = float(deadline) - time.monotonic()
        if remaining <= 0:
            raise AuthoringProcessResourceError(
                "authoring cgroup remained populated"
            )
        time.sleep(min(0.01, remaining))


def _remove_empty_cgroup(path: Path, *, deadline: float) -> None:
    while True:
        if _populated(path) is None:
            return
        try:
            path.rmdir()
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            remaining = float(deadline) - time.monotonic()
            if remaining <= 0:
                raise AuthoringProcessResourceError(
                    "empty authoring cgroup could not be removed"
                ) from exc
            time.sleep(min(0.01, remaining))


def _attach_process(path: Path, pid: int) -> None:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError("authoring process pid must be positive")
    before = _process_identity(pid)
    try:
        (path / "cgroup.procs").write_text(str(pid), encoding="ascii")
        members = {
            int(value)
            for value in (path / "cgroup.procs").read_text(encoding="ascii").split()
            if value.isdecimal()
        }
    except OSError as exc:
        raise AuthoringProcessResourceError(
            "authoring process cgroup attachment failed"
        ) from exc
    after = _process_identity(pid)
    if before[1] != after[1] or after[0] == "Z":
        raise AuthoringProcessResourceError(
            "authoring process identity changed during cgroup attachment"
        )
    expected = _unified_cgroup_name(path)
    observed = _process_unified_cgroup(pid)
    if pid not in members or (expected is not None and observed != expected):
        raise AuthoringProcessResourceError(
            "authoring process cgroup membership readback differs"
        )


def _process_identity(pid: int) -> tuple[str, int]:
    try:
        payload = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except (FileNotFoundError, ProcessLookupError) as exc:
        raise AuthoringProcessResourceError(
            "authoring process exited during cgroup attachment"
        ) from exc
    except OSError as exc:
        raise AuthoringProcessResourceError(
            "authoring process identity is unreadable"
        ) from exc
    closing = payload.rfind(")")
    fields = payload[closing + 1 :].split() if closing >= 0 else []
    if len(fields) <= 19 or len(fields[0]) != 1 or not fields[19].isdecimal():
        raise AuthoringProcessResourceError(
            "authoring process identity is malformed"
        )
    return fields[0], int(fields[19])


def _process_unified_cgroup(pid: int) -> str:
    try:
        payload = Path(f"/proc/{pid}/cgroup").read_text(encoding="ascii")
    except (FileNotFoundError, ProcessLookupError) as exc:
        raise AuthoringProcessResourceError(
            "authoring process exited during membership readback"
        ) from exc
    except OSError as exc:
        raise AuthoringProcessResourceError(
            "authoring process membership is unreadable"
        ) from exc
    for line in payload.splitlines():
        fields = line.split(":", 2)
        if len(fields) == 3 and fields[0] == "0" and fields[1] == "":
            return fields[2]
    raise AuthoringProcessResourceError(
        "authoring process membership is malformed"
    )


def _unified_cgroup_name(path: Path) -> str | None:
    try:
        return "/" + path.relative_to("/sys/fs/cgroup").as_posix()
    except ValueError:
        # Unit tests use a fake controller on an ordinary filesystem.  Kernel
        # membership is still proven in production, where the delegated root
        # is necessarily beneath /sys/fs/cgroup.
        return None


def _remove_partial_empty_tree(created: list[Path]) -> None:
    for path in reversed(created):
        try:
            if _populated(path) is False:
                path.rmdir()
        except BaseException:
            pass


__all__ = [
    "AUTHORING_CGROUP_ROOT_ENV",
    "AuthoringProcessResourceError",
    "AuthoringProcessResources",
    "agent_repo_root",
    "authoring_run_root",
    "authoring_cgroup_package_id",
    "cleanup_deadline",
    "is_runtime_invocation_cgroup_name",
    "git_toplevel",
    "settle_all_authoring_cgroups",
    "settle_package_authoring_cgroups",
]
