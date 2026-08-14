"""Aggregate cgroup resources for one trusted Site-AI invocation."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import math
import os
from pathlib import Path
import re
import time
from typing import Iterator, Protocol, runtime_checkable


class BrokerResourceError(RuntimeError):
    """An invocation worker could not be contained or settled."""


@runtime_checkable
class BrokerProcessResourceLease(Protocol):
    def attach(self, pid: int) -> None: ...

    def kill(self) -> None: ...

    def wait_empty(self, *, deadline: float) -> None: ...

    def close(self) -> None: ...


@runtime_checkable
class BrokerProcessResourceController(Protocol):
    def create(
        self,
        broker_id: str,
        *,
        memory_bytes: int,
        pids: int,
    ) -> BrokerProcessResourceLease: ...


class CgroupBrokerProcessResourceController:
    """Create worker leaves that inherit one invocation's aggregate limits."""

    def __init__(
        self,
        group: CgroupInvocationResourceGroup,
        *,
        prefix: str,
    ) -> None:
        if not isinstance(group, CgroupInvocationResourceGroup):
            raise TypeError("worker cgroup controller requires an invocation group")
        if not isinstance(prefix, str) or re.fullmatch(r"[a-z]+-", prefix) is None:
            raise ValueError("cgroup child prefix must be lowercase ASCII text")
        group._assert_open()
        self.root = group.path
        self.prefix = prefix
        self.group = group

    def create(
        self,
        broker_id: str,
        *,
        memory_bytes: int,
        pids: int,
    ) -> CgroupBrokerProcessResourceLease:
        _positive_int(memory_bytes, "memory_bytes")
        _positive_int(pids, "pids")
        self.group._require_limits(memory_bytes=memory_bytes, pids=pids)
        if not isinstance(broker_id, str) or not broker_id or not broker_id.isalnum():
            raise ValueError("broker_id must be non-empty ASCII alphanumeric text")
        path = self.root / f"{self.prefix}{broker_id}"
        created = False
        try:
            path.mkdir(mode=0o700)
            created = True
            for name in ("cgroup.kill", "cgroup.events", "cgroup.procs"):
                if not (path / name).exists():
                    raise BrokerResourceError(f"worker cgroup lacks {name}")
            return CgroupBrokerProcessResourceLease(path)
        except BaseException:
            if created:
                try:
                    path.rmdir()
                except OSError:
                    pass
            raise

    def create_unbounded(
        self,
        broker_id: str,
    ) -> CgroupBrokerProcessResourceLease:
        """Create a membership-only leaf without another resource ceiling."""

        self.group._require_unbounded()
        return self._create_leaf(broker_id)

    def open_unbounded(
        self,
        broker_id: str,
    ) -> CgroupBrokerProcessResourceLease:
        """Open and verify a previously created membership-only leaf."""

        self.group._require_unbounded()
        _cgroup_identity(broker_id, "broker_id")
        path = self.root / f"{self.prefix}{broker_id}"
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise BrokerResourceError("worker cgroup is unavailable") from exc
        if resolved != path or path.is_symlink() or not path.is_dir():
            raise BrokerResourceError("worker cgroup is not an anchored directory")
        for name in ("cgroup.kill", "cgroup.events", "cgroup.procs"):
            if not (path / name).exists():
                raise BrokerResourceError(f"worker cgroup lacks {name}")
        return CgroupBrokerProcessResourceLease(path)

    def _create_leaf(
        self,
        broker_id: str,
    ) -> CgroupBrokerProcessResourceLease:
        _cgroup_identity(broker_id, "broker_id")
        path = self.root / f"{self.prefix}{broker_id}"
        created = False
        try:
            path.mkdir(mode=0o700)
            created = True
            for name in ("cgroup.kill", "cgroup.events", "cgroup.procs"):
                if not (path / name).exists():
                    raise BrokerResourceError(f"worker cgroup lacks {name}")
            return CgroupBrokerProcessResourceLease(path)
        except BaseException:
            if created:
                try:
                    path.rmdir()
                except OSError:
                    pass
            raise


