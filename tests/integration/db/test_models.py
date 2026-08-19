import pytest

import sqlalchemy as sa

from sqlalchemy.exc import IntegrityError

from aichiver.db.enums import LlmOperation, LlmState

from aichiver.db.models import Base


def test_postgres_enforces_the_llm_activation_journal_shape(
    postgres_session_factory,
) -> None:
    table = Base.metadata.tables["llm_jobs"]
    activation_states = {LlmState.PUBLISHING, LlmState.ACTIVATED}

    with postgres_session_factory.begin() as db:
        for state in LlmState:
            db.execute(
                sa.insert(table).values(
                    operation=LlmOperation.CREATE,
                    state=state,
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
                        activation_expected_current_package_id=(
                            None if state in activation_states else 0
                        ),
                    )
                )
