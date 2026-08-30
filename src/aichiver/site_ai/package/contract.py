"""Site-AI package entrypoint validation for an immutable commit export.

Static validation reads ordinary files without executing candidate code.
Dynamic loading is a separate trusted-worker operation and is bound to the
same export directory; Git commit identity remains the sole revision identity.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
import importlib.machinery
import importlib.util
import inspect
import io
import json
import os
from pathlib import Path
import sys
from threading import RLock
import tokenize
from types import ModuleType
from typing import Any
from uuid import uuid4
import zipimport

from aichiver.site_ai.extensions.frontend import (
    FrontendRegistrationIdentity,
    FrontendReleaseError,
)

ROUTER_PATH = "router.py"
LIFECYCLE_PATH = "lifecycle.py"
FRONTEND_MANIFEST_PATH = "frontend.json"
_IMPORT_LOCK = RLock()
_IMPORT_ISSUE_LIMIT = 2
_IMPORT_TARGET_LIMIT = 256
_IMPORT_TARGET_MAX_CHARS = 512
_IMPORT_TARGET_MAX_SEGMENTS = 32
_CANDIDATE_MODULE_TARGET_LIMIT = 16_384
_CANDIDATE_MODULE_BINDING_LIMIT = 8_192
_CANDIDATE_MODULE_STRUCTURE_LIMIT = (
    _CANDIDATE_MODULE_TARGET_LIMIT + _CANDIDATE_MODULE_BINDING_LIMIT
)
_IMPORT_DISPLAY_CHARS = 48
_RUNTIME_IMPORT_ALIASES = frozenset({"os.path"})
_RUNTIME_FILE_LOADERS = (
    (
        importlib.machinery.SourceFileLoader,
        importlib.machinery.SOURCE_SUFFIXES,
    ),
    (
        importlib.machinery.SourcelessFileLoader,
        importlib.machinery.BYTECODE_SUFFIXES,
    ),
    (
        importlib.machinery.ExtensionFileLoader,
        importlib.machinery.EXTENSION_SUFFIXES,
    ),
)
_LIFECYCLE_FEEDBACK_ISSUES = frozenset(
    {"missing_prepare", "missing_trial", "invalid_contract"}
)
_LIFECYCLE_FEEDBACK_SEAL = object()


@dataclass(frozen=True, slots=True)
class _LifecycleFeedbackProjection:
    issue: str
    _seal: object

    def __post_init__(self) -> None:
        if (
            type(self.issue) is not str
            or self.issue not in _LIFECYCLE_FEEDBACK_ISSUES
            or self._seal is not _LIFECYCLE_FEEDBACK_SEAL
        ):
            raise ValueError("lifecycle feedback projection is invalid")


class LifecycleContractError(ValueError):
    """A package tree does not implement the fixed lifecycle contract."""

    def __init__(
        self,
        message: object,
        *,
        _feedback_issue: str = "invalid_contract",
        _feedback_seal: object | None = None,
    ) -> None:
        if type(_feedback_issue) is not str or (
            _feedback_issue not in _LIFECYCLE_FEEDBACK_ISSUES
        ):
            raise ValueError("lifecycle feedback issue is invalid")
        if (
            _feedback_issue != "invalid_contract"
            and _feedback_seal is not _LIFECYCLE_FEEDBACK_SEAL
        ):
            raise ValueError("lifecycle feedback issue is not host sealed")
        super().__init__(message)
        self.__feedback_projection = _LifecycleFeedbackProjection(
            issue=_feedback_issue,
            _seal=_LIFECYCLE_FEEDBACK_SEAL,
        )


class LifecycleLoadError(LifecycleContractError):
    """A statically valid package did not load with the same contract."""


class MissingCandidateModule(LifecycleContractError):
    """One or more imports cannot resolve inside the package runtime."""


def lifecycle_feedback_issue(error: BaseException) -> str | None:
    """Return the immutable typed issue carried by an exact host error."""

    if type(error) not in {
        LifecycleContractError,
        LifecycleLoadError,
        MissingCandidateModule,
    }:
        return None
    try:
        projection = object.__getattribute__(
            error,
            "_LifecycleContractError__feedback_projection",
        )
    except (AttributeError, TypeError):
        return None
    return (
        projection.issue
        if type(projection) is _LifecycleFeedbackProjection
        and projection._seal is _LIFECYCLE_FEEDBACK_SEAL
        else None
    )


@dataclass(frozen=True, slots=True)
class PackageContract:
    """Static facts read from one immutable commit export directory."""

    root: Path
    paths: tuple[str, ...]
    python_files: tuple[str, ...]
    frontend_registration: FrontendRegistrationIdentity | None
    _absolute_imports: tuple[_ImportIssue, ...] = field(
        default=(),
        repr=False,
        compare=False,
        kw_only=True,
    )
@dataclass(frozen=True, slots=True)
class LoadedPackage:
    """Dynamically checked entrypoints from one materialized package tree."""

    router_module: ModuleType
    lifecycle_module: ModuleType
    route: Any
    prepare: Any
    trial: Any


@dataclass(frozen=True, slots=True)
class _CandidateModuleIndex:
    targets: frozenset[tuple[str, ...]]
    plain_modules: frozenset[tuple[str, ...]]
    explicit_packages: frozenset[tuple[str, ...]]
    module_bindings: frozenset[tuple[tuple[str, ...], str]]
    roots: frozenset[str]


@dataclass(frozen=True, slots=True)
class _ImportIssue:
    path: str
    line: int
    target: str
    reason: str


def parse_package_contract(package_root: str | Path) -> PackageContract:
    """Compile and inspect one immutable export without executing its code."""

    root = _package_root(package_root)
    paths = _package_paths(root)
    _required_entry(paths, ROUTER_PATH)
    _required_entry(paths, LIFECYCLE_PATH)

    parsed: dict[str, ast.Module] = {}
    python_files = tuple(path for path in paths if path.endswith(".py"))
    for path in python_files:
        parsed[path] = _compile_python(root, path)
    absolute_imports = _validate_import_closure(paths, parsed)
    frontend_registration = _frontend_registration(root, paths)

    _require_sync_function(parsed[ROUTER_PATH], "route", ("ctx", "url"), ROUTER_PATH)
    _require_sync_function(
        parsed[LIFECYCLE_PATH], "prepare", ("ctx",), LIFECYCLE_PATH
    )
    _require_sync_function(parsed[LIFECYCLE_PATH], "trial", ("ctx",), LIFECYCLE_PATH)

    return PackageContract(
        root=root,
        paths=paths,
        python_files=python_files,
        frontend_registration=frontend_registration,
        _absolute_imports=absolute_imports,
    )


def validate_package_imports(package: PackageContract) -> None:
    """Check environment-bound imports without executing any module code."""

    if not isinstance(package, PackageContract):
        raise TypeError("package must be a PackageContract")
    _validate_runtime_imports(package._absolute_imports)


def validate_package_contract(package_root: str | Path) -> PackageContract:
    """Statically validate one immutable candidate commit export."""

    package = parse_package_contract(package_root)
    validate_package_imports(package)
    return package


def validate_loaded_package(
    package: PackageContract,
    *,
    router_module: ModuleType,
    lifecycle_module: ModuleType,
) -> LoadedPackage:
    """Check the effective objects after candidate top-level code has run."""

    route = _loaded_sync_function(router_module, "route", ("ctx", "url"))
    prepare = _loaded_sync_function(lifecycle_module, "prepare", ("ctx",))
    trial = _loaded_sync_function(lifecycle_module, "trial", ("ctx",))
    return LoadedPackage(
        router_module=router_module,
        lifecycle_module=lifecycle_module,
        route=route,
        prepare=prepare,
        trial=trial,
    )


@contextmanager
def load_package_contract(
    package: PackageContract,
) -> Iterator[LoadedPackage]:
    """Import the validated export and dynamically verify its entrypoints.

    This helper supplies import hygiene, not process isolation.  Callers must
    invoke it inside their supervisor boundary.  Static and dynamic validation
    use the exact same immutable export root.
    """

    if not isinstance(package, PackageContract):
        raise TypeError("package must be a PackageContract")
    root = package.root

    namespace = f"_aichiver_site_package_{uuid4().hex}"
    root_text = str(root)
    with _IMPORT_LOCK:
        previous_aliases = {
            name: sys.modules.get(name) for name in ("lifecycle", "router")
        }
        before_modules = set(sys.modules)
        previous_bytecode_setting = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        sys.path.insert(0, root_text)
        root_module = ModuleType(namespace)
        root_module.__package__ = namespace
        root_module.__path__ = [root_text]  # type: ignore[attr-defined]
        sys.modules[namespace] = root_module
        try:
            try:
                lifecycle_module = _load_module(
                    f"{namespace}.lifecycle",
                    root / LIFECYCLE_PATH,
                    alias="lifecycle",
                )
                router_module = _load_module(
                    f"{namespace}.router",
                    root / ROUTER_PATH,
                    alias="router",
                )
                loaded = validate_loaded_package(
                    package,
                    router_module=router_module,
                    lifecycle_module=lifecycle_module,
                )
            except LifecycleContractError:
                raise
            except Exception as exc:
                raise LifecycleLoadError(
                    f"package export {root} could not be loaded"
                ) from exc
            yield loaded
        finally:
            for name, module in tuple(sys.modules.items()):
                if name == namespace or name.startswith(f"{namespace}."):
                    sys.modules.pop(name, None)
                    continue
                if name not in before_modules and _module_is_under(module, root):
                    sys.modules.pop(name, None)
            for alias, previous in previous_aliases.items():
                sys.modules.pop(alias, None)
                if previous is not None:
                    sys.modules[alias] = previous
            try:
                sys.path.remove(root_text)
            except ValueError:
                pass
            sys.dont_write_bytecode = previous_bytecode_setting


def _package_root(value: str | Path) -> Path:
    if not isinstance(value, (str, Path)):
        raise TypeError("package_root must be a path")
    root = Path(os.path.abspath(os.fspath(Path(value).expanduser())))
    if root.is_symlink() or not root.is_dir():
        raise LifecycleContractError(
            f"package export root is not a plain directory: {root}"
        )
    return root


def _package_paths(root: Path) -> tuple[str, ...]:
    try:
        return tuple(
            sorted(
                path.relative_to(root).as_posix()
                for path in root.rglob("*")
                if path.is_file()
            )
        )
    except OSError as exc:
        raise LifecycleContractError(f"package export is unreadable: {root}") from exc


def _required_entry(paths: tuple[str, ...], path: str) -> None:
    if path not in paths:
        raise LifecycleContractError(f"package must contain {path}")


def _frontend_registration(
    root: Path,
    paths: tuple[str, ...],
) -> FrontendRegistrationIdentity | None:
    if FRONTEND_MANIFEST_PATH not in paths:
        return None
    path = root / FRONTEND_MANIFEST_PATH

    def exact_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise LifecycleContractError(
                    "frontend.json must not contain duplicate keys"
                )
            result[key] = value
        return result

    def reject_constant(value: str) -> object:
        raise LifecycleContractError(
            f"frontend.json contains a non-JSON constant: {value}"
        )

    try:
        value = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=exact_object,
            parse_constant=reject_constant,
        )
    except LifecycleContractError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LifecycleContractError("frontend.json is not strict UTF-8 JSON") from exc
    if type(value) is not dict or set(value) != {"name", "static_root"}:
        raise LifecycleContractError(
            "frontend.json must contain exactly name and static_root"
        )
    try:
        registration = FrontendRegistrationIdentity(
            name=value["name"],
            static_root=value["static_root"],
        )
    except (FrontendReleaseError, TypeError) as exc:
        raise LifecycleContractError("frontend.json registration is invalid") from exc
    static_root = root.joinpath(*registration.static_root.split("/"))
    if static_root.is_symlink() or not static_root.is_dir():
        raise LifecycleContractError("frontend.json static_root is unavailable")
    return registration


def _compile_python(root: Path, relative: str) -> ast.Module:
    try:
        data = (root / relative).read_bytes()
        encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
        source = data.decode(encoding)
        tree = ast.parse(source, filename=relative, mode="exec")
        compile(tree, relative, "exec", dont_inherit=True)
        return tree
    except (LookupError, OSError, SyntaxError, UnicodeDecodeError) as exc:
        raise LifecycleContractError(
            f"invalid Python source in {relative}: {exc}"
        ) from exc


def _validate_import_closure(
    paths: tuple[str, ...],
    parsed: Mapping[str, ast.Module],
) -> tuple[_ImportIssue, ...]:
    """Reject imports that cannot resolve in the isolated package runtime.

    Candidate files are available only through the synthetic package namespace,
    so internal imports must be package-relative. Absolute imports that do not
    collide with candidate modules are returned as immutable structural facts.
    Runtime visibility is checked separately by :func:`validate_package_contract`
    so parsing the same package tree remains deterministic.
    """

    modules = _candidate_module_index(paths, parsed)
    issues: list[_ImportIssue] = []
    absolute_imports: dict[str, _ImportIssue] = {}
    import_targets = 0
    for path, tree in parsed.items():
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            if isinstance(node, ast.Import):
                for alias in node.names:
                    import_targets += 1
                    _require_import_target_budget(import_targets)
                    _check_absolute_import(
                        path,
                        node.lineno,
                        alias.name,
                        modules,
                        absolute_imports,
                        issues,
                    )
                continue
            if node.level:
                import_targets += max(1, len(node.names))
                _require_import_target_budget(import_targets)
                _check_relative_import(path, node, modules, issues)
                continue
            assert node.module is not None
            import_targets += max(1, len(node.names))
            _require_import_target_budget(import_targets)
            _check_absolute_import(
                path,
                node.lineno,
                node.module,
                modules,
                absolute_imports,
                issues,
            )

    if issues:
        _raise_import_issues(issues)
    return tuple(absolute_imports.values())


def _raise_import_issues(issues: list[_ImportIssue]) -> None:
    rendered = "; ".join(
        f"{_compact_import_text(issue.path)}:{issue.line} "
        f"{_compact_import_text(issue.target)} [{issue.reason}]"
        for issue in issues[:_IMPORT_ISSUE_LIMIT]
    )
    shown = min(len(issues), _IMPORT_ISSUE_LIMIT)
    raise MissingCandidateModule(
        f"candidate import closure failed (total={len(issues)}, shown={shown}): "
        f"{rendered}"
    )


def _require_import_target_budget(count: int) -> None:
    if count > _IMPORT_TARGET_LIMIT:
        raise LifecycleContractError(
            f"candidate import graph exceeds {_IMPORT_TARGET_LIMIT} targets"
        )


def _compact_import_text(value: str) -> str:
    if len(value) <= _IMPORT_DISPLAY_CHARS:
        return value
    edge = (_IMPORT_DISPLAY_CHARS - 1) // 2
    return f"{value[:edge]}…{value[-edge:]}"


def _candidate_module_index(
    paths: tuple[str, ...],
    parsed: Mapping[str, ast.Module],
) -> _CandidateModuleIndex:
    targets: set[tuple[str, ...]] = set()
    plain_modules: set[tuple[str, ...]] = set()
    explicit_packages: set[tuple[str, ...]] = set()
    module_bindings: set[tuple[tuple[str, ...], str]] = set()

    def add_target(target: tuple[str, ...]) -> None:
        targets.add(target)
        if len(targets) > _CANDIDATE_MODULE_TARGET_LIMIT:
            raise LifecycleContractError(
                "candidate Python module index exceeds structural limits"
            )

    for path in paths:
        directories = tuple(path.split("/")[:-1])
        for depth in range(1, len(directories) + 1):
            add_target(directories[:depth])
    for path in parsed:
        parts = tuple(path.split("/"))
        directories = parts[:-1]
        for depth in range(1, len(directories) + 1):
            add_target(directories[:depth])
        filename = parts[-1]
        if filename == "__init__.py":
            if directories:
                explicit_packages.add(directories)
                add_target(directories)
            continue
        module = (*directories, filename[:-3])
        plain_modules.add(module)
        add_target(module)

    topology = _CandidateModuleIndex(
        targets=frozenset(targets),
        plain_modules=frozenset(plain_modules),
        explicit_packages=frozenset(explicit_packages),
        module_bindings=frozenset(),
        roots=frozenset(target[0] for target in targets if target),
    )
    for path, tree in parsed.items():
        parts = tuple(path.split("/"))
        directories = parts[:-1]
        if parts[-1] == "__init__.py" and not directories:
            # The production child creates the synthetic package root directly;
            # a candidate root __init__.py is compiled but never executed.
            continue
        module = (
            directories
            if parts[-1] == "__init__.py"
            else (*directories, parts[-1][:-3])
        )
        current_package = directories
        module_bindings.update(
            (module, name)
            for name in _module_top_level_bindings(
                tree,
                current_package=current_package,
                modules=topology,
            )
        )
        if (
            len(module_bindings) > _CANDIDATE_MODULE_BINDING_LIMIT
            or len(targets) + len(module_bindings) > _CANDIDATE_MODULE_STRUCTURE_LIMIT
        ):
            raise LifecycleContractError(
                "candidate Python module bindings exceed structural limits"
            )
    return _CandidateModuleIndex(
        targets=frozenset(targets),
        plain_modules=frozenset(plain_modules),
        explicit_packages=frozenset(explicit_packages),
        module_bindings=frozenset(module_bindings),
        roots=frozenset(target[0] for target in targets if target),
    )


def _module_top_level_bindings(
    tree: ast.Module,
    *,
    current_package: tuple[str, ...],
    modules: _CandidateModuleIndex,
) -> frozenset[str]:
    names: set[str] = set()

    def add(values: Iterable[str]) -> None:
        names.update(values)
        if len(names) > _CANDIDATE_MODULE_BINDING_LIMIT:
            raise LifecycleContractError(
                "candidate Python module bindings exceed structural limits"
            )

    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            add((statement.name,))
        elif isinstance(statement, ast.Assign):
            for target in statement.targets:
                add(_bound_target_names(target))
        elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
            add(_bound_target_names(statement.target))
        elif isinstance(statement, ast.Import):
            add(
                alias.asname or alias.name.split(".", 1)[0] for alias in statement.names
            )
        elif isinstance(statement, ast.ImportFrom) and statement.module is not None:
            add(
                alias.asname or alias.name
                for alias in statement.names
                if alias.name != "*"
            )
        elif isinstance(statement, ast.ImportFrom) and statement.level:
            if statement.level > len(current_package) + 1:
                continue
            base = current_package[: len(current_package) - (statement.level - 1)]
            add(
                alias.asname or alias.name
                for alias in statement.names
                if alias.name != "*"
                and _candidate_target_exists((*base, alias.name), modules)
            )
    return frozenset(names)


def _bound_target_names(target: ast.AST) -> frozenset[str]:
    if isinstance(target, ast.Name):
        return frozenset({target.id})
    if isinstance(target, (ast.Tuple, ast.List)):
        return frozenset(
            name for item in target.elts for name in _bound_target_names(item)
        )
    return frozenset()


def _check_absolute_import(
    path: str,
    line: int,
    target: str,
    modules: _CandidateModuleIndex,
    absolute_imports: dict[str, _ImportIssue],
    issues: list[_ImportIssue],
) -> None:
    root = target.split(".", 1)[0]
    shape_issue = _import_target_shape_issue(target)
    if shape_issue is not None:
        issues.append(
            _ImportIssue(
                path=path,
                line=line,
                target=target,
                reason=shape_issue,
            )
        )
        return
    if root in modules.roots:
        issues.append(
            _ImportIssue(
                path=path,
                line=line,
                target=target,
                reason="rename-or-use-relative",
            )
        )
        return
    absolute_imports.setdefault(
        target,
        _ImportIssue(
            path=path,
            line=line,
            target=target,
            reason="unavailable",
        ),
    )


def _import_target_shape_issue(target: str) -> str | None:
    if len(target) > _IMPORT_TARGET_MAX_CHARS:
        return "target-too-long"
    if len(target.split(".")) > _IMPORT_TARGET_MAX_SEGMENTS:
        return "target-too-deep"
    return None


def _validate_runtime_imports(imports: tuple[_ImportIssue, ...]) -> None:
    unavailable = [
        issue for issue in imports if not _runtime_import_target_available(issue.target)
    ]
    if unavailable:
        _raise_import_issues(unavailable)


def _check_relative_import(
    path: str,
    node: ast.ImportFrom,
    modules: _CandidateModuleIndex,
    issues: list[_ImportIssue],
) -> None:
    directories = tuple(path.split("/")[:-1])
    rendered_prefix = "." * node.level
    rendered_module = node.module or ""
    rendered_target = f"{rendered_prefix}{rendered_module}"
    if node.level > len(directories) + 1:
        issues.append(
            _ImportIssue(
                path=path,
                line=node.lineno,
                target=rendered_target,
                reason="escapes-package",
            )
        )
        return
    base = directories[: len(directories) - (node.level - 1)]
    if node.module:
        shape_issue = _import_target_shape_issue(node.module)
        if shape_issue is not None:
            issues.append(
                _ImportIssue(
                    path=path,
                    line=node.lineno,
                    target=rendered_target,
                    reason=shape_issue,
                )
            )
            return
        target = (*base, *node.module.split("."))
        if not _candidate_target_exists(target, modules):
            issues.append(
                _ImportIssue(
                    path=path,
                    line=node.lineno,
                    target=rendered_target,
                    reason="missing",
                )
            )
            return
        for alias in node.names:
            if alias.name == "*":
                continue
            child = (*target, alias.name)
            if _candidate_target_exists(child, modules) or (
                (target, alias.name) in modules.module_bindings
            ):
                continue
            issues.append(
                _ImportIssue(
                    path=path,
                    line=node.lineno,
                    target=f"{rendered_target}:{alias.name}",
                    reason="missing",
                )
            )
        return

    # ``from . import helper`` asks import machinery to load a child module
    # when the package itself does not statically provide attributes.  The
    # synthetic root and namespace-only directories provide no such symbols.
    for alias in node.names:
        if alias.name == "*":
            continue
        target = (*base, alias.name)
        if _candidate_target_exists(target, modules) or (
            (base, alias.name) in modules.module_bindings
        ):
            continue
        issues.append(
            _ImportIssue(
                path=path,
                line=node.lineno,
                target=f"{rendered_prefix}{alias.name}",
                reason="missing",
            )
        )


def _candidate_target_exists(
    target: tuple[str, ...],
    modules: _CandidateModuleIndex,
) -> bool:
    if not target or target not in modules.targets:
        return False
    for depth in range(1, len(target)):
        prefix = target[:depth]
        if prefix in modules.plain_modules and prefix not in modules.explicit_packages:
            return False
    return True


def _runtime_import_target_available(target: str) -> bool:
    if target in _RUNTIME_IMPORT_ALIASES:
        target = target.split(".", 1)[0]
    parts = target.split(".")
    if not parts or any(not part.isidentifier() for part in parts):
        return False
    search_paths = _mounted_runtime_import_paths()
    for depth in range(1, len(parts) + 1):
        fullname = ".".join(parts[:depth])
        spec = _trusted_runtime_spec(fullname, search_paths)
        if spec is None:
            return False
        if depth == len(parts):
            return True
        search_paths = tuple(
            location
            for location in (spec.submodule_search_locations or ())
            if _runtime_path_is_visible(location)
        )
        if not search_paths:
            return False
    return False


def _trusted_runtime_spec(
    fullname: str,
    search_paths: tuple[str, ...],
) -> importlib.machinery.ModuleSpec | None:
    for finder in (
        importlib.machinery.BuiltinImporter,
        importlib.machinery.FrozenImporter,
    ):
        try:
            spec = finder.find_spec(fullname)
        except (ImportError, OSError, ValueError):
            spec = None
        if spec is not None and _runtime_spec_is_visible(spec):
            return spec
    namespace_locations: list[str] = []
    for search_path in search_paths:
        spec = _fixed_path_spec(fullname, search_path)
        if spec is None or not _runtime_spec_is_visible(spec):
            continue
        if spec.loader is not None or spec.origin is not None:
            return spec
        namespace_locations.extend(
            location
            for location in (spec.submodule_search_locations or ())
            if _runtime_path_is_visible(location)
        )
    if namespace_locations:
        namespace = importlib.machinery.ModuleSpec(
            fullname,
            loader=None,
            is_package=True,
        )
        namespace.submodule_search_locations = list(dict.fromkeys(namespace_locations))
        return namespace
    return None


def _fixed_path_spec(
    fullname: str,
    search_path: str,
) -> importlib.machinery.ModuleSpec | None:
    try:
        if Path(search_path).is_dir():
            finder = importlib.machinery.FileFinder(
                search_path,
                *_RUNTIME_FILE_LOADERS,
            )
        else:
            finder = zipimport.zipimporter(search_path)
        return finder.find_spec(fullname)
    except (ImportError, OSError, ValueError, zipimport.ZipImportError):
        return None


def _mounted_runtime_import_paths() -> tuple[str, ...]:
    paths: list[str] = []
    for raw in sys.path:
        if not raw:
            continue
        try:
            resolved = Path(raw).resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            continue
        paths.append(os.fspath(resolved))
    return tuple(dict.fromkeys(paths))


def _runtime_spec_is_visible(spec: importlib.machinery.ModuleSpec) -> bool:
    origin = spec.origin
    if origin in {"built-in", "frozen"}:
        return True
    if isinstance(origin, str) and _runtime_path_is_visible(origin):
        return True
    locations = spec.submodule_search_locations
    return bool(
        locations and any(_runtime_path_is_visible(location) for location in locations)
    )


def _runtime_path_is_visible(value: str) -> bool:
    try:
        path = Path(value).resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return False
    return path.exists()


def _require_sync_function(
    tree: ast.Module,
    name: str,
    expected_parameters: tuple[str, ...],
    path: str,
) -> None:
    matches = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == name
    ]
    if len(matches) != 1:
        issue = (
            {"prepare": "missing_prepare", "trial": "missing_trial"}.get(
                name,
                "invalid_contract",
            )
            if not matches
            else "invalid_contract"
        )
        raise LifecycleContractError(
            f"{path} must define exactly one top-level {name} function",
            _feedback_issue=issue,
            _feedback_seal=_LIFECYCLE_FEEDBACK_SEAL,
        )
    function = matches[0]
    if isinstance(function, ast.AsyncFunctionDef):
        raise LifecycleContractError(f"{path}:{name} must be synchronous")
    if function.decorator_list:
        raise LifecycleContractError(f"{path}:{name} must not be decorated")
    if any(
        _statement_rebinds_name(statement, name)
        for statement in tree.body
        if statement is not function
    ):
        raise LifecycleContractError(f"{path}:{name} must not be rebound")
    arguments = function.args
    if (
        arguments.posonlyargs
        or tuple(argument.arg for argument in arguments.args) != expected_parameters
        or arguments.vararg is not None
        or arguments.kwonlyargs
        or arguments.kwarg is not None
        or arguments.defaults
        or arguments.kw_defaults
    ):
        rendered = ", ".join(expected_parameters)
        raise LifecycleContractError(
            f"{path}:{name} must have signature {name}({rendered})"
        )


def _target_contains_name(target: ast.AST, name: str) -> bool:
    if isinstance(target, ast.Name):
        return target.id == name
    if isinstance(target, (ast.Tuple, ast.List)):
        return any(_target_contains_name(item, name) for item in target.elts)
    if isinstance(target, (ast.Attribute, ast.Subscript)):
        return _target_contains_name(target.value, name)
    return False


def _statement_rebinds_name(statement: ast.stmt, name: str) -> bool:
    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return statement.name == name
    if isinstance(statement, ast.Assign):
        return any(_target_contains_name(target, name) for target in statement.targets)
    if isinstance(statement, (ast.AnnAssign, ast.AugAssign)):
        return _target_contains_name(statement.target, name)
    if isinstance(statement, (ast.Import, ast.ImportFrom)):
        return any(
            (alias.asname or alias.name.split(".", 1)[0]) == name
            for alias in statement.names
        )
    return False


def _loaded_sync_function(
    module: ModuleType,
    name: str,
    expected_parameters: tuple[str, ...],
) -> Any:
    function = getattr(module, name, None)
    if not inspect.isfunction(function) or inspect.iscoroutinefunction(function):
        issue = (
            {"prepare": "missing_prepare", "trial": "missing_trial"}.get(
                name,
                "invalid_contract",
            )
            if function is None
            else "invalid_contract"
        )
        raise LifecycleLoadError(
            f"loaded {module.__name__}.{name} must be a synchronous function",
            _feedback_issue=issue,
            _feedback_seal=_LIFECYCLE_FEEDBACK_SEAL,
        )
    try:
        signature = inspect.signature(function, follow_wrapped=False)
    except (TypeError, ValueError) as exc:
        raise LifecycleLoadError(
            f"cannot inspect loaded {module.__name__}.{name}"
        ) from exc
    parameters = tuple(signature.parameters.values())
    if tuple(parameter.name for parameter in parameters) != expected_parameters or any(
        parameter.kind is not inspect.Parameter.POSITIONAL_OR_KEYWORD
        or parameter.default is not inspect.Parameter.empty
        for parameter in parameters
    ):
        rendered = ", ".join(expected_parameters)
        raise LifecycleLoadError(
            f"loaded {module.__name__}.{name} must have signature {name}({rendered})"
        )
    return function


def _load_module(name: str, path: Path, *, alias: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise LifecycleLoadError(f"cannot create an import spec for {path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


def _module_is_under(module: object, root: Path) -> bool:
    raw = getattr(module, "__file__", None)
    if not isinstance(raw, str):
        return False
    try:
        Path(raw).resolve(strict=False).relative_to(root)
    except (OSError, ValueError):
        return False
    return True


__all__ = [
    "FRONTEND_MANIFEST_PATH",
    "LIFECYCLE_PATH",
    "ROUTER_PATH",
    "LifecycleContractError",
    "LifecycleLoadError",
    "MissingCandidateModule",
    "lifecycle_feedback_issue",
    "LoadedPackage",
    "PackageContract",
    "load_package_contract",
    "parse_package_contract",
    "validate_loaded_package",
    "validate_package_imports",
    "validate_package_contract",
]
