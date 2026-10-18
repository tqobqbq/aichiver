from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = ROOT / "src"


@dataclass(frozen=True, slots=True)
class SourceModule:
    name: str
    path: Path
    is_package: bool


def source_modules() -> dict[str, SourceModule]:
    modules: dict[str, SourceModule] = {}
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        parts = list(path.relative_to(SOURCE_ROOT).with_suffix("").parts)
        is_package = parts[-1] == "__init__"
        if is_package:
            parts.pop()
        name = ".".join(parts)
        modules[name] = SourceModule(name=name, path=path, is_package=is_package)
    return modules


def import_edges(
    modules: dict[str, SourceModule] | None = None,
) -> dict[str, frozenset[str]]:
    known = modules or source_modules()
    return {
        name: frozenset(_module_imports(module, known))
        for name, module in known.items()
    }


def _module_imports(
    module: SourceModule,
    known: dict[str, SourceModule],
) -> set[str]:
    tree = ast.parse(
        module.path.read_text(encoding="utf-8"),
        filename=str(module.path),
    )
    package = module.name if module.is_package else module.name.rpartition(".")[0]
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        candidates: list[str] = []
        if isinstance(node, ast.Import):
            candidates.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _import_from_base(node, package)
            if base:
                candidates.append(base)
                candidates.extend(
                    f"{base}.{alias.name}"
                    for alias in node.names
                    if alias.name != "*"
                )
        for candidate in candidates:
            target = _nearest_module(candidate, known)
            if target is not None and target != module.name:
                imported_modules.add(target)
    return imported_modules


def _import_from_base(node: ast.ImportFrom, package: str) -> str:
    if node.level == 0:
        return node.module or ""
    package_parts = package.split(".") if package else []
    keep = max(0, len(package_parts) - (node.level - 1))
    parts = package_parts[:keep]
    if node.module:
        parts.append(node.module)
    return ".".join(parts)


def _nearest_module(
    imported: str,
    known: dict[str, SourceModule],
) -> str | None:
    candidate = imported
    while candidate:
        if candidate in known:
            return candidate
        candidate = candidate.rpartition(".")[0]
    return None
