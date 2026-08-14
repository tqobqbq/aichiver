from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import benchmark_site_ai_codex as benchmark


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts/benchmark_site_ai_codex.py"


def _write_fresh_package(root: Path) -> Path:
    root.mkdir()
    (root / "router.py").write_text(
        "from .support import VALUE\n"
        "def run(ctx, request):\n"
        "    return {'value': VALUE, 'request': dict(request)}\n",
        encoding="utf-8",
    )
    (root / "lifecycle.py").write_text(
        "LIMITS = {'validation': {}, 'runtime': {}}\n"
        "def prepare(ctx):\n"
        "    pass\n"
        "def trial(ctx):\n"
        "    pass\n",
        encoding="utf-8",
    )
    (root / "support.py").write_text("VALUE = 7\n", encoding="utf-8")
    (root / "notes.txt").write_text("arbitrary package file\n", encoding="utf-8")
    return root


def test_direct_cli_prefers_current_src_from_foreign_cwd(tmp_path: Path) -> None:
    shadow = tmp_path / "shadow"
    shadow_package = shadow / "webarchiver"
    shadow_package.mkdir(parents=True)
    (shadow_package / "__init__.py").write_text(
        'raise RuntimeError("shadow webarchiver imported")\n',
        encoding="utf-8",
    )
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    output = tmp_path / "report.json"
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(
        (str(shadow), str(REPO_ROOT / "src"))
    )

    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--preflight",
            "--compact",
            "--output",
            str(output),
        ],
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert report == json.loads(output.read_text(encoding="utf-8"))
    assert report["sections"]["source_import"] == {
        **report["sections"]["source_import"],
        "status": "ok",
        "source_root": "src",
        "module": "src/webarchiver/__init__.py",
    }


def test_prompt_fingerprint_is_the_strict_fresh_authoring_wire() -> None:
    fingerprint = benchmark.prompt_contract_fingerprint()

    assert fingerprint["status"] == "ok"
    assert fingerprint["control_actions"] == ["finish", "refuse"]
    assert fingerprint["payload_json"] == "{}"
    assert fingerprint["generation_guide_topics"] == [
        "codec",
        "content",
        "data",
        "evidence",
        "finish",
        "index",
        "knowledge",
        "lifecycle",
        "package",
        "recurrence",
        "validate",
    ]
    assert len(fingerprint["prompt_sha256"]) == 64
    assert len(fingerprint["control_schema_sha256"]) == 64


def test_static_contract_accepts_arbitrary_unpaired_files(tmp_path: Path) -> None:
    package = _write_fresh_package(tmp_path / "package")

    result = benchmark.static_contract_probe(package)

    assert result["status"] == "ok"
    assert result["python_files"] == [
        "lifecycle.py",
        "router.py",
        "support.py",
    ]
    assert result["fixed_entries"] == [
        "router.py:run(ctx, request)",
        "lifecycle.py:prepare(ctx)",
        "lifecycle.py:trial(ctx)",
    ]
    assert result["limit_overrides"] == {"validation": {}, "runtime": {}}
    assert result["effective_limits"]["validation"]["wall_seconds"] > 0
    assert result["effective_limits"]["runtime"]["result_bytes"] > 0


def test_candidate_budget_precedes_unbounded_tree_capture(tmp_path: Path) -> None:
    package = _write_fresh_package(tmp_path / "package")
    (package / "large.bin").write_bytes(b"x" * 129)

    with pytest.raises(RuntimeError, match="byte budget"):
        benchmark.candidate_tree_budget(package, max_bytes=128)


def test_default_router_smoke_uses_fixed_real_loader() -> None:
    result = benchmark.router_smoke_probe(benchmark.DEFAULT_PACKAGE_DIR)

    assert result == {
        "status": "ok",
        "package_id": 0,
        "entrypoint": "router.py:run(ctx, request)",
        "result_kind": "none",
        "result_sha256": benchmark.canonical_sha256(None),
        "boundary": "trusted_in_process_contract_loader",
        "authoritative_runtime": False,
        "limitations": ["no isolation supervisor", "no DB transaction", "no timeout"],
    }


def test_preflight_report_is_reproducible_and_honest() -> None:
    first = benchmark.run_benchmark(mode="preflight")
    second = benchmark.run_benchmark(mode="preflight")

    assert first == second
    assert first["status"] == "ready"
    assert first["model_invoked"] is False
    assert first["authoritative_runtime_exercised"] is False
    assert first["sections"]["production_wiring"]["status"] == "not_ready"
    assert first["sections"]["router_smoke"]["status"] == "ok"
    assert first["reproduction_id"] == benchmark.canonical_sha256(
        first["reproduction"]
    )


def test_run_fails_closed_before_agent_or_router(monkeypatch) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("production-not-ready run must not invoke router")

    monkeypatch.setattr(benchmark, "router_smoke_probe", forbidden)

    report = benchmark.run_benchmark(mode="run")

    assert report["status"] == "not_ready"
    assert report["model_invoked"] is False
    assert report["authoritative_runtime_exercised"] is False
    assert "router_smoke" not in report["sections"]
    assert report["sections"]["production_wiring"] == {
        "status": "not_ready",
        "reason": "production_validation_runtime_unavailable",
        "missing": [
            "ValidationSupervisor",
            "RouterSupervisor",
            "DB broker transaction factory",
            "lifecycle context factory",
        ],
        "agent_invoked": False,
        "router_invoked": False,
    }


def test_atomic_report_replaces_old_file_privately(tmp_path: Path) -> None:
    destination = tmp_path / "report.json"
    destination.write_text("old", encoding="utf-8")
    destination.chmod(0o644)
    report = {"profile": benchmark.PROFILE, "status": "ready"}

    benchmark.write_json_atomic(destination, report)

    assert json.loads(destination.read_text(encoding="utf-8")) == report
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert list(tmp_path.glob(".report.json.*.tmp")) == []


def test_main_writes_exact_not_ready_report(tmp_path: Path, capsys) -> None:
    output = tmp_path / "run.json"

    exit_code = benchmark.main(
        ["--run", "--compact", "--output", str(output)]
    )

    stdout = capsys.readouterr().out
    report = json.loads(stdout)
    assert exit_code == 2
    assert report["status"] == "not_ready"
    assert report == json.loads(output.read_text(encoding="utf-8"))
