"""Small, read-only views of package code and observed business data."""
from __future__ import annotations

import ast
from collections import Counter
from decimal import Decimal
import difflib
import math
import os
from pathlib import Path


def add_commands(commands) -> None:
    source = commands.add_parser("source", help="Outline a Python file or view a symbol, line range or release diff")
    source.add_argument("path", type=Path, help="Workspace-relative file")
    view = source.add_mutually_exclusive_group()
    view.add_argument("--symbol", help="Function, class or Class.method")
    view.add_argument("--lines", action="store_true", help="Show numbered lines instead of the outline")
    view.add_argument("--diff", action="store_true", help="Compare candidate file with the published version")
    source.add_argument("--start", type=int, default=1, help="First line of the selected view (1-based)")
    source.add_argument("--limit", type=int, default=60, help="Lines to return (max 200)")

    sample = commands.add_parser("sample", help="Preview a SELECT as columns and short rows")
    sample.add_argument("--sql", required=True, help="Single read-only query, e.g. aggregate counts or a keyed lookup")
    sample.add_argument("--limit", type=int, default=5, help="Rows to show (max 32)")

    changes = commands.add_parser(
        "changes", help="Compare successive observations from existing package data",
        epilog="Use a row per actual check. A change log alone misses unchanged checks. "
               "Counts cover adjacent pairs. 'only' counts changes to one field alone. "
               "Equal fields with different versions can reflect omitted fields.",
    )
    changes.add_argument("--sql", required=True, help=(
        "SELECT a stable scalar key AS entity, actual observation time AS observed_at, optional scalar ID AS version, "
        "and fields to compare. Order oldest first per entity. Use content keys for large values. JSON compares as text. "
        "Example: SELECT item_id AS entity, checked_at AS observed_at, revision AS version, "
        "price, body_hash FROM item_checks ORDER BY item_id, checked_at"
    ))
    changes.add_argument("--limit", type=int, default=1000, help="Observations to analyze (max 10000)")


def _clip(value: object, size: int = 160) -> str:
    text = str(value)
    return text if len(text) <= size else text[:size] + "…"


def _display(value: object):
    if value is None or isinstance(value, int) or (isinstance(value, float) and math.isfinite(value)):
        return value
    return _clip(value)


def _outline(nodes, prefix=""):
    for node in nodes:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            name = prefix + node.name
            start = (node.decorator_list or [node])[0].lineno
            yield name, start, node.end_lineno
            if isinstance(node, ast.ClassDef):
                yield from _outline(node.body, name + ".")


def _source(args) -> dict:
    path = args.path
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("use a workspace-relative path")
    if args.start < 1 or not 1 <= args.limit <= 200:
        raise ValueError("start must be positive and limit must be in 1..200")
    root = Path(os.environ.get("AICHIVER_CANDIDATE_ROOT") or os.environ.get("AICHIVER_DISCOVERY_ROOT", "."))
    file = root / path
    if args.diff:
        if not (release := os.environ.get("AICHIVER_RELEASE_ROOT")):
            raise ValueError("no published source is available for this candidate")
        base = Path(release) / path
        if not (base.exists() or file.exists()):
            raise FileNotFoundError(path)
        original = base.read_text(encoding="utf-8").splitlines() if base.exists() else []
        lines = file.read_text(encoding="utf-8").splitlines() if file.exists() else []
        view = list(difflib.unified_diff(original, lines, "release", "candidate", lineterm=""))
    else:
        text = file.read_text(encoding="utf-8")
        lines = text.splitlines()
        if args.lines:
            view = [f"{i} {line}" for i, line in enumerate(lines, 1)]
        else:
            view = _symbols(path, text, lines, args.symbol)
    page = view[args.start - 1:args.start - 1 + args.limit]
    return {"path": str(path), "total_lines": len(view), "lines": [_clip(line, 320) for line in page]}