class CgroupInvocationResourceRoot:
    """Create invocation parents whose limits aggregate every worker leaf."""

    def __init__(self, delegated_root: str | Path) -> None:
        requested = Path(os.path.abspath(os.fspath(Path(delegated_root).expanduser())))
        try:
            root = requested.resolve(strict=True)
        except OSError as exc:
            raise BrokerResourceError(
                "delegated invocation cgroup root is unavailable"
            ) from exc
        if root != requested or root == Path("/sys/fs/cgroup"):
            raise BrokerResourceError(
                "delegated invocation cgroup root must be an explicit symlink-free subtree"
            )
        controllers = _words(root / "cgroup.controllers")
        enabled = _words(root / "cgroup.subtree_control")
        if not {"memory", "pids"}.issubset(controllers & enabled):
            raise BrokerResourceError(
                "delegated invocation cgroup root must enable memory and pids"
            )
        self.root = root

    def create(
        self,
        invocation_id: str,
        *,
        memory_bytes: int,
        pids: int,
    ) -> CgroupInvocationResourceGroup:
        _positive_int(memory_bytes, "memory_bytes")
        _positive_int(pids, "pids")
        if (
            not isinstance(invocation_id, str)
            or re.fullmatch(r"[0-9a-f]{32}", invocation_id) is None
        ):
            raise ValueError("invocation_id must be lowercase 128-bit hex")
        path = self.root / f"invocation-{invocation_id}"
        created = False
        try:
            path.mkdir(mode=0o700)
            created = True
            _write(path / "memory.max", str(memory_bytes))
            if (path / "memory.swap.max").exists():
                _write(path / "memory.swap.max", "0")
            if (path / "memory.oom.group").exists():
                _write(path / "memory.oom.group", "1")
            _write(path / "pids.max", str(pids))
            for name in (
                "cgroup.controllers",
                "cgroup.subtree_control",
                "cgroup.kill",
                "cgroup.events",
            ):
                if not (path / name).exists():
                    raise BrokerResourceError(f"invocation cgroup lacks {name}")
            _write(path / "cgroup.subtree_control", "+memory +pids")
            if not {"memory", "pids"}.issubset(_words(path / "cgroup.subtree_control")):
                raise BrokerResourceError(
                    "invocation cgroup could not delegate memory and pids"
                )
            if _read(path / "memory.max") != str(memory_bytes):
                raise BrokerResourceError(
                    "invocation cgroup memory limit readback differs"
                )
            if _read(path / "pids.max") != str(pids):
                raise BrokerResourceError(
                    "invocation cgroup pids limit readback differs"
                )
            return CgroupInvocationResourceGroup(
                path,
                memory_bytes=memory_bytes,
                pids=pids,
            )
        except BaseException:
            if created:
                _remove_empty_cgroup_tree(path, best_effort=True)
            raise

    def create_unbounded(self, invocation_id: str) -> CgroupInvocationResourceGroup:
        """Create an aggregate used only to contain and settle a process tree.

        ``max`` inherits the delegated root's operator limits.  This is used by
        authoring turns, whose only user-selected budget is their wall clock;
        the cgroup adds a killable membership boundary without silently adding
        a tighter memory or process-count budget.
        """

        _cgroup_identity(invocation_id, "invocation_id")
        path = self.root / f"invocation-{invocation_id}"
        created = False
        try:
            path.mkdir(mode=0o700)
            created = True
            _write(path / "memory.max", "max")
            if (path / "memory.swap.max").exists():
                _write(path / "memory.swap.max", "max")
            if (path / "memory.oom.group").exists():
                _write(path / "memory.oom.group", "1")
            _write(path / "pids.max", "max")
            for name in (
                "cgroup.controllers",
                "cgroup.subtree_control",
                "cgroup.kill",
                "cgroup.events",
            ):
                if not (path / name).exists():
                    raise BrokerResourceError(f"invocation cgroup lacks {name}")
            _write(path / "cgroup.subtree_control", "+memory +pids")
            if not {"memory", "pids"}.issubset(
                _words(path / "cgroup.subtree_control")
            ):
                raise BrokerResourceError(
                    "invocation cgroup could not delegate memory and pids"
                )
            if _read(path / "memory.max") != "max":
                raise BrokerResourceError(
                    "unbounded invocation cgroup memory setting differs"
                )
            if _read(path / "pids.max") != "max":
                raise BrokerResourceError(
                    "unbounded invocation cgroup pids setting differs"
                )
            return CgroupInvocationResourceGroup(
                path,
                memory_bytes=None,
                pids=None,
            )
        except BaseException:
            if created:
                _remove_empty_cgroup_tree(path, best_effort=True)
            raise

    def open_unbounded(self, invocation_id: str) -> CgroupInvocationResourceGroup:
        """Open an existing membership-only aggregate by its managed identity."""

        _cgroup_identity(invocation_id, "invocation_id")
        path = self.root / f"invocation-{invocation_id}"
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise BrokerResourceError("invocation cgroup is unavailable") from exc
        if resolved != path or path.is_symlink() or not path.is_dir():
            raise BrokerResourceError("invocation cgroup is not an anchored directory")
        for name in (
            "cgroup.controllers",
            "cgroup.subtree_control",
            "cgroup.kill",
            "cgroup.events",
        ):
            if not (path / name).exists():
                raise BrokerResourceError(f"invocation cgroup lacks {name}")
        if _read(path / "memory.max") != "max" or _read(path / "pids.max") != "max":
            raise BrokerResourceError("membership-only invocation limits differ")
        if not {"memory", "pids"}.issubset(_words(path / "cgroup.subtree_control")):
            raise BrokerResourceError("invocation cgroup delegation differs")
        return CgroupInvocationResourceGroup(
            path,
            memory_bytes=None,
            pids=None,
        )


