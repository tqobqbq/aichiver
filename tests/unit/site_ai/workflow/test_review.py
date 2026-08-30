from __future__ import annotations

from aichiver.site_ai.workflow.state import (
    ACTION_ACCEPT,
    ACTION_MODIFY,
    ACTION_REJECT,
    OP_CHANGE,
    OP_CREATE,
    OP_DELETE,
    OP_REPAIR,
    OP_REUSE,
    OP_SELECT,
    STATE_ACTIVATION_FAILED,
    STATE_AWAITING_REVIEW,
    allowed_review_actions,
)


def test_review_actions_are_whitelisted_by_operation() -> None:
    commit_oid = "opaque-commit"
    expected = frozenset({ACTION_ACCEPT, ACTION_MODIFY, ACTION_REJECT})

    for operation in (OP_CREATE, OP_REUSE, OP_CHANGE, OP_REPAIR):
        assert (
            allowed_review_actions(
                operation,
                STATE_AWAITING_REVIEW,
                commit_oid,
            )
            == expected
        )
    for operation in (OP_SELECT, OP_DELETE, "corrupt"):
        assert not allowed_review_actions(
            operation,
            STATE_AWAITING_REVIEW,
            commit_oid,
        )
    assert allowed_review_actions(
        OP_REPAIR,
        STATE_ACTIVATION_FAILED,
        None,
    ) == frozenset({ACTION_MODIFY})
    assert not allowed_review_actions(
        OP_CREATE,
        STATE_ACTIVATION_FAILED,
        None,
    )
