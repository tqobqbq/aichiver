"""Bounded Python-source parsing and ContextVar provenance."""

from __future__ import annotations

import ast
import json
import re
import warnings
from collections import Counter
from collections.abc import Iterable, Mapping

_JS_TEMPLATE_LITERAL_RE = re.compile(
    r"(?s)(?:^|[;\n])\s*(?:const|let|var)\s+[A-Za-z_$][A-Za-z0-9_$]*"
    r"\s*=\s*(?:String[.]raw)?`(?P<body>(?:\\.|[^`])*)`"
)


def _proven_contextvar_names(value: object) -> frozenset[str]:
    """Prove receivers across full source units visible in one audit value."""

    proven: set[str] = set()
    rebound: set[str] = set()
    for text in _iter_text_leaves(value):
        for source in _python_source_units(text):
            bindings, other_assignments = _python_contextvar_bindings(source)
            proven.update(bindings)
            rebound.update(other_assignments)
    return frozenset(proven - rebound)


def _iter_text_leaves(value: object) -> Iterable[str]:
    yield from _iter_text_leaves_bounded(value, json_depth=0)


def _iter_text_leaves_bounded(
    value: object,
    *,
    json_depth: int,
) -> Iterable[str]:
    if isinstance(value, bytes):
        yield from _iter_text_leaves_bounded(
            value.decode("utf-8", "replace"),
            json_depth=json_depth,
        )
        return
    if isinstance(value, str):
        yield value
        if json_depth >= 2:
            return
        candidates = [value.strip()]
        first = value.find("{")
        last = value.rfind("}")
        if first >= 0 and last > first:
            candidates.append(value[first : last + 1])
        for candidate in candidates:
            try:
                decoded = json.loads(candidate)
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
            if isinstance(decoded, (Mapping, list, tuple)):
                yield from _iter_text_leaves_bounded(
                    decoded,
                    json_depth=json_depth + 1,
                )
                break
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield from _iter_text_leaves_bounded(
                key,
                json_depth=json_depth,
            )
            yield from _iter_text_leaves_bounded(
                item,
                json_depth=json_depth,
            )
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_text_leaves_bounded(
                item,
                json_depth=json_depth,
            )


def _python_source_units(text: str) -> Iterable[str]:
    """Yield complete Python units or a syntactically closed leading prefix."""

    candidates = [text]
    candidates.extend(
        match.group("body") for match in _JS_TEMPLATE_LITERAL_RE.finditer(text)
    )
    seen: set[str] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        parsed = _parseable_python_prefix(candidate)
        if parsed is not None:
            yield parsed


def _parseable_python_prefix(source: str) -> str | None:
    """Recover declarations from a bounded draft chunk ending mid-statement."""

    candidate = source
    for _attempt in range(32):
        try:
            _parse_python(candidate)
        except SyntaxError as exc:
            if exc.lineno is None or exc.lineno <= 1:
                return None
            lines = candidate.splitlines(keepends=True)
            end = min(len(lines), exc.lineno - 1)
            shortened = "".join(lines[:end]).rstrip()
            if not shortened or len(shortened) >= len(candidate):
                return None
            candidate = shortened
            continue
        except ValueError:
            return None
        return candidate
    return None


def _parse_python(source: str) -> ast.Module:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        return ast.parse(source)


def _python_contextvar_bindings(source: str) -> tuple[set[str], set[str]]:
    tree = _parse_python(source)
    module_aliases = {"contextvars"}
    constructor_aliases = {"ContextVar"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "contextvars":
                    module_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "contextvars":
            for alias in node.names:
                if alias.name == "ContextVar":
                    constructor_aliases.add(alias.asname or alias.name)

    stored_names: Counter[str] = Counter(
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
    )
    contextvars: set[str] = set()
    rebound: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        assigned_value = node.value
        function = assigned_value.func if isinstance(assigned_value, ast.Call) else None
        is_constructor = (
            isinstance(function, ast.Name) and function.id in constructor_aliases
        ) or (
            isinstance(function, ast.Attribute)
            and function.attr == "ContextVar"
            and isinstance(function.value, ast.Name)
            and function.value.id in module_aliases
        )
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if not isinstance(target, ast.Name):
                continue
            if is_constructor and stored_names[target.id] == 1:
                contextvars.add(target.id)
            elif not is_constructor:
                rebound.add(target.id)
    return contextvars, rebound
