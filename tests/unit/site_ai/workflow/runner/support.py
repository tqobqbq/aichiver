from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from aichiver.db.enums import LlmOperation, LlmState
from aichiver.site_ai.package.contract import validate_package_contract
from aichiver.site_ai.runtime.protocol.operations import ActivationPrepareOperation
from aichiver.site_ai.workflow.state import JobSnapshot


class _Worker:
    def __init__(self, result: object) -> None:
        self.result = result
        self.envelopes: list[dict[str, object]] = []

    def execute(self, envelope):
        self.envelopes.append(dict(envelope))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class _SequenceWorker:
    def __init__(self, *results: object) -> None:
        self.results = list(results)
        self.envelopes: list[dict[str, object]] = []

    def execute(self, envelope):
        self.envelopes.append(dict(envelope))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


class _RemoteFailure(RuntimeError):
    def __init__(self, error_kind: str, message: str) -> None:
        self.error_kind = error_kind
        self.worker_message = message
        super().__init__(f"{error_kind}: {message}")


class _Heartbeat:
    def __init__(self) -> None:
        self.events: list[str] = []

    def renew_now(self) -> None:
        self.events.append("renew")

    def pause(self) -> None:
        self.events.append("pause")

    def resume(self) -> None:
        self.events.append("resume")

    def stop(self) -> None:
        self.events.append("stop")

    def raise_if_failed(self) -> None:
        self.events.append("check")


def _backend_terminated(_session, _operation) -> bool:
    return True


def _unexpected_failure_policy(_error: BaseException):
    raise AssertionError("unknown outcome reached generic failure policy")


def _activation_operation() -> ActivationPrepareOperation:
    return ActivationPrepareOperation(
        job_id="7",
        package_id=9,
        expected_claim_owner="worker-1",
        expected_claim_epoch=3,
        expected_current_package_id=0,
        expected_commit="b" * 40,
        reviewed_digest="c" * 64,
        expected_pointer_predecessor="a" * 40,
    )


def _activation_job(
    *,
    state: LlmState = LlmState.PUBLISHING,
    candidate_digest: str = "c" * 64,
) -> JobSnapshot:
    return JobSnapshot(
        job_id=7,
        apex_domain_id=11,
        target_package_id=9,
        operation=LlmOperation.REUSE,
        state=state,
        review_instruction=None,
        candidate_digest=candidate_digest,
        claim_owner="worker-1",
        claim_epoch=3,
        claim_expires_at=datetime(2026, 8, 18, tzinfo=UTC),
        activation_expected_current_package_id=0,
    )


def _validation_job(
    *,
    state: LlmState = LlmState.VALIDATING,
    digest: str = "f" * 64,
    owner: str | None = "worker-1",
    epoch: int = 3,
) -> JobSnapshot:
    return JobSnapshot(
        job_id=7,
        apex_domain_id=11,
        target_package_id=9,
        operation=LlmOperation.CHANGE,
        state=state,
        review_instruction=None,
        candidate_digest=digest,
        claim_owner=owner,
        claim_epoch=epoch,
        claim_expires_at=(None if owner is None else datetime(2026, 8, 18, tzinfo=UTC)),
    )


def _package(tmp_path: Path):
    root = tmp_path / "candidate"
    root.mkdir()
    (root / "router.py").write_text(
        "def route(ctx, url):\n    return object()\n",
        encoding="utf-8",
    )
    (root / "lifecycle.py").write_text(
        "def prepare(ctx):\n    return None\n\n"
        "def trial(ctx):\n    return None\n",
        encoding="utf-8",
    )
    return root, validate_package_contract(root)
