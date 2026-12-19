"""Final workflow validation delegates once, and publication still prepares production."""
import time
from unittest.mock import Mock

import pytest

from aichiver.packages.contracts import (
    HostProcessingError, PackageCallCancelled, PackageCallTimedOut, ValidationReport,
)


def test_submission_uses_the_retained_validator_and_records_its_identity(workflow):
    report = ValidationReport(.2, {'db.execute': 2}, validation_scope='snapshot_lifecycle_commit',
                              snapshot_id='candidate-example')
    validate = Mock(return_value=report)
    workflow.service.candidate_validator = validate
    job = workflow.begin(repair=True)
    deadline = time.monotonic() + 30
    workflow.service.run_once(job.job_id, deadline_monotonic=deadline)
    pending = workflow.job(job.job_id)
    assert pending.state == 'publishing'
    assert validate.call_count == 1
    checked, snapshot = validate.call_args.args
    assert checked.job_id == job.job_id and checked.claim_epoch == pending.claim_epoch
    assert snapshot.revision == pending.candidate_commit_oid
    assert validate.call_args.kwargs['deadline_monotonic'] == deadline
    assert validate.call_args.kwargs['cancellation'] is not None
    assert workflow.generator.validations[-1][1]['snapshot_id'] == 'candidate-example'
    assert workflow.runtime.validations == []
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == 'succeeded'
    assert len(workflow.runtime.prepares) == 1
    assert validate.call_count == 1


@pytest.mark.parametrize('failure', [HostProcessingError, PackageCallCancelled, PackageCallTimedOut, OSError])
def test_host_control_failures_do_not_ask_the_llm_to_repair_package_code(workflow, failure):
    workflow.service.candidate_validator = Mock(side_effect=failure('validation interrupted'))
    job = workflow.begin(repair=True)
    with pytest.raises(failure):
        workflow.service.run_once(job.job_id)
    assert len(workflow.generator.requests) == 1
    assert workflow.service.candidate_validator.call_count == 1
    assert workflow.job(job.job_id).state == 'failed'


def test_failed_validation_can_resume_same_commit_without_rerunning_llm(workflow):
    report = ValidationReport(.2, {'db.execute': 1}, validation_scope='snapshot_lifecycle_commit',
                              snapshot_id='candidate-retry')
    validator = Mock(side_effect=[HostProcessingError('Snapshot PostgreSQL recovery failed'), report])
    workflow.service.candidate_validator = validator
    job = workflow.begin(repair=True)
    with pytest.raises(HostProcessingError, match='Snapshot PostgreSQL recovery failed'):
        workflow.service.run_once(job.job_id)
    failed = workflow.job(job.job_id)
    assert failed.state == 'failed'
    assert failed.candidate_commit_oid is not None
    assert workflow.service.resumable(failed) is True

    resumed = workflow.service.resume_failed(job.job_id)
    assert resumed.state == 'validating'
    assert resumed.llm_job_id is None
    workflow.reconcile()
    pending = workflow.job(job.job_id)
    assert pending.state == 'publishing'
    assert pending.candidate_commit_oid == failed.candidate_commit_oid
    assert len(workflow.generator.requests) == 1
    assert validator.call_count == 2


def test_failed_validation_is_not_resumable_after_package_baseline_changes(workflow):
    from aichiver.db.models import SiteAiPackage

    workflow.service.candidate_validator = Mock(side_effect=HostProcessingError('recovery timed out'))
    job = workflow.begin(repair=True)
    with pytest.raises(HostProcessingError):
        workflow.service.run_once(job.job_id)
    failed = workflow.job(job.job_id)
    assert workflow.service.resumable(failed) is True
    with workflow.sessions() as db:
        db.get(SiteAiPackage, failed.target_package_id).current_commit_oid = '0' * 40
        db.commit()
    assert workflow.service.resumable(failed) is False
