from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import importlib.util
from pathlib import Path
import re
import sys
from types import ModuleType
from typing import Literal

from aichiver.integer_limits import validate_signed_int32
from aichiver.url_identity import canonical_wire_url

_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
SnapshotKind = Literal["live", "candidate", "activation", "frontend_action"]


class PackageSnapshotError(RuntimeError):
    pass


class LivePackageUnavailable(PackageSnapshotError):
    """A live package stopped admitting new operations while being pinned."""


class PackageContractError(PackageSnapshotError):
    pass


@dataclass(frozen=True, slots=True)
class PackageSnapshot:
    package_id: int
    source: Path
    digest: str
    kind: SnapshotKind = "live"
    commit_oid: str | None = None
    candidate_id: int | None = None

    def __post_init__(self) -> None:
        validate_signed_int32(self.package_id, label="package_id")
        source = Path(self.source).resolve(strict=True)
        if not source.is_dir():
            raise PackageSnapshotError("package snapshot source must be a directory")
        if _DIGEST_RE.fullmatch(self.digest) is None:
            raise PackageSnapshotError(
                "package snapshot digest must be lowercase SHA-256"
            )
        if self.kind not in {"live", "candidate", "activation", "frontend_action"}:
            raise PackageSnapshotError("unsupported package snapshot kind")
        if self.kind == "candidate" and self.candidate_id is None:
            raise PackageSnapshotError("candidate snapshot requires candidate_id")
        if self.candidate_id is not None:
            validate_signed_int32(self.candidate_id, label="candidate_id")
        object.__setattr__(self, "source", source)

    @property
    def identity(self) -> tuple[object, ...]:
        return (
            self.kind,
            self.package_id,
            self.candidate_id,
            self.commit_oid,
            self.digest,
        )

    @property
    def module_identity(self) -> tuple[object, ...]:
        namespace_owner: object = (
            self.candidate_id if self.kind == "candidate" else self.package_id
        )
        return (self.kind == "candidate", namespace_owner, self.digest, self.source)


@dataclass(frozen=True, slots=True)
class LoadedPackage:
    snapshot: PackageSnapshot
    namespace: str
    router: ModuleType
    lifecycle: ModuleType
    periodic: ModuleType | None
    frontend: ModuleType | None


LiveResolver = Callable[[int], PackageSnapshot]


class PackageRegistry:
    """Resolve, pin, and load package snapshots for one operation process."""

    def __init__(self, live_resolver: LiveResolver) -> None:
        if not callable(live_resolver):
            raise TypeError("live_resolver must be callable")
        self._live_resolver = live_resolver
        self._live: dict[int, LoadedPackage] = {}
        self._exact: dict[tuple[object, ...], LoadedPackage] = {}

    def pin_live(self, package_id: int) -> LoadedPackage:
        package = validate_signed_int32(package_id, label="package_id")
        cached = self._live.get(package)
        if cached is not None:
            return cached
        snapshot = self._live_resolver(package)
        if type(snapshot) is not PackageSnapshot or snapshot.package_id != package:
            raise PackageSnapshotError("live resolver returned the wrong snapshot")
        if snapshot.kind != "live":
            raise PackageSnapshotError("live resolver returned a non-live snapshot")
        loaded = self._load(snapshot)
        self._live[package] = loaded
        return loaded

    def pin_exact(self, snapshot: PackageSnapshot) -> LoadedPackage:
        if type(snapshot) is not PackageSnapshot:
            raise TypeError("snapshot must be PackageSnapshot")
        cached = self._exact.get(snapshot.identity)
        if cached is not None:
            return cached
        loaded = self._load(snapshot)
        self._exact[snapshot.identity] = loaded
        return loaded

    def route_for_url(
        self,
        *,
        package_id: int,
        ctx: object,
        url: str,
    ) -> tuple[LoadedPackage, str, object]:
        canonical = canonical_wire_url(url)
        loaded = self.pin_live(package_id)
        route = getattr(loaded.router, "route", None)
        if not callable(route):
            raise PackageContractError("router.py must define route(ctx, url)")
        handler = route(ctx, canonical)
        if handler is None:
            raise PackageContractError("router.route must return a handler")
        return loaded, canonical, handler

    def _load(self, snapshot: PackageSnapshot) -> LoadedPackage:
        namespace = _namespace(snapshot)
        existing = sys.modules.get(namespace)
        if existing is not None:
            marker = getattr(existing, "__site_ai_snapshot_identity__", None)
            if marker != snapshot.module_identity:
                raise PackageSnapshotError("dynamic package namespace collision")
        _install_namespace(namespace, snapshot)
        router = _load_required_module(namespace, snapshot.source, "router")
        lifecycle = _load_required_module(namespace, snapshot.source, "lifecycle")
        _validate_lifecycle(lifecycle)
        return LoadedPackage(
            snapshot=snapshot,
            namespace=namespace,
            router=router,
            lifecycle=lifecycle,
            periodic=_load_optional_module(namespace, snapshot.source, "periodic"),
            frontend=_load_optional_module(namespace, snapshot.source, "frontend"),
        )


