from __future__ import annotations

from aichiver.site_ai.authoring.generation.validation import ValidationResult
from aichiver.site_ai.authoring.tools.context import SiteAiToolContext
from aichiver.site_ai.authoring.tools.error_projection import scrub_model_error_message
from aichiver.site_ai.package.contract import (
    PackageContract,
    validate_package_contract,
)
from aichiver.site_ai.package.tree import PackageTree, SITE_AI_CANDIDATE_TREE_LIMITS
from aichiver.site_ai.runtime.protocol.failure_kinds import exception_error_kind

_CANDIDATE_ISSUE_LIMIT = 12
_CANDIDATE_EXCEPTION_SCAN_LIMIT = 64


def validate_candidate(
    context: SiteAiToolContext,
    arguments: dict[str, object],
) -> dict[str, object]:
    """Validate the exact active candidate through the host-owned executor."""

    if arguments:
        return _candidate_validation_error(
            "invalid_tool_arguments",
            issues=[
                _candidate_issue(
                    stage="request",
                    kind="UnexpectedArguments",
                    message="validate_candidate accepts exactly an empty object",
                )
            ],
        )

    root = str(context.package_path or "").strip()
    if not root:
        return _candidate_validation_error(
            "validation_unavailable",
            issues=[
                _candidate_issue(
                    stage="configuration",
                    kind="CandidateUnavailable",
                    message="the active candidate directory is unavailable",
                )
            ],
        )

    try:
        tree = PackageTree.capture(root, limits=SITE_AI_CANDIDATE_TREE_LIMITS)
    except Exception as exc:
        return _candidate_validation_error(
            "validation_failed",
            issues=_candidate_exception_issues(exc, stage="capture"),
        )
    digest = tree.digest

    try:
        contract = validate_package_contract(tree)
    except Exception as exc:
        return _candidate_validation_error(
            "validation_failed",
            digest=digest,
            issues=_candidate_exception_issues(exc, stage="static"),
        )

    validator = context.candidate_validator
    validation_scope = "static"
    if validator is not None:
        try:
            proof = validator(contract)
        except Exception as exc:
            return _candidate_validation_error(
                "validation_failed",
                digest=digest,
                issues=_candidate_exception_issues(exc, stage="dynamic"),
            )

        proof_error = _candidate_proof_error(contract, proof)
        if proof_error is not None:
            return _candidate_validation_error(
                "validation_unavailable",
                digest=digest,
                issues=[proof_error],
            )
        validation_scope = "static_and_dynamic"

    try:
        PackageTree.capture(
            root,
            limits=SITE_AI_CANDIDATE_TREE_LIMITS,
        ).require_digest(digest)
    except Exception as exc:
        return _candidate_validation_error(
            "validation_failed",
            digest=digest,
            issues=_candidate_exception_issues(exc, stage="stability"),
        )

    return {
        "status": "ok",
        "digest": digest,
        "issues": [],
        "issue_count": 0,
        "issues_omitted": 0,
        "validation_scope": validation_scope,
        "dynamic_validation": (
            "complete" if validator is not None else "deferred_to_frozen_host_pass"
        ),
    }


def _candidate_proof_error(
    contract: PackageContract,
    proof: object,
) -> dict[str, object] | None:
    if not isinstance(proof, ValidationResult):
        return _candidate_issue(
            stage="dynamic",
            kind="InvalidValidationProof",
            message="the candidate validator returned an invalid proof",
        )
    if proof.digest != contract.digest:
        return _candidate_issue(
            stage="dynamic",
            kind="ValidationDigestMismatch",
            message="the candidate validator proved a different package digest",
        )
    return None


def _candidate_validation_error(
    error: str,
    *,
    issues: list[dict[str, object]],
    digest: str | None = None,
) -> dict[str, object]:
    bounded = issues[:_CANDIDATE_ISSUE_LIMIT]
    payload: dict[str, object] = {
        "status": "error",
        "error": error,
        "issues": bounded,
        "issue_count": len(issues),
        "issues_omitted": max(0, len(issues) - len(bounded)),
    }
    if digest is not None:
        payload["digest"] = digest
    return payload


def _candidate_exception_issues(
    exc: Exception,
    *,
    stage: str,
) -> list[dict[str, object]]:
    pending: list[BaseException] = [exc]
    issues: list[dict[str, object]] = []
    scanned = 0
    while pending and scanned < _CANDIDATE_EXCEPTION_SCAN_LIMIT:
        current = pending.pop()
        scanned += 1
        if isinstance(current, BaseExceptionGroup):
            pending.extend(reversed(current.exceptions))
            continue
        category = (
            exception_error_kind(current)
            if isinstance(current, Exception)
            else "internal_error"
        )
        issues.append(
            _candidate_issue(
                stage=stage,
                kind=type(current).__name__,
                category=category,
                message=current,
            )
        )
    if not issues:
        issues.append(
            _candidate_issue(
                stage=stage,
                kind=type(exc).__name__,
                category=exception_error_kind(exc),
                message=exc,
            )
        )
    return issues


def _candidate_issue(
    *,
    stage: str,
    kind: str,
    message: object,
    category: str | None = None,
) -> dict[str, object]:
    issue: dict[str, object] = {
        "stage": str(stage)[:32],
        "kind": str(kind)[:100],
        "message": scrub_model_error_message(message),
    }
    if category:
        issue["category"] = str(category)[:100]
    return issue


__all__ = ["validate_candidate"]
