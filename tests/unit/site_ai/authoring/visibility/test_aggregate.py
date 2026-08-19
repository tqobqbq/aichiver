from __future__ import annotations

from tests.unit.site_ai.authoring.visibility.audit_contract import (
    assert_audit_count_conservation,
)

from aichiver.site_ai.authoring.visibility.aggregate import (
    merge_model_visibility_audits,
)
from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_model_authored_source_value,
    audit_model_visible_value,
)



def test_model_visibility_diagnostics_merge_without_losing_counts_or_classes() -> None:
    exact = "opaque-exact-host-secret-4d6c9a"
    merged = merge_model_visibility_audits(
        audit_model_visible_model_authored_source_value("token = next_cursor"),
        audit_model_visible_value("token=live_page_value"),
        audit_model_visible_model_authored_source_value(
            exact,
            forbidden_values={
                "credential_or_connection_string": (exact,),
            },
        ),
    )

    assert merged["passed"] is False
    assert merged["source_class_counts"] == {
        "model_authored_source": 2,
        "strict": 1,
    }
    assert exact not in repr(merged)
    assert_audit_count_conservation(merged)