def _namespace(snapshot: PackageSnapshot) -> str:
    revision = snapshot.digest
    if snapshot.kind == "candidate":
        candidate = _signed_segment(snapshot.candidate_id)
        return f"aichiver_dynamic_candidates.c{candidate}.r{revision}"
    package = _signed_segment(snapshot.package_id)
    return f"aichiver_dynamic_packages.p{package}.r{revision}"


def _signed_segment(value: int | None) -> str:
    if value is None:
        raise PackageSnapshotError("dynamic namespace identity is missing")
    return f"m{-value}" if value < 0 else str(value)


def _install_namespace(namespace: str, snapshot: PackageSnapshot) -> None:
    parts = namespace.split(".")
    for index in range(1, len(parts) + 1):
        name = ".".join(parts[:index])
        existing = sys.modules.get(name)
        if existing is not None:
            if index == len(parts):
                marker = getattr(existing, "__site_ai_snapshot_identity__", None)
                if marker != snapshot.module_identity:
                    raise PackageSnapshotError("dynamic package namespace collision")
            continue
        module = ModuleType(name)
        module.__package__ = name
        module.__path__ = [str(snapshot.source)] if index == len(parts) else []
        module.__spec__ = importlib.util.spec_from_loader(
            name,
            loader=None,
            is_package=True,
        )
        if index == len(parts):
            module.__site_ai_snapshot_identity__ = snapshot.module_identity
        sys.modules[name] = module


def _load_required_module(namespace: str, source: Path, stem: str) -> ModuleType:
    path = source / f"{stem}.py"
    if not path.is_file() or path.is_symlink():
        raise PackageContractError(f"package must contain a plain {stem}.py")
    return _load_module(namespace, path, stem)


def _load_optional_module(
    namespace: str,
    source: Path,
    stem: str,
) -> ModuleType | None:
    path = source / f"{stem}.py"
    if not path.exists():
        return None
    if not path.is_file() or path.is_symlink():
        raise PackageContractError(f"optional {stem}.py must be a plain file")
    return _load_module(namespace, path, stem)


def _load_module(namespace: str, path: Path, stem: str) -> ModuleType:
    name = f"{namespace}.{stem}"
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise PackageSnapshotError(f"cannot load package module: {stem}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def _validate_lifecycle(module: ModuleType) -> None:
    for name in ("prepare", "trial"):
        if not callable(getattr(module, name, None)):
            raise PackageContractError(f"lifecycle.py must define {name}(ctx)")


__all__ = [
    "LivePackageUnavailable",
    "LoadedPackage",
    "PackageContractError",
    "PackageRegistry",
    "PackageSnapshot",
    "PackageSnapshotError",
]
