from __future__ import annotations

import importlib

import pytest

from tests.contract.import_graph import source_modules


# ``aichiver.app`` builds deployment Settings at import time, so it needs a
# configured environment rather than an intact import graph.
_SETTINGS_BOUND_MODULES = frozenset({"aichiver.app"})


def _importable_module_names() -> tuple[str, ...]:
    return tuple(
        sorted(
            name
            for name in source_modules()
            if name and name not in _SETTINGS_BOUND_MODULES
        )
    )


@pytest.mark.parametrize("module_name", _importable_module_names())
def test_every_source_module_imports(module_name: str) -> None:
    """Deleting a symbol must not leave another module importing it."""

    try:
        importlib.import_module(module_name)
    except ImportError as exc:  # ModuleNotFoundError is an ImportError subclass.
        pytest.fail(f"{module_name} has a broken import: {exc}")
