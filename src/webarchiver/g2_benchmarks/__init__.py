"""Dataset-backed readable-text and frontier-identity benchmarks."""

from webarchiver.g2_benchmarks.readable_text_benchmark import (
    DragnetDocument,
    load_dragnet_documents,
    run_readable_text_benchmark,
    score_text_pair,
)
from webarchiver.g2_benchmarks.url_wpt import (
    WPTDataset,
    WPTUrlCase,
    download_wpt_dataset,
    load_wpt_dataset,
    parse_wpt_dataset,
    run_url_wpt_benchmark,
)

__all__ = [
    "DragnetDocument",
    "load_dragnet_documents",
    "run_readable_text_benchmark",
    "score_text_pair",
    "WPTDataset",
    "WPTUrlCase",
    "download_wpt_dataset",
    "load_wpt_dataset",
    "parse_wpt_dataset",
    "run_url_wpt_benchmark",
]
