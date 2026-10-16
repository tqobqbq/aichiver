from unittest.mock import MagicMock

import pytest
from sqlalchemy.engine import Connection

from aichiver.infra.database_maintenance import migration_bootstrap_lock


def _connection() -> MagicMock:
    connection = MagicMock(spec=Connection)
    connection.in_transaction.return_value = False
    connection.invalidated = False
    connection.scalar.return_value = True
    return connection


def test_interrupted_lock_acquisition_discards_the_connection() -> None:
    connection = _connection()
    failure = ConnectionError("lock acknowledgement lost")
    connection.commit.side_effect = failure

    with pytest.raises(ConnectionError) as caught:
        with migration_bootstrap_lock(connection):
            pytest.fail("bootstrap must not run after uncertain lock acquisition")

    assert caught.value is failure
    connection.invalidate.assert_called_once_with()


def test_lost_unlock_discards_connection_instead_of_returning_it_to_the_pool() -> None:
    connection = _connection()
    connection.scalar.side_effect = OSError("unlock reply lost")

    with pytest.raises(OSError, match="unlock reply lost"):
        with migration_bootstrap_lock(connection):
            pass

    connection.invalidate.assert_called_once_with()


def test_cleanup_failure_preserves_the_original_operation_error() -> None:
    connection = _connection()
    connection.scalar.side_effect = OSError("unlock reply lost")
    failure = ValueError("bootstrap failed")

    with pytest.raises(ValueError) as caught:
        with migration_bootstrap_lock(connection):
            raise failure

    assert caught.value is failure
    assert failure.__notes__ == [
        "migration/bootstrap lock cleanup also failed: OSError"
    ]
    connection.invalidate.assert_called_once_with()
