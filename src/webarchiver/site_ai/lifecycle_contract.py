"""Deterministic Site-AI package lifecycle contract validation.

Static validation consumes an immutable :class:`PackageTree`; it never imports
candidate code or evaluates module top-level statements.  Dynamic loading is a
separate operation intended to run only after the execution gate, transaction,
scratch directory, and invocation supervisor are established.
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
import os
from pathlib import Path
import sys
from threading import RLock
import tokenize
from types import ModuleType
from typing import Any
from uuid import uuid4
import zipimport

from webarchiver.site_ai.db_broker import SqlPolicy, SqlPolicyError
from webarchiver.site_ai.limits import (
    LifecycleLimits,
    LimitConfigurationError,
    normalize_limit_config,
    resolve_effective_limits,
)
from webarchiver.site_ai.package_tree import (
    PackageTree,
    PackageTreeChanged,
    PackageTreeEntry,
)
from webarchiver.site_ai.semantic_validation import first_semantic_validation_issue

ROUTER_PATH = "router.py"
LIFECYCLE_PATH = "lifecycle.py"
_IMPORT_LOCK = RLock()
_MOUNTED_RUNTIME_ROOT = Path("/usr")
_PLATFORM_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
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
_UNCONDITIONAL_CONTROL_TRANSFERS = (
    ast.Return,
    ast.Raise,
    ast.Break,
    ast.Continue,
)
_UNREACHABLE_STATEMENT_CATEGORY = (
    "unreachable statement after unconditional control transfer"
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
    """Static contract bound to one immutable package tree digest."""

    tree: PackageTree
    limit_overrides: LifecycleLimits
    python_files: tuple[str, ...]
    _absolute_imports: tuple[_ImportIssue, ...] = field(
        default=(),
        repr=False,
        compare=False,
        kw_only=True,
    )

    @property
    def digest(self) -> str:
        return self.tree.digest


@dataclass(frozen=True, slots=True)
class ResolvedPackageContract:
    """A static package contract plus limits fixed for the next frame."""

    package: PackageContract
    effective_limits: LifecycleLimits

    @property
    def digest(self) -> str:
        return self.package.digest

    @property
    def tree(self) -> PackageTree:
        return self.package.tree

    @property
    def limit_overrides(self) -> LifecycleLimits:
        return self.package.limit_overrides


@dataclass(frozen=True, slots=True)
class LoadedPackage:
    """Dynamically checked entrypoints from one materialized package tree."""

    router_module: ModuleType
    lifecycle_module: ModuleType
    run: Any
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


def parse_package_contract(tree: PackageTree) -> PackageContract:
    """Compile and inspect one immutable tree without executing its code."""

    if not isinstance(tree, PackageTree):
        raise TypeError("tree must be a PackageTree")
    router = _required_entry(tree, ROUTER_PATH)
    lifecycle = _required_entry(tree, LIFECYCLE_PATH)

    parsed: dict[str, ast.Module] = {}
    python_files = tuple(
        entry.path for entry in tree.entries if entry.path.endswith(".py")
    )
    for path in python_files:
        entry = tree.get(path)
        assert entry is not None
        parsed[path] = _compile_python(entry)
    for path, module in parsed.items():
        _validate_unreachable_statements(module, path)
        _validate_conditional_branches(module, path)
        _validate_literal_ctx_db_calls(module, path)
    semantic_issue = first_semantic_validation_issue(parsed)
    if semantic_issue is not None:
        raise LifecycleContractError(semantic_issue.render())
    absolute_imports = _validate_import_closure(tree, parsed)

    _require_sync_function(parsed[router.path], "run", ("ctx", "request"), router.path)
    _require_sync_function(parsed[lifecycle.path], "prepare", ("ctx",), lifecycle.path)
    _require_sync_function(parsed[lifecycle.path], "trial", ("ctx",), lifecycle.path)
    raw_limits = _literal_limits(parsed[lifecycle.path], lifecycle.path)
    try:
        overrides = normalize_limit_config(raw_limits, label="lifecycle.py LIMITS")
    except LimitConfigurationError as exc:
        raise LifecycleContractError(str(exc)) from exc

    return PackageContract(
        tree=tree,
        limit_overrides=overrides,
        python_files=python_files,
        _absolute_imports=absolute_imports,
    )


def resolve_package_contract(
    package: PackageContract,
    global_limits: LifecycleLimits | Mapping[str, object],
) -> ResolvedPackageContract:
    if not isinstance(package, PackageContract):
        raise TypeError("package must be a PackageContract")
    validate_package_imports(package)
    try:
        effective = resolve_effective_limits(global_limits, package.limit_overrides)
    except LimitConfigurationError as exc:
        raise LifecycleContractError(str(exc)) from exc
    return ResolvedPackageContract(package=package, effective_limits=effective)


def validate_package_imports(package: PackageContract) -> None:
    """Check environment-bound imports without executing any module code."""

    if not isinstance(package, PackageContract):
        raise TypeError("package must be a PackageContract")
    _validate_runtime_imports(package._absolute_imports)


def validate_package_contract(
    candidate: str | Path | PackageTree,
    *,
    global_limits: LifecycleLimits | Mapping[str, object],
) -> ResolvedPackageContract:
    """Capture (when needed), statically validate, and resolve one candidate."""

    tree = (
        candidate
        if isinstance(candidate, PackageTree)
        else PackageTree.capture(candidate)
    )
    package = parse_package_contract(tree)
    return resolve_package_contract(package, global_limits)


def validate_loaded_package(
    package: PackageContract,
    *,
    router_module: ModuleType,
    lifecycle_module: ModuleType,
) -> LoadedPackage:
    """Check the effective objects after candidate top-level code has run."""

    run = _loaded_sync_function(router_module, "run", ("ctx", "request"))
    prepare = _loaded_sync_function(lifecycle_module, "prepare", ("ctx",))
    trial = _loaded_sync_function(lifecycle_module, "trial", ("ctx",))
    try:
        loaded_limits = normalize_limit_config(
            getattr(lifecycle_module, "LIMITS", None),
            label="loaded lifecycle.py LIMITS",
        )
    except LimitConfigurationError as exc:
        raise LifecycleLoadError(str(exc)) from exc
    if loaded_limits.as_dict() != package.limit_overrides.as_dict():
        raise LifecycleLoadError(
            "loaded lifecycle.py LIMITS differs from its static literal"
        )
    return LoadedPackage(
        router_module=router_module,
        lifecycle_module=lifecycle_module,
        run=run,
        prepare=prepare,
        trial=trial,
    )


@contextmanager
def load_package_contract(
    package: PackageContract,
    package_root: str | Path,
) -> Iterator[LoadedPackage]:
    """Import a sealed materialization and dynamically verify its entrypoints.

    This helper supplies import hygiene, not process isolation.  Callers must
    invoke it inside their supervisor boundary.  The materialized directory is
    recaptured before import and must exactly match the statically checked tree.
    """

    if not isinstance(package, PackageContract):
        raise TypeError("package must be a PackageContract")
    root = Path(os.path.abspath(os.fspath(Path(package_root).expanduser())))
    observed = PackageTree.capture(root)
    try:
        observed.require_digest(package.digest)
    except PackageTreeChanged as exc:
        raise LifecycleLoadError(str(exc)) from exc

    namespace = f"_webarchiver_site_package_{uuid4().hex}"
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
                    f"package {package.digest} could not be loaded"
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


def _required_entry(tree: PackageTree, path: str) -> PackageTreeEntry:
    entry = tree.get(path)
    if entry is None:
        raise LifecycleContractError(f"package must contain {path}")
    return entry


def _compile_python(entry: PackageTreeEntry) -> ast.Module:
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(entry.data).readline)
        source = entry.data.decode(encoding)
        tree = ast.parse(source, filename=entry.path, mode="exec")
        compile(tree, entry.path, "exec", dont_inherit=True)
        return tree
    except (LookupError, SyntaxError, UnicodeDecodeError) as exc:
        raise LifecycleContractError(
            f"invalid Python source in {entry.path}: {exc}"
        ) from exc


def _validate_import_closure(
    package: PackageTree,
    parsed: Mapping[str, ast.Module],
) -> tuple[_ImportIssue, ...]:
    """Reject imports that cannot resolve in the isolated package runtime.

    Candidate files are available only through the synthetic package namespace,
    so internal imports must be package-relative. Absolute imports that do not
    collide with candidate modules are returned as immutable structural facts.
    Runtime visibility is checked separately by :func:`validate_package_contract`
    so parsing the same package tree remains deterministic.
    """

    modules = _candidate_module_index(package, parsed)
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
    package: PackageTree,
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

    for entry in package.entries:
        directories = tuple(entry.path.split("/")[:-1])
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
        if _path_is_within(resolved, _MOUNTED_RUNTIME_ROOT):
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
    return _path_is_within(path, _MOUNTED_RUNTIME_ROOT) and not _path_is_within(
        path,
        _PLATFORM_PACKAGE_ROOT,
    )


def _path_is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _validate_conditional_branches(tree: ast.Module, path: str) -> None:
    """Reject conditionals whose selected branch can only do nothing."""

    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        for branch in (node.body, node.orelse):
            if len(branch) == 1 and isinstance(branch[0], ast.Pass):
                raise LifecycleContractError(
                    f"{path} (line {branch[0].lineno}) conditional branch "
                    "must not contain only pass"
                )


def _validate_unreachable_statements(tree: ast.Module, path: str) -> None:
    """Reject a statement directly following an unconditional transfer."""

    for node in ast.walk(tree):
        for _field_name, value in ast.iter_fields(node):
            if not isinstance(value, list) or not value:
                continue
            statements = tuple(item for item in value if isinstance(item, ast.stmt))
            if len(statements) != len(value):
                continue
            for statement, following in zip(statements, statements[1:]):
                if isinstance(statement, _UNCONDITIONAL_CONTROL_TRANSFERS):
                    raise LifecycleContractError(
                        f"{path} (line {following.lineno}) "
                        f"{_UNREACHABLE_STATEMENT_CATEGORY}"
                    )


def _validate_literal_ctx_db_calls(tree: ast.Module, path: str) -> None:
    policy = SqlPolicy()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _is_ctx_db_call(node.func):
            continue
        literal = _literal_ctx_db_arguments(node)
        if literal is None:
            continue
        statement, parameters = literal
        try:
            policy.validate(statement, parameters)
        except SqlPolicyError as exc:
            raise LifecycleContractError(
                f"{path} (line {node.lineno}) ctx.db literal SQL is invalid: {exc}"
            ) from exc


def _is_ctx_db_call(function: ast.expr) -> bool:
    return (
        isinstance(function, ast.Attribute)
        and function.attr in {"execute", "scalar", "scalars"}
        and isinstance(function.value, ast.Attribute)
        and function.value.attr == "db"
        and isinstance(function.value.value, ast.Name)
        and function.value.value.id == "ctx"
    )


def _literal_ctx_db_arguments(call: ast.Call) -> tuple[str, object] | None:
    if len(call.args) > 2:
        return None
    sql_node: ast.expr | None = call.args[0] if call.args else None
    parameter_node: ast.expr | None = call.args[1] if len(call.args) == 2 else None
    for keyword in call.keywords:
        if keyword.arg in {"sql", "statement"}:
            if sql_node is not None:
                return None
            sql_node = keyword.value
        elif keyword.arg == "parameters":
            if parameter_node is not None:
                return None
            parameter_node = keyword.value
        else:
            return None
    if not isinstance(sql_node, ast.Constant) or not isinstance(sql_node.value, str):
        return None
    if parameter_node is None or (
        isinstance(parameter_node, ast.Constant) and parameter_node.value is None
    ):
        return sql_node.value, None
    if isinstance(parameter_node, ast.Dict):
        keys: list[str] = []
        for key in parameter_node.keys:
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                return None
            keys.append(key.value)
        return sql_node.value, {key: None for key in keys}
    if isinstance(parameter_node, (ast.List, ast.Tuple)):
        return sql_node.value, [None] * len(parameter_node.elts)
    return None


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


def _literal_limits(tree: ast.Module, path: str) -> dict[str, dict[str, object]]:
    assignments: list[ast.AST] = []
    malformed = False
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and any(
            _target_contains_name(target, "LIMITS") for target in statement.targets
        ):
            if (
                len(statement.targets) != 1
                or not isinstance(statement.targets[0], ast.Name)
                or statement.targets[0].id != "LIMITS"
            ):
                malformed = True
            assignments.append(statement.value)
        elif isinstance(statement, ast.AnnAssign) and _target_contains_name(
            statement.target, "LIMITS"
        ):
            if not isinstance(statement.target, ast.Name) or statement.value is None:
                malformed = True
            elif statement.target.id == "LIMITS":
                assignments.append(statement.value)
        elif isinstance(statement, ast.AugAssign) and _target_contains_name(
            statement.target, "LIMITS"
        ):
            malformed = True

    if malformed or len(assignments) != 1:
        raise LifecycleContractError(
            f"{path} must assign LIMITS exactly once to a literal mapping"
        )
    return _literal_mapping(assignments[0], label=f"{path} LIMITS", nested=True)


def _literal_mapping(
    node: ast.AST,
    *,
    label: str,
    nested: bool,
) -> dict[str, Any]:
    if not isinstance(node, ast.Dict):
        raise LifecycleContractError(f"{label} must be a literal mapping")
    result: dict[str, Any] = {}
    for key_node, value_node in zip(node.keys, node.values, strict=True):
        if not isinstance(key_node, ast.Constant) or not isinstance(
            key_node.value, str
        ):
            raise LifecycleContractError(f"{label} keys must be literal strings")
        key = key_node.value
        if key in result:
            raise LifecycleContractError(f"{label} contains duplicate key {key!r}")
        if nested:
            result[key] = _literal_mapping(
                value_node,
                label=f"{label}[{key!r}]",
                nested=False,
            )
            continue
        try:
            result[key] = ast.literal_eval(value_node)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError) as exc:
            raise LifecycleContractError(
                f"{label}[{key!r}] must be a literal value"
            ) from exc
    return result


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
    "LIFECYCLE_PATH",
    "ROUTER_PATH",
    "LifecycleContractError",
    "LifecycleLoadError",
    "MissingCandidateModule",
    "lifecycle_feedback_issue",
    "LoadedPackage",
    "PackageContract",
    "ResolvedPackageContract",
    "load_package_contract",
    "parse_package_contract",
    "resolve_package_contract",
    "validate_loaded_package",
    "validate_package_imports",
    "validate_package_contract",
]
