from __future__ import annotations

from tests.unit.site_ai.authoring.tools.broker.support import (
    AUTHORING_CLOSURE_AUDIT_PROFILE,
    AuthoringToolBroker,
    AuthoringToolBrokerError,
    Event,
    Path,
    ThreadPoolExecutor,
    VALIDATION_REVISION_CAPABILITY_PROFILE,
    _payload,
    _request,
    _stage_test_broker,
    audit_module,
    budget_module,
    forward_request_from_env,
    json,
    project_sealed_authoring_audit,
    pytest,
    sha256,
    tool_live_fetch,
)
def test_broker_audit_distinguishes_patch_recovery_reasons_without_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
    )
    source = (package / "router.py").read_bytes()
    digest = sha256(source).hexdigest()
    private_path = "/outside/private-candidate.py"
    private_old = "PRIVATE_OLD_SOURCE_SENTINEL"
    private_new = "PRIVATE_NEW_SOURCE_SENTINEL"

    with pytest.raises(AuthoringToolBrokerError, match="audit is unavailable"):
        broker.audit_snapshot()
    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        invalid = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "private_path": private_path,
                        "private_old": private_old,
                        "private_new": private_new,
                    },
                    1,
                )
            )
        )
        assert invalid["error"] == "invalid_tool_arguments"
        digest_conflict = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": "0" * 64,
                                "replacements": [
                                    {"old": private_old, "new": private_new}
                                ],
                            }
                        ]
                    },
                    2,
                )
            )
        )
        assert digest_conflict["reason_code"] == "digest_mismatch"
        cardinality_conflict = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": digest,
                                "replacements": [
                                    {"old": private_old, "new": private_new}
                                ],
                            }
                        ]
                    },
                    3,
                )
            )
        )
        assert cardinality_conflict["reason_code"] == "replacement_cardinality_mismatch"
        assert cardinality_conflict["replacement_index"] == 0
        assert cardinality_conflict["match_count"] == 0
        assert "read_draft_files line or Python-symbol context" in str(
            cardinality_conflict["recovery"]
        )
        assert "do not retry the unchanged call" in str(
            cardinality_conflict["recovery"]
        )
        noop = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": digest,
                                "replacements": [
                                    {"old": private_old, "new": private_old}
                                ],
                            }
                        ]
                    },
                    4,
                )
            )
        )
        assert noop["error"] == "invalid_tool_arguments"
        assert "$.files[0].replacements[0]" in str(noop["message"])
        assert noop["recovery"] == (
            "Remove this no-op replacement; do not retry it unchanged."
        )
        live_audit = broker.audit_snapshot()
        assert live_audit["state"] == "active"

    audit = broker.audit_snapshot()
    assert audit["state"] == "sealed"
    assert audit["events"] == [
        {
            "sequence": 1,
            "tool_name": "patch_draft_files",
            "operation": "generic",
            "failed": True,
            "reason_code": "invalid_tool_arguments",
        },
        {
            "sequence": 2,
            "tool_name": "patch_draft_files",
            "operation": "generic",
            "failed": True,
            "reason_code": "digest_mismatch",
        },
        {
            "sequence": 3,
            "tool_name": "patch_draft_files",
            "operation": "generic",
            "failed": True,
            "reason_code": "replacement_cardinality_mismatch",
        },
        {
            "sequence": 4,
            "tool_name": "patch_draft_files",
            "operation": "generic",
            "failed": True,
            "reason_code": "invalid_tool_arguments",
        },
    ]
    model_responses = json.dumps(
        {"cardinality": cardinality_conflict, "noop": noop},
        ensure_ascii=False,
        sort_keys=True,
    )
    for forbidden in (private_path, private_old, private_new, str(package.resolve())):
        assert forbidden not in model_responses
    rendered = json.dumps(audit, ensure_ascii=False, sort_keys=True)
    for forbidden in (
        private_path,
        private_old,
        private_new,
        str(package.resolve()),
        source.decode("utf-8"),
    ):
        assert forbidden not in rendered


@pytest.mark.parametrize(
    ("stage", "reason_code"),
    [
        ("draft_required", "authoring_stage_draft_required"),
        ("progress_required", "authoring_stage_progress_required"),
        (
            "broad_discovery_closed",
            "authoring_stage_broad_discovery_closed",
        ),
        ("finish_required", "authoring_stage_finish_required"),
        ("validation_required", "authoring_stage_validation_required"),
        ("repair_required", "authoring_stage_repair_required"),
        (
            "revalidation_required",
            "authoring_stage_revalidation_required",
        ),
        ("terminal_required", "authoring_stage_terminal_required"),
    ],
)
def test_stage_responses_have_distinct_value_free_audit_reasons(
    stage: str,
    reason_code: str,
) -> None:
    response = budget_module._tool_stage_budget_response(
        {"id": 1},
        reason=stage,
    )
    assert audit_module._tool_response_audit_reason(response) == reason_code


def test_non_validation_terminal_feedback_does_not_claim_validation() -> None:
    response = budget_module._tool_stage_budget_response(
        {"id": 1},
        reason="terminal_required",
    )
    payload = _payload(response)

    assert "passed static validation" not in payload["message"]
    assert "sealed candidate" not in payload["message"]
