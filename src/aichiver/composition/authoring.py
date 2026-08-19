from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from aichiver.composition.package_inputs import PackageCompositionInputs
from aichiver.composition.status import RuntimeStatus
from aichiver.site_ai.authoring.generation.target_catalog import TargetCatalogLimits
from aichiver.site_ai.authoring.generation.workflow_adapter import (
    AgentWorkflowGenerator,
)
from aichiver.site_ai.authoring.inputs import AuthoringTopicContext
from aichiver.site_ai.workflow.runner import PackageGenerator

GeneratorFactory = Callable[..., PackageGenerator]


@dataclass(frozen=True, slots=True)
class AuthoringConfig:
    selection_root: str | Path
    run_root: str | Path
    authoring_cgroup_root: str | Path
    repo_root: str | Path
    catalog_limits: TargetCatalogLimits
    agent_reference_root: str | Path | None = None
    agent_reference_sha256: str | None = None
    approved_knowledge_snapshot: object | None = None
    authoring_topic_context: AuthoringTopicContext | None = None


@dataclass(slots=True)
class ProductionAuthoringRuntime:
    generator: PackageGenerator | None
    _preflight_receipt: dict[str, object] = field(repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def preflight_snapshot(self) -> dict[str, object]:
        return deepcopy(self._preflight_receipt)

    def status_snapshot(self) -> RuntimeStatus:
        if self._closed:
            return RuntimeStatus(
                plane="authoring",
                state="stopped",
                available=False,
                ready=False,
            )
        ready = self._preflight_receipt.get("status") == "ready"
        return RuntimeStatus(
            plane="authoring",
            state="ready" if ready else "unavailable",
            available=ready,
            ready=ready,
        )

    def close(self) -> None:
        if self._closed:
            return
        close = getattr(self.generator, "close", None)
        if callable(close):
            close()
        self._closed = True


def compose_authoring_runtime(
    *,
    inputs: PackageCompositionInputs,
    config: AuthoringConfig,
    preflight_receipt: Mapping[str, object],
    generator_factory: GeneratorFactory = AgentWorkflowGenerator,
) -> ProductionAuthoringRuntime:
    if not isinstance(inputs, PackageCompositionInputs):
        raise TypeError("inputs must be PackageCompositionInputs")
    if not isinstance(config, AuthoringConfig):
        raise TypeError("config must be AuthoringConfig")
    if not callable(generator_factory):
        raise TypeError("generator_factory must be callable")
    if not isinstance(preflight_receipt, Mapping):
        raise TypeError("preflight_receipt must be a mapping")
    receipt = deepcopy(dict(preflight_receipt))
    if receipt.get("status") not in {"ready", "not_ready"}:
        raise ValueError("preflight_receipt status must be ready or not_ready")

    generator: PackageGenerator | None = None
    if receipt["status"] == "ready":
        generator = generator_factory(
            session_scope=inputs.session_scope,
            repository=inputs.repository,
            releases=inputs.releases,
            selection_root=config.selection_root,
            run_root=config.run_root,
            authoring_cgroup_root=config.authoring_cgroup_root,
            repo_root=config.repo_root,
            catalog_limits=config.catalog_limits,
            agent_reference_root=config.agent_reference_root,
            agent_reference_sha256=config.agent_reference_sha256,
            approved_knowledge_snapshot=config.approved_knowledge_snapshot,
            authoring_topic_context=config.authoring_topic_context,
        )
        if not callable(getattr(generator, "select_target", None)) or not callable(
            getattr(generator, "generate", None)
        ):
            close = getattr(generator, "close", None)
            if callable(close):
                close()
            raise TypeError("generator_factory must return a PackageGenerator")
    return ProductionAuthoringRuntime(
        generator=generator,
        _preflight_receipt=receipt,
    )


def build_authoring_runtime(
    *,
    inputs: PackageCompositionInputs,
    agent_reference_root: str | Path | None = None,
    agent_reference_sha256: str | None = None,
    approved_knowledge_snapshot: object | None = None,
) -> ProductionAuthoringRuntime:
    from aichiver.settings import authoring_settings
    from aichiver.site_ai.authoring.preflight.report import (
        build_site_ai_agent_preflight,
    )

    settings = authoring_settings()
    preflight_receipt = build_site_ai_agent_preflight(
        settings.database_url,
        agent_reference_root=agent_reference_root,
        agent_reference_sha256=agent_reference_sha256,
        authoring_cgroup_root=settings.site_ai_authoring_cgroup_root,
    )
    topic_context = None
    if preflight_receipt.get("status") == "ready":
        from aichiver.learning.topic.profile import load_topic_profile

        profile = load_topic_profile(settings)
        topic_context = AuthoringTopicContext(
            subject_term=profile.canonical_name,
            forbidden_terms=(
                profile.canonical_name,
                *profile.aliases,
                *profile.transliterations,
                *profile.approved_terms,
            ),
        )
    return compose_authoring_runtime(
        inputs=inputs,
        config=AuthoringConfig(
            selection_root=inputs.layout.state_root / "target-selection",
            run_root=Path(settings.site_ai_authoring_run_root),
            authoring_cgroup_root=Path(settings.site_ai_authoring_cgroup_root),
            repo_root=Path(__file__).resolve().parents[3],
            catalog_limits=TargetCatalogLimits(
                max_packages=settings.site_ai_target_catalog_max_packages,
                max_files=settings.site_ai_target_catalog_max_files,
                max_source_bytes=settings.site_ai_target_catalog_max_source_bytes,
                max_index_bytes=settings.site_ai_target_catalog_max_index_bytes,
            ),
            agent_reference_root=agent_reference_root,
            agent_reference_sha256=agent_reference_sha256,
            approved_knowledge_snapshot=approved_knowledge_snapshot,
            authoring_topic_context=topic_context,
        ),
        preflight_receipt=preflight_receipt,
    )


__all__ = [
    "AuthoringConfig",
    "ProductionAuthoringRuntime",
    "build_authoring_runtime",
    "compose_authoring_runtime",
]