class CgroupInvocationResourceGroup:
    """One aggregate parent and its independently settled worker leaves."""

    __slots__ = ("_closed", "_memory_bytes", "_path", "_pids")

    _CHILD_PREFIXES = frozenset({"package-", "db-", "http-", "browser-"})

    def __init__(
        self,
        path: Path,
        *,
        memory_bytes: int | None,
        pids: int | None,
    ) -> None:
        self._path = path
        if (memory_bytes is None) != (pids is None):
            raise ValueError("invocation limits must both be bounded or unbounded")
        self._memory_bytes = (
            None
            if memory_bytes is None
            else _positive_int(memory_bytes, "memory_bytes")
        )
        self._pids = None if pids is None else _positive_int(pids, "pids")
        self._closed = False

    @property
    def path(self) -> Path:
        return self._path

    @property
    def memory_bytes(self) -> int | None:
        return self._memory_bytes

    @property
    def pids(self) -> int | None:
        return self._pids

    def controller(self, prefix: str) -> CgroupBrokerProcessResourceController:
        if prefix not in self._CHILD_PREFIXES:
            raise ValueError("unknown invocation cgroup child kind")
        if self._closed:
            raise BrokerResourceError("invocation resource group is closed")
        return CgroupBrokerProcessResourceController(
            self,
            prefix=prefix,
        )

    def _assert_open(self) -> None:
        if self._closed:
            raise BrokerResourceError("invocation resource group is closed")

    def _require_limits(self, *, memory_bytes: int, pids: int) -> None:
        self._assert_open()
        if memory_bytes != self.memory_bytes or pids != self.pids:
            raise BrokerResourceError(
                "worker limits must match the invocation aggregate"
            )

    def _require_unbounded(self) -> None:
        self._assert_open()
        if self.memory_bytes is not None or self.pids is not None:
            raise BrokerResourceError(
                "membership-only worker requires an unbounded invocation"
            )

    @property
    def populated(self) -> bool:
        values = _key_values((self.path / "cgroup.events").read_text())
        if values.get("populated") not in {"0", "1"}:
            raise BrokerResourceError("invocation cgroup populated state is invalid")
        return values["populated"] == "1"

    def kill(self) -> None:
        if self.populated:
            _write(self.path / "cgroup.kill", "1")

    def wait_empty(self, *, deadline: float) -> None:
        _finite_deadline(deadline)
        while self.populated:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BrokerResourceError(
                    "invocation aggregate cgroup did not become empty"
                )
            time.sleep(min(0.01, remaining))

    @contextmanager
    def reserve_browser_scratch(
        self,
        *,
        total_bytes: int,
        deadline: float,
    ) -> Iterator[int]:
        """Freeze authored processes and lease the remaining scratch bytes."""

        _positive_int(total_bytes, "scratch_bytes")
        _finite_deadline(deadline)
        package_leaves = tuple(self.path.glob("package-*"))
        if len(package_leaves) != 1:
            raise BrokerResourceError(
                "invocation package cgroup is unavailable for scratch accounting"
            )
        package = package_leaves[0]
        freeze = package / "cgroup.freeze"
        if not freeze.exists():
            raise BrokerResourceError("package cgroup cannot freeze scratch writers")
        _write(freeze, "1")
        try:
            _wait_frozen(package, expected="1", deadline=deadline)
            pids = _cgroup_pids(package)
            if not pids:
                raise BrokerResourceError(
                    "package cgroup has no process for scratch accounting"
                )
            used = _package_scratch_usage(pids, total_bytes=total_bytes)
            remaining = total_bytes - used
            if remaining <= 0:
                raise BrokerResourceError("invocation scratch budget is exhausted")
            yield remaining
        finally:
            try:
                _write(freeze, "0")
                _wait_frozen(package, expected="0", deadline=deadline)
            except BaseException as exc:
                raise BrokerResourceError(
                    "package cgroup could not resume after scratch accounting"
                ) from exc

    def close(self) -> None:
        if self._closed:
            return
        if self.populated:
            raise BrokerResourceError(
                "cannot remove a populated invocation aggregate cgroup"
            )
        _remove_empty_cgroup_tree(self.path, allowed_prefixes=self._CHILD_PREFIXES)
        self._closed = True


