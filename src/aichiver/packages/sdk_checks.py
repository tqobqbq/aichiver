"""Bind direct SDK calls without importing candidate modules or evaluating arguments."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace

import site_package_sdk as sdk
from site_package_sdk import aio, results, state
from site_package_sdk.rpc import RemoteFunction

from aichiver.packages.contracts import PackageContractError

_MODULES = {"aio": aio, "state": state, "results": results}


def implementation(method):
    """Resolve both synchronous and awaitable RPC stubs to their host signature."""
    remote = getattr(method, "__self__", method)
    if isinstance(remote, RemoteFunction):
        from aichiver.packages.rpc import ENDPOINTS

        return inspect.unwrap(ENDPOINTS[remote.name])
    return method


def public_signature(function) -> inspect.Signature:
    signature = inspect.signature(function)
    parameters = tuple(signature.parameters.values())
    if parameters and parameters[0].name in {"self", "context"}:
        return signature.replace(parameters=parameters[1:])
    return signature


def _imports(tree: ast.Module) -> dict[str, str]:
    # Only file-level imports with an unambiguous binding. A shadow anywhere in
    # the file costs a check, never a false rejection of an unrelated method.
    imports = {}
    shadowed = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    return {}
                name = alias.asname or alias.name.split(".")[0]
                target = alias.name if alias.asname else name
                if isinstance(node, ast.ImportFrom):
                    target = "." * node.level + f"{node.module}.{alias.name}"
                if node not in tree.body or target.split(".")[0] != "site_package_sdk" or name in imports:
                    shadowed.add(name)
                else:
                    imports[name] = target
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            shadowed.add(node.id)
        elif isinstance(node, ast.arg):
            shadowed.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler,
                               ast.MatchAs, ast.MatchStar)):
            shadowed.add(node.name)
        elif isinstance(node, ast.MatchMapping):
            shadowed.add(node.rest)
    return {name: target for name, target in imports.items() if name not in shadowed}


def _resolve(function: ast.expr, imports: dict[str, str]):
    attrs = []
    while isinstance(function, ast.Attribute):
        attrs.append(function.attr)
        function = function.value
    if not isinstance(function, ast.Name) or function.id not in imports:
        return None
    value = sdk
    for name in [*imports[function.id].split(".")[1:], *reversed(attrs)]:
        if value is sdk and name in _MODULES:
            value = _MODULES[name]
        elif name in getattr(value, "__all__", ()) or (isinstance(value, SimpleNamespace) and name in vars(value)):
            value = getattr(value, name, None)
        elif inspect.isclass(value) and isinstance(vars(value).get(name), classmethod):
            value = getattr(value, name)
        else:
            return None
    return value if callable(value) else None


def check_sdk_calls(root: Path) -> None:
    for path in sorted(root.rglob("*.py")):
        source = path.read_bytes()
        if b"site_package_sdk" not in source:
            continue
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError:
            continue  # The runtime handles import and syntax failures.
        imports = _imports(tree)
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call) or any(isinstance(arg, ast.Starred) for arg in call.args):
                continue
            method = _resolve(call.func, imports)
            if method is None or any(key.arg is None for key in call.keywords):
                continue
            try:
                signature = public_signature(implementation(method))
            except (TypeError, ValueError):
                continue  # Built-in exception constructors can have no Python signature.
            try:
                signature.bind(*call.args, **{key.arg: key.value for key in call.keywords})
            except TypeError as exc:
                raise PackageContractError(
                    f"{path.relative_to(root)}:{call.lineno} {exc}. Expected {ast.unparse(call.func)}{signature}"
                ) from exc
