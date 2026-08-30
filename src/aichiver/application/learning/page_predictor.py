"""Read-only page-direct predictions from the last durable checkpoint."""

from __future__ import annotations

from threading import RLock

from site_package_sdk import FeatureVector

from aichiver.learning.model.checkpoint import (
    FamilyCheckpointStore,
    FamilyCheckpointUnavailable,
)
from aichiver.learning.model.families import (
    FamilyPrediction,
    ModelFamily,
    ModelFamilyName,
)


class DurablePageModelPredictor:
    """Cache only a fully validated, non-empty durable page generation."""

    __slots__ = ("_family", "_lock", "_signature", "_store")

    def __init__(self, checkpoint_store: FamilyCheckpointStore) -> None:
        if type(checkpoint_store) is not FamilyCheckpointStore:
            raise TypeError("checkpoint_store must be FamilyCheckpointStore")
        self._store = checkpoint_store
        self._lock = RLock()
        self._signature: tuple[object, ...] | None = None
        self._family: ModelFamily | None = None

    def predict_page(
        self,
        features: FeatureVector,
    ) -> FamilyPrediction | None:
        if type(features) is not FeatureVector:
            raise TypeError("features must be FeatureVector")
        with self._lock:
            try:
                manifest = self._store.read_manifest(
                    ModelFamilyName.PAGE_DIRECT
                )
            except (OSError, UnicodeError, TypeError, ValueError, OverflowError):
                self._invalidate()
                return None
            if (
                manifest is None
                or type(manifest) is FamilyCheckpointUnavailable
                or manifest.sample_count == 0
            ):
                self._invalidate()
                return None
            signature = (
                manifest.generation,
                manifest.lineage,
                manifest.sample_count,
                manifest.family_model_digest,
                manifest.calibration_digest,
            )
            if signature != self._signature:
                try:
                    family = self._store.load_family(
                        ModelFamilyName.PAGE_DIRECT
                    )
                except (
                    OSError,
                    UnicodeError,
                    TypeError,
                    ValueError,
                    OverflowError,
                ):
                    self._invalidate()
                    return None
                if (
                    family.lineage != manifest.lineage
                    or family.update_counter != manifest.sample_count
                    or family.checkpoint_generation != manifest.generation
                ):
                    self._invalidate()
                    return None
                self._family = family
                self._signature = signature
            family = self._family
            if family is None:
                return None
            return family.predict(features.indices)

    def _invalidate(self) -> None:
        self._signature = None
        self._family = None


__all__ = [
    "DurablePageModelPredictor",
]