_CURRENT_INVOCATION_RESOURCES: ContextVar[CgroupInvocationResourceGroup | None] = (
    ContextVar("site_ai_invocation_resources", default=None)
)


@contextmanager
def bind_invocation_resources(
    resources: CgroupInvocationResourceGroup,
) -> Iterator[CgroupInvocationResourceGroup]:
    if not isinstance(resources, CgroupInvocationResourceGroup):
        raise TypeError("invocation resources must be a cgroup resource group")
    token = _CURRENT_INVOCATION_RESOURCES.set(resources)
    try:
        yield resources
    finally:
        _CURRENT_INVOCATION_RESOURCES.reset(token)


def current_invocation_resources() -> CgroupInvocationResourceGroup:
    resources = _CURRENT_INVOCATION_RESOURCES.get()
    if resources is None:
        raise BrokerResourceError("invocation resource group is not bound")
    return resources


class CgroupBrokerProcessResourceLease:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._closed = False

    def attach(self, pid: int) -> None:
        _positive_int(pid, "pid")
        worker_kind = self.path.name.partition("-")[0]
        if worker_kind not in {"package", "db", "http", "browser"}:
            worker_kind = "unknown"
        try:
            expected = "/" + self.path.relative_to("/sys/fs/cgroup").as_posix()
        except ValueError:
            expected = None
        deadline = time.monotonic() + 0.1
        while True:
            _write(self.path / "cgroup.procs", str(pid))
            members = {
                int(value)
                for value in (self.path / "cgroup.procs").read_text().split()
                if value.isdecimal()
            }
            observed = _process_unified_cgroup(pid)
            if pid in members and (expected is None or observed == expected):
                return
            if observed is None:
                raise BrokerResourceError(
                    f"{worker_kind} worker exited during cgroup attachment"
                )
            if _process_state(pid) == "Z":
                raise BrokerResourceError(
                    f"{worker_kind} worker became a zombie during cgroup attachment"
                )
            if time.monotonic() < deadline:
                time.sleep(0.001)
                continue
            if observed == expected:
                raise BrokerResourceError(
                    f"{worker_kind} worker cgroup membership readback is inconsistent"
                )
            if observed == _process_unified_cgroup(os.getpid()):
                raise BrokerResourceError(
                    f"{worker_kind} worker remained in the parent cgroup during attachment"
                )
            raise BrokerResourceError(
                f"{worker_kind} worker left its cgroup during attachment"
            )

    def kill(self) -> None:
        if self.populated:
            _write(self.path / "cgroup.kill", "1")

    @property
    def populated(self) -> bool:
        values = _key_values((self.path / "cgroup.events").read_text())
        if values.get("populated") not in {"0", "1"}:
            raise BrokerResourceError("broker cgroup populated state is invalid")
        return values["populated"] == "1"

    def wait_empty(self, *, deadline: float) -> None:
        _finite_deadline(deadline)
        while self.populated:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BrokerResourceError("broker cgroup did not become empty")
            time.sleep(min(0.01, remaining))

    def close(self) -> None:
        if self._closed:
            return
        if self.populated:
            raise BrokerResourceError("cannot remove a populated broker cgroup")
        self.path.rmdir()
        self._closed = True


