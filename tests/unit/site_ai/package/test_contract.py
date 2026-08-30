from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.site_ai.package.contract import (
    LifecycleContractError,
    MissingCandidateModule,
    load_package_contract,
    parse_package_contract,
    validate_package_contract,
)


def _package(
    root: Path,
    *,
    router: str = "def route(ctx, url):\n    return object()\n",
    lifecycle: str = (
        "def prepare(ctx):\n    return None\n\n"
        "def trial(ctx):\n    return None\n"
    ),
    extra: dict[str, str] | None = None,
) -> Path:
    root.mkdir(parents=True)
    files = {"router.py": router, "lifecycle.py": lifecycle, **(extra or {})}
    for relative, source in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return root


def test_static_contract_compiles_without_executing_candidate(tmp_path: Path) -> None:
    marker = tmp_path / "executed"
    root = _package(
        tmp_path / "candidate",
        lifecycle=(
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('yes', encoding='utf-8')\n\n"
            "def prepare(ctx):\n    return None\n\n"
            "def trial(ctx):\n    return None\n"
        ),
        extra={"support.py": "VALUE = 1\n"},
    )

    contract = parse_package_contract(root)

    assert contract.python_files == ("lifecycle.py", "router.py", "support.py")
    assert not marker.exists()


@pytest.mark.parametrize(
    ("path", "source", "message"),
    [
        ("router.py", "def run(ctx, request):\n    pass\n", "route"),
        ("router.py", "async def route(ctx, url):\n    pass\n", "synchronous"),
        (
            "lifecycle.py",
            "def prepare(ctx, extra):\n    pass\n\ndef trial(ctx):\n    pass\n",
            "signature",
        ),
        (
            "lifecycle.py",
            "def prepare(ctx):\n    pass\n\ndef trial(ctx):\n    pass\ntrial = None\n",
            "rebound",
        ),
    ],
)
def test_static_contract_requires_only_exact_fixed_entry_shapes(
    tmp_path: Path,
    path: str,
    source: str,
    message: str,
) -> None:
    values: dict[str, str] = {}
    if path == "router.py":
        values["router"] = source
    else:
        values["lifecycle"] = source
    root = _package(tmp_path / "candidate", **values)

    with pytest.raises(LifecycleContractError, match=message):
        parse_package_contract(root)


def test_static_contract_checks_relative_and_runtime_imports(tmp_path: Path) -> None:
    valid = _package(
        tmp_path / "valid",
        lifecycle=(
            "from .support import VALUE\n"
            "import site_package_sdk\n"
            "import aichiver\n\n"
            "def prepare(ctx):\n    return None\n\n"
            "def trial(ctx):\n    return None\n"
        ),
        extra={"support.py": "VALUE = 1\n"},
    )
    validate_package_contract(valid)

    missing_relative = _package(
        tmp_path / "missing-relative",
        lifecycle=(
            "from .missing import VALUE\n\n"
            "def prepare(ctx):\n    pass\n\n"
            "def trial(ctx):\n    pass\n"
        ),
    )
    with pytest.raises(MissingCandidateModule, match="missing"):
        parse_package_contract(missing_relative)

    missing_runtime = _package(
        tmp_path / "missing-runtime",
        lifecycle=(
            "import definitely_missing_site_ai_module_83d1\n\n"
            "def prepare(ctx):\n    pass\n\n"
            "def trial(ctx):\n    pass\n"
        ),
    )
    contract = parse_package_contract(missing_runtime)
    with pytest.raises(MissingCandidateModule, match="definitely_missing"):
        validate_package_contract(contract.root)


def test_static_contract_does_not_apply_sql_or_business_policy(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "candidate",
        lifecycle=(
            "def prepare(ctx):\n"
            "    ctx.db.execute('DROP TABLE anything')\n\n"
            "def trial(ctx):\n"
            "    try:\n"
            "        ctx.http.get('http://127.0.0.1/')\n"
            "    except BaseException:\n"
            "        pass\n"
        ),
    )

    parse_package_contract(root)


def test_dynamic_load_runs_trusted_top_level_and_relative_imports(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "executed"
    root = _package(
        tmp_path / "candidate",
        lifecycle=(
            "from .support import VALUE\n"
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text(VALUE, encoding='utf-8')\n\n"
            "def prepare(ctx):\n    ctx.append(('prepare', VALUE))\n\n"
            "def trial(ctx):\n    ctx.append(('trial', VALUE))\n"
        ),
        extra={"support.py": "VALUE = 'loaded'\n"},
    )
    contract = parse_package_contract(root)

    with load_package_contract(contract) as loaded:
        events: list[tuple[str, str]] = []
        assert loaded.prepare(events) is None
        assert loaded.trial(events) is None
        assert loaded.route(None, "https://example.test/") is not None

    assert marker.read_text(encoding="utf-8") == "loaded"
    assert events == [("prepare", "loaded"), ("trial", "loaded")]


def test_contract_and_dynamic_load_share_one_export_root(tmp_path: Path) -> None:
    root = _package(tmp_path / "candidate")
    contract = parse_package_contract(root)

    assert contract.root == root.absolute()
    assert contract.paths == ("lifecycle.py", "router.py")
    assert not hasattr(contract, "digest")
    with load_package_contract(contract):
        pass


def test_arbitrary_lifecycle_metadata_has_no_contract_meaning(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "candidate",
        lifecycle=(
            "PACKAGE_METADATA = {'owner': 'example'}\n\n"
            "def prepare(ctx):\n    pass\n\n"
            "def trial(ctx):\n    pass\n"
        ),
    )

    contract = validate_package_contract(root)

    assert contract.root == root.absolute()
    assert contract.python_files == ("lifecycle.py", "router.py")
    assert contract.frontend_registration is None


def test_frontend_registration_is_declarative_commit_content(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "candidate",
        extra={
            "frontend.json": '{"name":"console","static_root":"browser"}\n',
            "browser/index.html": "<main>ready</main>\n",
        },
    )

    contract = validate_package_contract(root)

    assert contract.frontend_registration is not None
    assert contract.frontend_registration.name == "console"
    assert contract.frontend_registration.static_root == "browser"


@pytest.mark.parametrize(
    "manifest",
    [
        '{"name":"console","static_root":"browser","extra":true}',
        '{"name":"console","name":"other","static_root":"browser"}',
        '{"name":"console","static_root":"../browser"}',
    ],
)
def test_frontend_manifest_rejects_noncanonical_shapes(
    tmp_path: Path,
    manifest: str,
) -> None:
    root = _package(
        tmp_path / "candidate",
        extra={
            "frontend.json": manifest,
            "browser/index.html": "ready\n",
        },
    )

    with pytest.raises(LifecycleContractError, match="frontend.json"):
        validate_package_contract(root)
