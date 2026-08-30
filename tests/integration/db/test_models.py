import pytest

import sqlalchemy as sa

from sqlalchemy.exc import IntegrityError

from aichiver.db.enums import LlmOperation, LlmState

from aichiver.db.models import Base


@pytest.mark.parametrize(
    ("package_id", "is_active", "current_commit_oid"),
    (
        (0, True, "forbidden-default-commit"),
        (1, True, None),
        (1, False, ""),
    ),
)
def test_postgres_enforces_the_package_current_commit_shape(
    postgres_session_factory,
    package_id: int,
    is_active: bool,
    current_commit_oid: str | None,
) -> None:
    table = Base.metadata.tables["site_ai_packages"]

    with pytest.raises(
        IntegrityError,
        match="ck_site_ai_packages_current_commit",
    ):
        with postgres_session_factory.begin() as db:
            db.execute(
                sa.insert(table).values(
                    id=package_id,
                    is_active=is_active,
                    current_commit_oid=current_commit_oid,
                )
            )


def test_postgres_enforces_the_llm_activation_journal_shape(
    postgres_session_factory,
) -> None:
    table = Base.metadata.tables["llm_jobs"]
    activation_states = {LlmState.PUBLISHING, LlmState.ACTIVATED}
    candidate_states = {
        LlmState.VALIDATING,
        LlmState.AWAITING_REVIEW,
        LlmState.PUBLISHING,
        LlmState.ACTIVATED,
        LlmState.REJECTING,
    }

    with postgres_session_factory.begin() as db:
        for state in LlmState:
            db.execute(
                sa.insert(table).values(
                    operation=LlmOperation.CREATE,
                    state=state,
                    candidate_commit_oid=(
                        "opaque-commit" if state in candidate_states else None
                    ),
                    activation_expected_current_package_id=(
                        0 if state in activation_states else None
                    ),
                )
            )

    for state in LlmState:
        with pytest.raises(
            IntegrityError,
            match="ck_llm_jobs_activation_journal_shape",
        ):
            with postgres_session_factory.begin() as db:
                db.execute(
                    sa.insert(table).values(
                        operation=LlmOperation.CREATE,
                        state=state,
                        candidate_commit_oid=(
                            "opaque-commit" if state in candidate_states else None
                        ),
                        activation_expected_current_package_id=(
                            None if state in activation_states else 0
                        ),
                    )
                )


@pytest.mark.parametrize(
    ("operation", "unexpected_commit_oid"),
    (
        (LlmOperation.CREATE, "unexpected-predecessor"),
        (LlmOperation.REUSE, None),
        (LlmOperation.CHANGE, None),
        (LlmOperation.REPAIR, None),
    ),
)
def test_postgres_enforces_the_target_commit_predecessor_shape(
    postgres_session_factory,
    operation: LlmOperation,
    unexpected_commit_oid: str | None,
) -> None:
    table = Base.metadata.tables["llm_jobs"]

    with pytest.raises(
        IntegrityError,
        match="ck_llm_jobs_activation_journal_shape",
    ):
        with postgres_session_factory.begin() as db:
            db.execute(
                sa.insert(table).values(
                    operation=operation,
                    state=LlmState.PUBLISHING,
                    candidate_commit_oid="candidate-commit",
                    activation_expected_current_package_id=0,
                    activation_expected_current_commit_oid=unexpected_commit_oid,
                )
            )