def _write(path: Path, value: str) -> None:
    try:
        with path.open("w", encoding="ascii") as stream:
            stream.write(value)
    except OSError as exc:
        raise BrokerResourceError(
            f"cannot write broker cgroup control {path.name}"
        ) from exc


def _process_unified_cgroup(pid: int) -> str | None:
    try:
        payload = Path(f"/proc/{pid}/cgroup").read_text(encoding="ascii")
    except (FileNotFoundError, ProcessLookupError):
        return None
    except OSError as exc:
        raise BrokerResourceError(
            "broker worker cgroup membership is unreadable"
        ) from exc
    for line in payload.splitlines():
        fields = line.split(":", 2)
        if len(fields) == 3 and fields[0] == "0" and fields[1] == "":
            return fields[2]
    raise BrokerResourceError("broker worker cgroup membership is malformed")


def _process_state(pid: int) -> str | None:
    try:
        payload = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except (FileNotFoundError, ProcessLookupError):
        return None
    except OSError as exc:
        raise BrokerResourceError("worker process state is unreadable") from exc
    closing = payload.rfind(")")
    if closing < 0:
        raise BrokerResourceError("worker process state is malformed")
    fields = payload[closing + 1 :].split()
    if not fields or len(fields[0]) != 1:
        raise BrokerResourceError("worker process state is malformed")
    return fields[0]


def _words(path: Path) -> set[str]:
    try:
        return {word.removeprefix("+") for word in path.read_text().split()}
    except OSError as exc:
        raise BrokerResourceError(
            f"cannot read broker cgroup control {path.name}"
        ) from exc


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError as exc:
        raise BrokerResourceError(
            f"cannot read broker cgroup control {path.name}"
        ) from exc


