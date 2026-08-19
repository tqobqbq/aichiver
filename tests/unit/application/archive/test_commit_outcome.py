from __future__ import annotations

from types import SimpleNamespace

from unittest.mock import MagicMock

import pytest

from sqlalchemy.orm import Session

from aichiver.application.archive.service import (
    ArchiveCommitOutcomeUnknown,
    ArchiveService,
)

from aichiver.capture.persistence import (
    CaptureInsertResult,
    CaptureWriteIntent,
    CaptureWriteReceipt,
)

from aichiver.capture_identity import pack_capture_id


def _receipt() -> CaptureWriteReceipt:
    capture_id = pack_capture_id(17, 0, 42)
    return CaptureWriteReceipt(
        CaptureInsertResult(capture_id, 17, 42, 0),
        CaptureWriteIntent(
            capture_kind="get",
            url_id=2,
            response_artifact_id=3,
            content_type_code=4,
            http_status=200,
        ),
        "https://example.com/archive",
    )


def test_commit_failure_is_indeterminate_and_retains_original_receipt() -> None:
    receipt = _receipt()
    persisted = SimpleNamespace(
        persistence_receipt=receipt,
        as_dict=lambda: {"capture_id": receipt.result.capture_id},
    )
    capture_service = MagicMock()
    capture_service.capture.return_value = persisted
    service = ArchiveService(archive_capture=capture_service)
    db = MagicMock(spec=Session)
    commit_failure = ConnectionError("commit acknowledgement was lost")
    db.commit.side_effect = commit_failure
    execution_scope = SimpleNamespace(
        assert_active=MagicMock(),
        quarantine=MagicMock(),
    )

    with pytest.raises(ArchiveCommitOutcomeUnknown) as observed:
        service.capture_url(
            db,
            "https://example.com/archive",
            execution_scope=execution_scope,
        )

    assert observed.value.receipt is receipt
    assert observed.value.__cause__ is commit_failure
    assert str(receipt.result.capture_id) in str(observed.value)
    capture_service.capture.assert_called_once()
    execution_scope.quarantine.assert_called_once_with(commit_failure)
    db.rollback.assert_called_once_with()


def test_indeterminate_cleanup_failures_do_not_replace_the_receipt() -> None:
    receipt = _receipt()
    capture_service = MagicMock()
    capture_service.capture.return_value = SimpleNamespace(
        persistence_receipt=receipt,
        as_dict=lambda: {},
    )
    service = ArchiveService(archive_capture=capture_service)
    db = MagicMock(spec=Session)
    db.commit.side_effect = ConnectionError("unknown")
    db.rollback.side_effect = RuntimeError("cleanup failed")
    execution_scope = SimpleNamespace(
        assert_active=MagicMock(),
        quarantine=MagicMock(side_effect=RuntimeError("quarantine failed")),
    )

    with pytest.raises(ArchiveCommitOutcomeUnknown) as observed:
        service.capture_url(
            db,
            "https://example.com/archive",
            execution_scope=execution_scope,
        )

    assert observed.value.receipt is receipt
    assert len(observed.value.__notes__) == 2


def test_known_commit_rejection_rolls_back_and_preserves_original_error() -> None:
    receipt = _receipt()
    capture_service = MagicMock()
    capture_service.capture.return_value = SimpleNamespace(
        persistence_receipt=receipt,
        as_dict=lambda: {},
    )
    service = ArchiveService(archive_capture=capture_service)
    db = MagicMock(spec=Session)
    rejected = ValueError("deferred constraint rejected the commit")
    db.commit.side_effect = rejected
    execution_scope = SimpleNamespace(
        assert_active=MagicMock(),
        quarantine=MagicMock(),
    )

    with pytest.raises(ValueError) as observed:
        service.capture_url(
            db,
            "https://example.com/archive",
            execution_scope=execution_scope,
        )

    assert observed.value is rejected
    db.rollback.assert_called_once_with()
    execution_scope.quarantine.assert_not_called()
