"""Final workflow validation delegates once, and publication still prepares production."""
import time
from unittest.mock import Mock

import pytest

from aichiver.packages.contracts import (
    HostProcessingError, PackageCallCancelled, PackageCallTimedOut, ValidationReport,
)


def test_submission_uses_the_retained_validator_and_records_its_identity(workflow):
    report = ValidationReport(.2, {'db.execute': 2}, validation_scope='snapshot_lifecycle_commit',
                              snapshot_id='review-example')
    validate = Mock(return_value=report)
    workflow.service.candidate_validator = validate
    job = workflow.begin(repair=True)
    deadline = time.monotonic() + 30
    workflow.service.run_once(job.job_id, deadline_monotonic=deadline)
    pending = workflow.job(job.job_id)
    assert pending.state == 'awaiting_review'
    assert validate.call_count == 1
    checked, snapshot = validate.call_args.args
    assert checked.job_id == job.job_id and checked.claim_epoch == pending.claim_epoch
    assert snapshot.revision == pending.candidate_commit_oid
    assert validate.call_args.kwargs['deadline_monotonic'] == deadline
    assert validate.call_args.kwargs['cancellation'] is not None
    assert workflow.generator.validations[-1][1]['snapshot_id'] == 'review-example'
    assert workflow.runtime.validations == []
    workflow.service.accept(job_id=job.job_id, expected_commit_oid=pending.candidate_commit_oid,
                            expected_review_epoch=pending.claim_epoch)
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == 'succeeded'
    assert len(workflow.runtime.prepares) == 1
    assert validate.call_count == 1


@pytest.mark.parametrize('failure', [HostProcessingError, PackageCallCancelled, PackageCallTimedOut])
def test_host_control_failures_do_not_ask_the_llm_to_repair_package_code(workflow, failure):
    workflow.service.candidate_validator = Mock(side_effect=failure('validation interrupted'))
    job = workflow.begin(repair=True)
    with pytest.raises(failure):
        workflow.service.run_once(job.job_id)
    assert len(workflow.generator.requests) == 1
    assert workflow.service.candidate_validator.call_count == 1
    assert workflow.job(job.job_id).state == 'failed'
