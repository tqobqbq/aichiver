from aichiver.site_ai.runtime.recovery import (
    FrontendActionRecoveryAction,
    RenderRecoveryAction,
    classify_frontend_action_recovery,
    classify_render_recovery,
)


def test_nonreplayable_operations_have_explicit_recovery_results() -> None:
    assert classify_render_recovery() is RenderRecoveryAction.FAIL_REQUEST_NO_RETRY
    assert (
        classify_frontend_action_recovery()
        is FrontendActionRecoveryAction.INDETERMINATE_NO_RETRY
    )
