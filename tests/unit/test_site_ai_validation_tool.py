from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai.lifecycle_executor import ValidationResult
from webarchiver.site_ai.mcp_meta import SiteAiMetaTools, dispatch_meta_tool
from webarchiver.site_ai.tools import SiteAiToolContext, _validate_candidate


GLOBAL_LIMITS = {
    "validation": {"wall_seconds": 30.0, "memory_bytes": 1024},
    "runtime": {"wall_seconds": 10.0, "memory_bytes": 512},
}


def _candidate(root: Path, *, valid: bool = True) -> Path:
    root.mkdir()
    (root / "router.py").write_text(
        "def run(ctx, request):\n    return None\n",
        encoding="utf-8",
    )
    lifecycle = (
        "LIMITS = {'validation': {}, 'runtime': {}}\n\n"
        "def prepare(ctx):\n    pass\n\n"
        "def trial(ctx):\n    pass\n"
    )
    if not valid:
        lifecycle = "def prepare(:\n    pass\n"
    (root / "lifecycle.py").write_text(lifecycle, encoding="utf-8")
    return root


def _context(
    root: Path | None,
    *,
    validator=None,
    limits=GLOBAL_LIMITS,
) -> SiteAiToolContext:
    return SiteAiToolContext(
        db=object(),  # type: ignore[arg-type]
        apex_domain_id=1,
        apex_hostname="example.test",
        package_path=str(root) if root is not None else None,
        phase="build",
        candidate_knowledge_baseline={},
        global_limits=limits,
        candidate_validator=validator,
    )


def _proof(contract) -> ValidationResult:
    return ValidationResult(
        digest=contract.digest,
        effective_limits=contract.effective_limits.validation,
    )


def test_validate_candidate_binds_static_dynamic_and_stable_tree(
    tmp_path: Path,
) -> None:
    root = _candidate(tmp_path / "candidate")
    observed = []

    def validate(contract):
        observed.append(contract)
        return _proof(contract)

    result = _validate_candidate(_context(root, validator=validate), {})

    assert result == {
        "status": "ok",
        "digest": observed[0].digest,
        "issues": [],
        "issue_count": 0,
        "issues_omitted": 0,
        "validation_scope": "static_and_dynamic",
        "dynamic_validation": "complete",
    }


@pytest.mark.parametrize(
    ("root", "limits", "error", "kind"),
    [
        (None, GLOBAL_LIMITS, "validation_unavailable", "CandidateUnavailable"),
        ("candidate", None, "validation_unavailable", "LimitsUnavailable"),
    ],
)
def test_validate_candidate_fails_closed_when_configuration_is_missing(
    tmp_path: Path,
    root: str | None,
    limits,
    error: str,
    kind: str,
) -> None:
    candidate = _candidate(tmp_path / root) if root is not None else None
    result = _validate_candidate(_context(candidate, limits=limits), {})

    assert result["status"] == "error"
    assert result["error"] == error
    assert result["issues"][0]["kind"] == kind


def test_validate_candidate_defers_dynamic_validation_when_validator_is_absent(
    tmp_path: Path,
) -> None:
    root = _candidate(tmp_path / "candidate")

    result = _validate_candidate(_context(root), {})

    assert result["status"] == "ok"
    assert result["digest"]
    assert result["validation_scope"] == "static"
    assert result["dynamic_validation"] == "deferred_to_frozen_host_pass"


def test_validate_candidate_rejects_nonempty_arguments_before_validation(
    tmp_path: Path,
) -> None:
    called = False

    def validate(contract):
        nonlocal called
        called = True
        return _proof(contract)

    root = _candidate(tmp_path / "candidate")
    result = _validate_candidate(
        _context(root, validator=validate),
        {"manifest": {}},
    )

    assert result["error"] == "invalid_tool_arguments"
    assert called is False


