from __future__ import annotations

import ast

FORBIDDEN_NAMES = {"eval", "exec", "open", "compile", "__import__"}
FORBIDDEN_IMPORTS = {"os", "subprocess", "socket", "pathlib", "requests", "httpx"}


def validate_extractor_source(source: str) -> list[str]:
    tree = ast.parse(source)
    errors: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".", 1)[0] in FORBIDDEN_IMPORTS:
                    errors.append(f"Forbidden import: {alias.name}")
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".", 1)[0] in FORBIDDEN_IMPORTS:
                errors.append(f"Forbidden import: {node.module}")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_NAMES:
            errors.append(f"Forbidden call: {node.func.id}")
    return errors
