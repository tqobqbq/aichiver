"""Dataset-backed readable-text benchmark."""

from benchmarks.g2.readable_text_benchmark import (
    DragnetDocument,
    load_dragnet_documents,
    run_readable_text_benchmark,
    score_text_pair,
)

__all__ = [
    "DragnetDocument",
    "load_dragnet_documents",
    "run_readable_text_benchmark",
    "score_text_pair",
]
