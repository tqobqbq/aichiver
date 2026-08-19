from __future__ import annotations

import json
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from aichiver.site_ai.authoring.generation.errors import (
    AgentWorkflowAdapterError,
)
from aichiver.site_ai.workflow.runner import TargetKind
from aichiver.site_ai.workflow.state import (
    OP_CHANGE,
    OP_DELETE,
    OP_SELECT,
    STATE_AWAITING_REVIEW,
    STATE_FENCING,
)


def test_target_catalog_excludes_every_package_with_an_unfinished_writer(
    harness: SimpleNamespace,
) -> None:
    harness.publish(1, "eligible")
    harness.publish(2, "lifecycle-only-writer")
    harness.publish(3, "delete-fenced")
    with harness.maker() as db:
        db.add(SiteAiPackage(id=4, is_active=False))
        db.flush()
        db.add(
            ApexDomain(
                id=11,
                apex_hostname="writer.example",
                site_ai_package_id=2,
                site_ai_package_waiting=True,
            )
        )
        db.flush()
        db.add_all(
            (
                LlmJob(
                    id=12,
                    apex_domain_id=11,
                    target_package_id=2,
                    operation=OP_CHANGE,
                    state=STATE_AWAITING_REVIEW,
                    claim_epoch=0,
                ),
                LlmJob(
                    id=13,
                    apex_domain_id=None,
                    target_package_id=3,
                    operation=OP_DELETE,
                    state=STATE_FENCING,
                    claim_epoch=1,
                ),
            )
        )
        db.commit()

    observed: dict[str, object] = {}

    def choose_busy_package(**kwargs: object) -> SimpleNamespace:
        workspace = Path(kwargs["workspace"])
        catalog = json.loads((workspace / "catalog.json").read_text())
        observed["catalog"] = catalog
        observed["prompt"] = kwargs["prompt"]
        assert stat.S_IMODE(workspace.stat().st_mode) == 0o500
        assert stat.S_IMODE((workspace / "catalog.json").stat().st_mode) == 0o400
        assert (workspace / "packages" / "1" / "router.py").is_file()
        assert not (workspace / "packages" / "2").exists()
        assert not (workspace / "packages" / "3").exists()
        return SimpleNamespace(
            choice="reuse",
            package_id=2,
            metrics={"model_invoked": True},
        )

    generator = harness.adapter(target_selection=choose_busy_package)
    with pytest.raises(
        AgentWorkflowAdapterError,
        match="invalid or unavailable package decision",
    ):
        generator.select_target(
            harness.job(apex_id=10, target_package_id=None, operation=OP_SELECT)
        )

    catalog = observed["catalog"]
    prompt = observed["prompt"]
    assert isinstance(catalog, dict)
    assert isinstance(catalog["packages"], list)
    assert [row["package_id"] for row in catalog["packages"]] == [1]
    assert isinstance(prompt, str)
    assert "package 0 is intentionally unavailable" in prompt


def test_target_selection_returns_a_verified_negative_catalog_package(
    harness: SimpleNamespace,
) -> None:
    tree = harness.publish(-7, "selected")

    def choose(**kwargs: object) -> SimpleNamespace:
        workspace = Path(kwargs["workspace"])
        index = json.loads((workspace / "catalog.json").read_text())
        assert index["packages"] == [
            {
                "current_bindings": 0,
                "digest": tree.digest,
                "files": 2,
                "package_id": -7,
                "source": "packages/-7/",
                "source_bytes": sum(len(entry.data) for entry in tree.entries),
            }
        ]
        return SimpleNamespace(
            choice="reuse",
            package_id=-7,
            metrics={"turn_count": 1},
        )

    generator = harness.adapter(target_selection=choose)
    decision = generator.select_target(
        harness.job(apex_id=10, target_package_id=None, operation=OP_SELECT)
    )

    assert decision.kind is TargetKind.EXISTING
    assert decision.package_id == -7
    assert generator.last_selection_metrics == {
        "job_id": 91,
        "claim_epoch": 4,
        "catalog": {
            **generator.catalog_limits.payload(),
            "packages": 1,
            "files": 2,
            "source_bytes": sum(len(entry.data) for entry in tree.entries),
        },
        "agent": {"turn_count": 1},
    }


def test_empty_catalog_selects_create_without_invoking_a_model(
    harness: SimpleNamespace,
) -> None:
    called = False

    def select(**_kwargs: object) -> SimpleNamespace:
        nonlocal called
        called = True
        raise AssertionError("empty catalog must not invoke target selection")

    generator = harness.adapter(target_selection=select)
    decision = generator.select_target(
        harness.job(apex_id=10, target_package_id=None, operation=OP_SELECT)
    )

    assert decision.kind is TargetKind.CREATE
    assert called is False
    assert generator.last_selection_metrics is not None
    assert generator.last_selection_metrics["agent"] == {
        "model_invoked": False,
        "decision": "create_empty_catalog",
    }


@pytest.mark.parametrize("invalid_package_id", [True, 7.0, "7"])
def test_target_selection_does_not_coerce_a_malformed_package_id(
    harness: SimpleNamespace,
    invalid_package_id: object,
) -> None:
    harness.publish(7, "eligible")

    generator = harness.adapter(
        target_selection=lambda **_kwargs: SimpleNamespace(
            choice="reuse",
            package_id=invalid_package_id,
            metrics={},
        )
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="invalid or unavailable package decision",
    ):
        generator.select_target(
            harness.job(apex_id=10, target_package_id=None, operation=OP_SELECT)
        )
