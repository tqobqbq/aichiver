from __future__ import annotations

from tests.helpers.sdk_host import run

import json
from pathlib import Path
import sys

import pytest

from aichiver.packages.contracts import Invocation, PackageContractError
from aichiver.packages.loader import PackageLoader
from aichiver.packages.source.contracts import RuntimeSnapshot
from site_package_sdk import PeriodicResult


@pytest.fixture(autouse=True)
def isolated_package_namespace(tmp_path_factory, monkeypatch: pytest.MonkeyPatch):
    # A Cell writes bytecode to the host cache, never into package source.
    monkeypatch.setattr(sys, "pycache_prefix", str(tmp_path_factory.mktemp("pycache")))
    # Production discards the entire Cell process instead of unloading modules.
    yield
    for name in tuple(sys.modules):
        if name == "_aichiver_package" or name.startswith("_aichiver_package."):
            del sys.modules[name]


def _source(tmp_path: Path, *, router: str | None = None) -> RuntimeSnapshot:
    (tmp_path / "router.py").write_text(
        router or "def select(url, function_name, kwargs):\n    return 1\n",
        encoding="utf-8",
    )
    (tmp_path / "lifecycle.py").write_text(
        "def prepare():\n    pass\n\ndef trial():\n    pass\n",
        encoding="utf-8",
    )
    return RuntimeSnapshot(13, tmp_path, "exact-reviewed-commit")


def _frontend_call(loader: PackageLoader) -> object:
    return run(loader.invoke(Invocation(13, "frontend", "read", {})))


@pytest.mark.parametrize("expression", ["None", "PeriodicResult.completed()", "PeriodicResult.deferred('busy', retry_after_seconds=17)"])
def test_periodic_accepts_only_its_typed_result_or_no_return(tmp_path: Path, expression: str) -> None:
    snapshot = _source(tmp_path)
    (tmp_path / "periodic.py").write_text(
        f"from site_package_sdk import PeriodicResult\ndef refresh(): return {expression}\n"
    )
    result = run(PackageLoader(snapshot).invoke(Invocation(13, "periodic", "refresh", {})))
    assert result is None or type(result) is PeriodicResult


def test_periodic_rejects_a_frontier_result_before_transaction_commit(tmp_path: Path) -> None:
    snapshot = _source(tmp_path)
    (tmp_path / "periodic.py").write_text(
        "from site_package_sdk import ProcessUrlResult\n"
        "def refresh(): return ProcessUrlResult.deferred('busy', retry_after_seconds=17)\n"
    )
    with pytest.raises(PackageContractError, match="None or PeriodicResult"):
        run(PackageLoader(snapshot).invoke(Invocation(13, "periodic", "refresh", {})))


def _validate(loader: PackageLoader) -> None:
    run(loader.invoke(Invocation(13, "lifecycle", "validate", {})))


def test_relative_imported_entry_uses_the_same_module_and_singleton(
    tmp_path: Path,
) -> None:
    snapshot = _source(
        tmp_path,
        router=(
            "from . import frontend\n"
            "def select(url, function_name, kwargs):\n"
            "    return frontend.read()\n"
        ),
    )
    (tmp_path / "shared.py").write_text("imports = 0\n", encoding="utf-8")
    (tmp_path / "frontend.py").write_text(
        "from . import shared\n"
        "shared.imports += 1\n"
        "def read():\n    return shared.imports\n",
        encoding="utf-8",
    )

    loader = PackageLoader(snapshot)

    assert loader.router.frontend is sys.modules["_aichiver_package.frontend"]
    assert _frontend_call(loader) == _frontend_call(loader) == 1
    assert not tuple(tmp_path.rglob("__pycache__"))
    assert tuple(Path(sys.pycache_prefix).rglob("frontend.*.pyc"))


def test_optional_entries_import_only_when_requested(tmp_path: Path) -> None:
    snapshot = _source(tmp_path)
    (tmp_path / "frontend.py").write_text(
        "calls = 0\ndef read():\n"
        "    global calls\n    calls += 1\n    return calls\n",
        encoding="utf-8",
    )
    (tmp_path / "periodic.py").write_text("invalid Python!\n", encoding="utf-8")
    (tmp_path / "unused.py").write_text("invalid Python!\n", encoding="utf-8")

    loader = PackageLoader(snapshot)

    assert "_aichiver_package.frontend" not in sys.modules
    assert "_aichiver_package.periodic" not in sys.modules
    assert _frontend_call(loader) == 1
    assert _frontend_call(loader) == 2


def test_missing_entries_fail_only_when_used(tmp_path: Path) -> None:
    snapshot = _source(tmp_path)
    (tmp_path / "lifecycle.py").unlink()
    loader = PackageLoader(snapshot)

    assert run(loader.invoke(Invocation(13, "router", "read", {}, url="https://example.com/"))) == 1
    with pytest.raises(ModuleNotFoundError, match="frontend"):
        _frontend_call(loader)
    with pytest.raises(ModuleNotFoundError, match="lifecycle"):
        _validate(loader)


def test_router_must_define_select(tmp_path: Path) -> None:
    with pytest.raises(PackageContractError, match="router.py must define select"):
        PackageLoader(_source(tmp_path, router="def route(url):\n    return None\n"))


def test_admission_requires_exact_bools(tmp_path: Path) -> None:
    loader = PackageLoader(_source(tmp_path))

    with pytest.raises(PackageContractError, match="exact bool"):
        run(loader.invoke(Invocation(13, "admission", "can_admit_url", {"urls": ["https://example.com/"]})))


@pytest.mark.parametrize("entry", ["frontend", "periodic"])
def test_validation_imports_each_present_optional_entry(tmp_path: Path, entry: str) -> None:
    snapshot = _source(tmp_path)
    (tmp_path / f"{entry}.py").write_text(f"raise RuntimeError('{entry} import failed')\n", encoding="utf-8")
    loader = PackageLoader(snapshot)

    assert run(loader.invoke(Invocation(13, "lifecycle", "prepare", {}))) is None
    assert f"_aichiver_package.{entry}" not in sys.modules
    with pytest.raises(RuntimeError, match=f"{entry} import failed"):
        _validate(loader)


@pytest.mark.parametrize(
    "manifest",
    [
        [],
        {},
        {"name": "console"},
        {"name": 1, "static_root": "browser"},
        {"name": "console", "static_root": None},
        {"name": "../escape", "static_root": "browser"},
    ],
)
def test_frontend_manifest_requires_used_string_fields(tmp_path: Path, manifest: object) -> None:
    snapshot = _source(tmp_path)
    (tmp_path / "frontend.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(PackageContractError, match="frontend.json"):
        _validate(PackageLoader(snapshot))


def test_validation_ignores_unused_files_and_frontend_metadata(tmp_path: Path) -> None:
    snapshot = _source(tmp_path)
    (tmp_path / "unused.py").write_text("invalid Python!\n", encoding="utf-8")
    (tmp_path / "frontend.json").write_text(
        '{"name":"console","static_root":"browser","unused":true}',
        encoding="utf-8",
    )

    _validate(PackageLoader(snapshot))
