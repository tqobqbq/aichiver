"""Fit the initial topic model from a chronological, deduplicated JSONL or JSONL.gz export.

Each row contains capture_id, apex_key, readable_text, label_text, template_noise_ratio,
direct and discovery. Input text is the existing extraction, without URLs or raw HTML.
No database, live keyword checkpoint or external labeler is used.
"""

from __future__ import annotations

import argparse
import gzip
import json
from dataclasses import asdict
from pathlib import Path

import numpy as np
import xxhash

from aichiver.config import Settings
from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.crawl.learning.runtime import encode_page
from aichiver.db.enums import LabelArm
from aichiver.learning.page_model import (
    LabeledPage,
    ModelParameters,
    PageEncoder,
    PageModel,
)
from aichiver.learning.page_targets import PageTargets
from aichiver.learning.policy import load_topic_learning_policy
from aichiver.learning.reference import load_reference_sample
from aichiver.learning.topic.features import (
    PageDomEvidence,
    features_from_readable_text,
)
from aichiver.learning.topic.profile import load_topic_profile


def training_pages(path: Path, encoder: PageEncoder, matcher: TopicKeywordMatcherRuntime) -> list[LabeledPage]:
    pages = []
    captures, bodies = set(), set()
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt", encoding="utf-8") as lines:
        for index, line in enumerate(lines, 1):
            data = json.loads(line)
            capture = int(data["capture_id"])
            apex = int(data["apex_key"])
            text = data["readable_text"]
            key = xxhash.xxh3_128_intdigest(text)
            if capture in captures or key in bodies:
                raise ValueError(f"duplicate capture or readable text on line {index}")
            captures.add(capture)
            bodies.add(key)
            targets = PageTargets.from_labels(data["direct"], data["discovery"])
            if targets.direct is None and targets.discovery is None:
                continue
            extraction = features_from_readable_text(
                text, matcher.snapshot(), label_text=data["label_text"],
                dom=PageDomEvidence(False, 0, 0, data["template_noise_ratio"], ()),
            )
            if not extraction.has_sufficient_label_evidence:
                raise ValueError(f"insufficient page evidence on line {index}")
            pages.append(LabeledPage.encode(
                *encode_page(encoder, extraction, matcher.base_snapshot()), targets, apex_key=apex, capture_id=capture,
            ))
            if targets.direct is not None:
                matcher.observe_term_label(text, data["direct"], apex_key=apex)
            if index % 250 == 0:
                print(f"Encoded {index} pages", flush=True)
    return pages


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    settings = Settings()
    reference_path = args.reference or settings.topic_reference_path
    reference = load_reference_sample(reference_path) if reference_path else None
    matcher = TopicKeywordMatcherRuntime(
        load_topic_profile(settings), reference_texts=() if reference is None else reference.texts,
    )
    encoder = PageEncoder(Path(settings.page_encoder_dir))
    parameters = ModelParameters(**asdict(load_topic_learning_policy().model))
    arms = tuple(arm.name.lower() for arm in LabelArm)
    model = PageModel(
        encoder.dimension, parameters, arms, reference=reference, reference_vocabulary=matcher.base_snapshot(),
        encoder_fingerprint=encoder.fingerprint,
    )
    pages = training_pages(args.input, encoder, matcher)
    model.fit(pages)
    model.save(args.output, compressed=True)
    print(json.dumps({
        "output": str(args.output), "bytes": args.output.stat().st_size,
        "pages": len(pages), "hosts": len({r.apex_key for r in pages}),
        "positive": np.nansum([r.targets for r in pages], axis=0).astype(int).tolist(),
        "model": model.status(),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