def test_validate_candidate_stops_after_static_failure(tmp_path: Path) -> None:
    called = False

    def validate(contract):
        nonlocal called
        called = True
        return _proof(contract)

    root = _candidate(tmp_path / "candidate", valid=False)
    result = _validate_candidate(_context(root, validator=validate), {})

    assert result["error"] == "validation_failed"
    assert result["issues"][0]["stage"] == "static"
    assert called is False


def test_validate_candidate_reports_missing_module_as_repairable_static_issue(
    tmp_path: Path,
) -> None:
    called = False

    def validate(_contract):
        nonlocal called
        called = True
        raise AssertionError("dynamic validator must stay closed")

    root = _candidate(tmp_path / "candidate")
    lifecycle = root / "lifecycle.py"
    lifecycle.write_text(
        "from .missing_support import VALUE\n"
        + lifecycle.read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    result = _validate_candidate(_context(root, validator=validate), {})

    assert result["status"] == "error"
    assert result["error"] == "validation_failed"
    assert result["issues"][0]["stage"] == "static"
    assert result["issues"][0]["kind"] == "MissingCandidateModule"
    assert ".missing_support" in result["issues"][0]["message"]
    assert called is False


@pytest.mark.parametrize("proof_kind", ["object", "digest", "limits"])
def test_validate_candidate_rejects_invalid_dynamic_proof(
    tmp_path: Path,
    proof_kind: str,
) -> None:
    root = _candidate(tmp_path / "candidate")

    def validate(contract):
        if proof_kind == "object":
            return object()
        if proof_kind == "digest":
            return ValidationResult(
                digest="0" * 64,
                effective_limits=contract.effective_limits.validation,
            )
        return ValidationResult(
            digest=contract.digest,
            effective_limits={"wall_seconds": 999},
        )

    result = _validate_candidate(_context(root, validator=validate), {})

    assert result["status"] == "error"
    assert result["error"] == "validation_unavailable"
    assert result["issues"][0]["stage"] == "dynamic"


def test_validate_candidate_rejects_tree_changed_during_dynamic_pass(
    tmp_path: Path,
) -> None:
    root = _candidate(tmp_path / "candidate")

    def validate(contract):
        (root / "new.py").write_text("VALUE = 1\n", encoding="utf-8")
        return _proof(contract)

    result = _validate_candidate(_context(root, validator=validate), {})

    assert result["error"] == "validation_failed"
    assert result["issues"][0]["stage"] == "stability"


def test_validate_candidate_scrubs_dynamic_failure_details(tmp_path: Path) -> None:
    root = _candidate(tmp_path / "candidate")

    def validate(_contract):
        raise RuntimeError(
            "postgresql://user:secret@internal.example/db at /srv/private/candidate"
        )

    result = _validate_candidate(_context(root, validator=validate), {})
    rendered = repr(result)

    assert result["error"] == "validation_failed"
    assert "secret" not in rendered
    assert "/srv/private" not in rendered


def test_mcp_exposes_only_empty_validate_candidate_schema() -> None:
    meta = SiteAiMetaTools(
        SimpleNamespace(phase="build", candidate_knowledge_baseline={})
    )
    definitions = {
        definition["name"]: definition
        for definition in meta.mcp_tool_definitions()
    }

    assert definitions["validate_candidate"]["inputSchema"] == {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
        "required": [],
    }
    assert "validate_draft" not in definitions
    assert "execute_live_check" not in definitions
    assert "execute_plan_check" not in definitions


def test_mcp_rejects_validate_candidate_arguments_before_dispatch(
    tmp_path: Path,
) -> None:
    called = False

    def validate(contract):
        nonlocal called
        called = True
        return _proof(contract)

    meta = SiteAiMetaTools(
        _context(_candidate(tmp_path / "candidate"), validator=validate)
    )
    result = dispatch_meta_tool(
        meta,
        "validate_candidate",
        {"artifacts": "must-not-be-echoed"},
    )

    assert result["error"] == "invalid_tool_arguments"
    assert result["allowed_properties"] == []
    assert "must-not-be-echoed" not in repr(result)
    assert called is False
