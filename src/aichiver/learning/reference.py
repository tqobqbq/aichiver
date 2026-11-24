"""The fixed, label-free sample of pages a crawl met.

One sample serves two readers: its embeddings give the page model its input
scale and the yardstick of a page's percentile, and its texts are the
background against which the keyword miner measures a term's lift. It is
generated once from a crawl (``scripts/build_reference_sample.py``) and never
changes while a model trained against it is in use.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np


@dataclass(frozen=True, slots=True)
class ReferenceSample:
    embeddings: np.ndarray  # one L2-normalized page embedding per row, float16
    texts: tuple[str, ...]  # the same pages, prepared like a term observation

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(self.texts, ensure_ascii=False).encode("utf-8")
        with path.open("wb") as handle:
            np.savez_compressed(handle, embeddings=self.embeddings.astype(np.float16),
                                texts=np.frombuffer(encoded, np.uint8))


def load_reference_sample(path: str | Path) -> ReferenceSample:
    with np.load(Path(path)) as saved:
        embeddings = saved["embeddings"]
        texts = tuple(json.loads(saved["texts"].tobytes().decode("utf-8")))
    if embeddings.ndim != 2 or len(embeddings) != len(texts) or len(texts) < 2:
        raise ValueError(f"reference sample {path} is malformed")
    return ReferenceSample(embeddings, texts)


__all__ = ["ReferenceSample", "load_reference_sample"]
