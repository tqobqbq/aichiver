from contextlib import nullcontext
from unittest.mock import MagicMock

from aichiver.application.platform.maintenance import PackageStoreMaintenance


def test_unfinished_claims_and_candidate_revisions_share_one_query():
    db = MagicMock()
    db.execute.return_value.all.side_effect = [
        [(7, "published")],
        [(7, "published")],
        [(11, 3, "candidate", "validating"), (12, 5, None, "generating"), (13, 6, "retained", "failed")],
    ]
    db.get.return_value = None
    repository = MagicMock()
    maintenance = PackageStoreMaintenance(
        session_factory=lambda: nullcontext(db), repository=repository,
        exports=MagicMock(), workspaces=MagicMock(), frontend_storage=MagicMock(),
    )
    maintenance._reclaim_workspaces = MagicMock()
    maintenance._reclaim_job_refs = MagicMock()
    maintenance._reclaim_exports = MagicMock()
    maintenance._reclaim_frontends = MagicMock()

    assert maintenance.run() == {"status": "completed", "cleaned": [], "failed": []}

    assert db.execute.call_count == 3
    db.scalars.assert_not_called()
    maintenance._reclaim_workspaces.assert_called_once_with({11: 3, 12: 5}, {13})
    maintenance._reclaim_job_refs.assert_called_once_with({11: 3, 12: 5}, {"published", "candidate", "retained"})
    maintenance._reclaim_exports.assert_called_once_with({"published", "candidate", "retained"})
    maintenance._reclaim_frontends.assert_called_once_with({7: "published"})
    repository.collect_garbage.assert_called_once()

def test_recovery_marker_only_protects_a_failed_workflow():
    workspaces = MagicMock()
    workspaces.job_ids.return_value = [11, 12]
    workspaces.recovery_available.return_value = True
    maintenance = PackageStoreMaintenance(
        session_factory=MagicMock(), repository=MagicMock(),
        exports=MagicMock(), workspaces=workspaces, frontend_storage=MagicMock(),
    )
    maintenance._reclaim_workspaces({}, {11})
    workspaces.discard_job.assert_called_once_with(12)
