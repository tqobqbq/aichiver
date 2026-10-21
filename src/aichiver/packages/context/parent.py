"""Per-call host adapters for learning predictions and package admission."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from site_package_sdk import FeatureVector, LearningLineageSnapshot, LearningPrediction
from aichiver.packages.contracts import CallDeferred


class OperationLearning:
    """The package-facing, read-only learning capability of one call.

    Predictions fail open to ``unavailable``; the first lineage read is frozen
    for the rest of the call, so the package and host helpers see one snapshot.
    """

    __slots__ = ("_runtime", "_deadline", "_lineage")

    def __init__(self, runtime: object | None, deadline: float | None) -> None:
        self._runtime = runtime
        self._deadline = deadline
        self._lineage: LearningLineageSnapshot | None = None

    def predict_page(self, features: FeatureVector) -> LearningPrediction:
        try:
            return self._runtime.predict_page(features, deadline=self._deadline)
        except Exception:
            return LearningPrediction.unavailable()

    def predict_links_batch(
        self, features: Iterable[FeatureVector],
    ) -> list[tuple[LearningPrediction, LearningPrediction, LearningPrediction]]:
        features = tuple(features)
        try:
            return list(self._runtime.predict_links_batch(features, deadline=self._deadline))
        except Exception:
            unavailable = LearningPrediction.unavailable()
            return [(unavailable, unavailable, unavailable)] * len(features)

    def status_lineage(self) -> LearningLineageSnapshot:
        if self._lineage is None:
            try:
                self._lineage = self._runtime.status_lineage(deadline=self._deadline)
            except Exception:
                self._lineage = LearningLineageSnapshot()
        return self._lineage


class PackageAdmission:
    """Same-package admission in this call's own Cell, others through the runtime."""

    __slots__ = ("_package_id", "_admit_local", "_admit_foreign")

    def __init__(
        self, package_id: int, *, admit_local: Callable[[list[str]], list[bool]],
        admit_foreign: Callable[[int, list[str]], list[bool]],
    ) -> None:
        self._package_id = package_id
        self._admit_local = admit_local
        self._admit_foreign = admit_foreign

    def can_admit_many(self, *, package_id: int, urls: list[str]) -> list[bool]:
        """Ask one target package to decide a batch of canonical URLs."""
        if not urls:
            return []
        if package_id == self._package_id:
            return self._admit_local(urls)
        return self._admit_foreign(package_id, urls)


def foreign_admission(runtime: object, deadline: float | None) -> Callable[[int, list[str]], list[bool]]:
    """Run another package's admission for a batch as one call of that package."""

    def admit(package_id: int, urls: list[str]) -> list[bool]:
        result = runtime.call(package_id, "admission", "can_admit_url", {"urls": urls},
                              deadline_monotonic=deadline)
        return [True] * len(urls) if isinstance(result, CallDeferred) else result

    return admit


__all__ = ["OperationLearning", "PackageAdmission", "foreign_admission"]
