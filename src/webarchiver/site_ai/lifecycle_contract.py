"""Deterministic Site-AI package lifecycle contract validation.

Static validation consumes an immutable :class:`PackageTree`; it never imports
candidate code or evaluates module top-level statements.  Dynamic loading is a
separate operation intended to run only after the execution gate, transaction,
scratch directory, and invocation supervisor are established.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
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


ROUTER_PATH = "router.py"
LIFECYCLE_PATH = "lifecycle.py"
_IMPORT_LOCK = RLock()


class LifecycleContractError(ValueError):
    """A package tree does not implement the fixed lifecycle contract."""


class LifecycleLoadError(LifecycleContractError):
    """A statically valid package did not load with the same contract."""


@dataclass(frozen=True, slots=True)
class PackageContract:
    """Static contract bound to one immutable package tree digest."""

    tree: PackageTree
    limit_overrides: LifecycleLimits
    python_files: tuple[str, ...]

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
        _validate_literal_ctx_db_calls(parsed[path], path)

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
    )


def resolve_package_contract(
    package: PackageContract,
    global_limits: LifecycleLimits | Mapping[str, object],
) -> ResolvedPackageContract:
    if not isinstance(package, PackageContract):
        raise TypeError("package must be a PackageContract")
    try:
        effective = resolve_effective_limits(global_limits, package.limit_overrides)
    except LimitConfigurationError as exc:
        raise LifecycleContractError(str(exc)) from exc
    return ResolvedPackageContract(package=package, effective_limits=effective)


def validate_package_contract(
    candidate: str | Path | PackageTree,
    *,
    global_limits: LifecycleLimits | Mapping[str, object],
) -> ResolvedPackageContract:
    """Capture (when needed), statically validate, and resolve one candidate."""

    tree = candidate if isinstance(candidate, PackageTree) else PackageTree.capture(candidate)
    return resolve_package_contract(parse_package_contract(tree), global_limits)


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
            name: sys.modules.get(name)
            for name in ("lifecycle", "router")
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


_UNKNOWN_SQL_PARAMETERS = object()


def _validate_literal_ctx_db_calls(tree: ast.Module, path: str) -> None:
    policy = SqlPolicy()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _is_ctx_db_call(node.func):
            continue
        if not node.args or not isinstance(node.args[0], ast.Constant):
            continue
        statement = node.args[0].value
        if not isinstance(statement, str):
            continue
        parameters = _literal_sql_parameters(node)
        if parameters is _UNKNOWN_SQL_PARAMETERS:
            continue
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


def _literal_sql_parameters(call: ast.Call) -> object:
    if len(call.args) > 2:
        return _UNKNOWN_SQL_PARAMETERS
    parameter_node: ast.expr | None = call.args[1] if len(call.args) == 2 else None
    for keyword in call.keywords:
        if keyword.arg == "parameters":
            if parameter_node is not None:
                return _UNKNOWN_SQL_PARAMETERS
            parameter_node = keyword.value
        elif keyword.arg is None:
            return _UNKNOWN_SQL_PARAMETERS
    if parameter_node is None or (
        isinstance(parameter_node, ast.Constant) and parameter_node.value is None
    ):
        return None
    if isinstance(parameter_node, ast.Dict):
        keys: list[str] = []
        for key in parameter_node.keys:
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                return _UNKNOWN_SQL_PARAMETERS
            keys.append(key.value)
        return {key: None for key in keys}
    if isinstance(parameter_node, (ast.List, ast.Tuple)):
        return [None] * len(parameter_node.elts)
    return _UNKNOWN_SQL_PARAMETERS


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
        raise LifecycleContractError(
            f"{path} must define exactly one top-level {name} function"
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
        elif (
            isinstance(statement, ast.AnnAssign)
            and _target_contains_name(statement.target, "LIMITS")
        ):
            if not isinstance(statement.target, ast.Name) or statement.value is None:
                malformed = True
            elif statement.target.id == "LIMITS":
                assignments.append(statement.value)
        elif (
            isinstance(statement, ast.AugAssign)
            and _target_contains_name(statement.target, "LIMITS")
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
        if not isinstance(key_node, ast.Constant) or not isinstance(key_node.value, str):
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
        raise LifecycleLoadError(
            f"loaded {module.__name__}.{name} must be a synchronous function"
        )
    try:
        signature = inspect.signature(function, follow_wrapped=False)
    except (TypeError, ValueError) as exc:
        raise LifecycleLoadError(
            f"cannot inspect loaded {module.__name__}.{name}"
        ) from exc
    parameters = tuple(signature.parameters.values())
    if (
        tuple(parameter.name for parameter in parameters) != expected_parameters
        or any(
            parameter.kind is not inspect.Parameter.POSITIONAL_OR_KEYWORD
            or parameter.default is not inspect.Parameter.empty
            for parameter in parameters
        )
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
    "LoadedPackage",
    "PackageContract",
    "ResolvedPackageContract",
    "load_package_contract",
    "parse_package_contract",
    "resolve_package_contract",
    "validate_loaded_package",
    "validate_package_contract",
]