def _symbols(path, text, lines, symbol):
    symbols = _outline(ast.parse(text, filename=str(path)).body)
    if not symbol:
        return [f"{lo}-{hi} {name}" for name, lo, hi in symbols]
    matches = [(lo, hi) for name, lo, hi in symbols if name == symbol]
    if len(matches) != 1:
        raise ValueError(f"{len(matches)} definitions of {symbol!r}, use the outline and --lines")
    lo, hi = matches[0]
    return [f"{i} {lines[i-1]}" for i in range(lo, hi + 1)]


def _changes(columns, rows) -> dict:
    """Compare only consecutive observations of the same identity, before display clipping."""
    fields = [k for k in columns if k not in {"entity", "observed_at", "version"}]
    if not {"entity", "observed_at"}.issubset(columns) or not fields:
        raise ValueError("select entity, observed_at and at least one field to compare")
    previous = {}
    changed, alone = Counter(), Counter()
    versions = set()
    examples = []
    unchanged = splits = returned = transitions = 0
    for values in rows:
        # PostgreSQL treats two numeric NaNs as equal.
        row = {k: "NaN" if isinstance(v, (float, Decimal)) and math.isnan(v) else v for k, v in zip(columns, values)}
        key, at = row["entity"], row["observed_at"]
        if key is None or at is None:
            raise ValueError("entity and observed_at must be non-null")
        last = previous.get(key)
        previous[key] = row
        if last is not None:
            if at <= last["observed_at"]:
                raise ValueError("observed_at must strictly increase per entity, check ordering and joins")
            delta = [k for k in fields if row[k] != last[k]]
            changed.update(delta)
            unchanged += not delta
            if len(delta) == 1:
                alone.update(delta)
            version_changed = row.get("version") != last.get("version")
            if version_changed:
                transitions += 1
                splits += not delta
                returned += (key, row["version"]) in versions
            if len(examples) < 3 and (delta or version_changed):
                example = {"entity": _clip(key), "from": str(last["observed_at"]), "to": str(at), "changed": delta}
                if delta:
                    example["sample"] = {k: [_display(last[k]), _display(row[k])] for k in delta[:3]}
                if version_changed:
                    example["versions"] = [_clip(last["version"]), _clip(row["version"])]
                examples.append(example)
        if "version" in row:
            if row["version"] is None:
                raise ValueError("omit version or select non-null version IDs")
            versions.add((key, row["version"]))
    pairs = len(rows) - len(previous)
    summary = {"observations": len(rows), "entities": len(previous), "pairs": pairs,
               "unchanged": unchanged, "examples": examples}
    if not pairs:
        return {**summary, "insufficient_history": True}
    summary["fields"] = {k: {"changed": changed[k], "only": alone[k]} for k in fields}
    if "version" in columns:
        summary["versions"] = {"distinct_per_entity_total": len(versions), "transitions": transitions,
                               "returns_to_prior": returned, "changed_with_equal_fields": splits}
    return summary


def _query(args) -> dict:
    import psycopg
    from psycopg.types.json import set_json_loads

    maximum = 32 if args.command == "sample" else 10_000
    if not 1 <= args.limit <= maximum:
        raise ValueError(f"limit must be in 1..{maximum}")
    with psycopg.connect(os.environ["DATABASE_URL"], application_name="authoring-evidence") as connection:
        connection.read_only = True
        # Preserve JSON true vs 1 and JSON null vs SQL NULL.
        set_json_loads(lambda raw: bytes(raw).decode(), connection)
        connection.execute("SET LOCAL statement_timeout = '10s'")
        with connection.cursor(name="evidence") as cursor:
            cursor.execute(args.sql)
            columns = [field.name for field in cursor.description]
            rows = cursor.fetchmany(args.limit + 1)
    if len(set(columns)) != len(columns):
        raise ValueError("give each selected column a unique alias")
    more = len(rows) > args.limit
    if more:
        rows.pop()
    if args.command == "changes":
        return {"has_more": more, **_changes(columns, rows)}
    return {"columns": columns, "has_more": more, "rows": [[_display(v) for v in row] for row in rows]}


def inspect_evidence(args) -> dict:
    return {"status": "ok", **(_source(args) if args.command == "source" else _query(args))}