def _remove_empty_cgroup_tree(
    path: Path,
    *,
    allowed_prefixes: frozenset[str] | None = None,
    best_effort: bool = False,
) -> None:
    if not path.exists():
        return
    try:
        children = tuple(entry for entry in path.iterdir() if entry.is_dir())
    except OSError as exc:
        if best_effort:
            return
        raise BrokerResourceError("invocation cgroup cannot be scanned") from exc
    for child in children:
        if allowed_prefixes is not None and not any(
            child.name.startswith(prefix) for prefix in allowed_prefixes
        ):
            raise BrokerResourceError("invocation cgroup contains an unknown child")
        try:
            values = _key_values((child / "cgroup.events").read_text())
            if values.get("populated") != "0":
                raise BrokerResourceError("invocation cgroup child is still populated")
            child.rmdir()
        except FileNotFoundError:
            continue
        except BrokerResourceError:
            raise
        except OSError as exc:
            raise BrokerResourceError(
                "empty invocation cgroup child cannot be removed"
            ) from exc
    try:
        path.rmdir()
    except OSError as exc:
        # On a real cgroup filesystem control pseudo-files do not prevent
        # rmdir. During partial setup on an ordinary filesystem there is no
        # execution capability to recover; leave it for the caller's durable
        # startup scanner instead of deleting unknown regular files.
        if best_effort:
            return
        raise BrokerResourceError("empty invocation cgroup cannot be removed") from exc


def _key_values(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2:
            raise BrokerResourceError("broker cgroup events are malformed")
        values[parts[0]] = parts[1]
    return values


def _wait_frozen(path: Path, *, expected: str, deadline: float) -> None:
    while True:
        values = _key_values((path / "cgroup.events").read_text())
        if values.get("frozen") == expected:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BrokerResourceError("package cgroup freeze transition timed out")
        time.sleep(min(0.01, remaining))


def _cgroup_pids(path: Path) -> tuple[int, ...]:
    try:
        values = tuple((path / "cgroup.procs").read_text().split())
    except OSError as exc:
        raise BrokerResourceError("package cgroup membership is unreadable") from exc
    if not values or any(not value.isdecimal() or int(value) <= 0 for value in values):
        return ()
    return tuple(sorted({int(value) for value in values}))


def _package_scratch_usage(pids: tuple[int, ...], *, total_bytes: int) -> int:
    """Find the sandbox tmpfs, ignoring bubblewrap's outer wait process."""

    usages: set[int] = set()
    oversized = False
    last_error: OSError | None = None
    for pid in pids:
        try:
            mountinfo = Path(f"/proc/{pid}/mountinfo").read_text()
            if not _has_tmpfs_scratch(mountinfo):
                continue
            usage = os.statvfs(Path(f"/proc/{pid}/root/scratch"))
        except OSError as exc:
            last_error = exc
            continue
        capacity = usage.f_frsize * usage.f_blocks
        tolerance = max(4096, usage.f_frsize)
        if capacity > total_bytes + tolerance:
            oversized = True
            continue
        usages.add(usage.f_frsize * (usage.f_blocks - usage.f_bavail))
    if len(usages) == 1:
        return usages.pop()
    if len(usages) > 1:
        raise BrokerResourceError("package scratch accounting is ambiguous")
    if oversized:
        raise BrokerResourceError(
            "package scratch capacity exceeds the invocation limit"
        )
    raise BrokerResourceError(
        "package scratch usage cannot be inspected"
    ) from last_error


def _has_tmpfs_scratch(mountinfo: str) -> bool:
    for line in mountinfo.splitlines():
        fields = line.split()
        try:
            separator = fields.index("-")
        except ValueError:
            continue
        if (
            len(fields) > separator + 1
            and len(fields) > 4
            and fields[4] == "/scratch"
            and fields[separator + 1] == "tmpfs"
        ):
            return True
    return False


def _positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _cgroup_identity(value: object, label: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{32}", value) is None:
        raise ValueError(f"{label} must be lowercase 128-bit hex")
    return value


def _finite_deadline(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError("deadline must be finite")
    return float(value)


__all__ = [
    "BrokerProcessResourceController",
    "BrokerProcessResourceLease",
    "BrokerResourceError",
    "CgroupBrokerProcessResourceController",
    "CgroupInvocationResourceGroup",
    "CgroupInvocationResourceRoot",
    "bind_invocation_resources",
    "current_invocation_resources",
]
