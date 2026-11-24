"""Build the label-free reference sample of ordinary pages (``aichiver.learning.reference``).

usage: build_reference_sample.py OUTPUT.npz PAGES.jsonl[.gz]... [--pages 2000] [--seed 1]

Every input line is a JSON object; those whose ``text`` (a fetched page's readable
text) is long enough for the page model to score are the population, and
``--pages`` of them are drawn uniformly, whatever their topic. The page model and the keyword miner are bound to the sample they
started with, so a new sample means new learning checkpoints, and the keyword
lift threshold was chosen for 2,000 pages.

An export that keeps only the head of a long text gives the keyword background
that head, while live term observations take four regions spread over the page.
"""

from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path
import random

from aichiver.config import Settings
from aichiver.extract.primitives.lexical import _lexical_words_normalized
from aichiver.learning.page_model import PageEncoder
from aichiver.learning.reference import ReferenceSample
from aichiver.learning.topic.features import PAGE_MIN_LABEL_TEXT_CHARS, PAGE_MIN_LABEL_TOKENS
from aichiver.learning.topic.term_evidence import EvidenceParameters
from aichiver.learning.topic.term_proposals import prepare_text


def _texts(paths: list[Path]):
    for path in paths:
        with (gzip.open if path.suffix == ".gz" else open)(path, "rt", encoding="utf-8") as lines:
            for line in lines:
                text = json.loads(line).get("text", "")
                if (len(text) >= PAGE_MIN_LABEL_TEXT_CHARS
                        and len(_lexical_words_normalized(text)) >= PAGE_MIN_LABEL_TOKENS):
                    yield text


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("output", type=Path)
    parser.add_argument("inputs", type=Path, nargs="+")
    parser.add_argument("--pages", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    rng = random.Random(args.seed)
    sample: list[str] = []
    for seen, text in enumerate(_texts(sorted(args.inputs))):  # reservoir sampling
        if len(sample) < args.pages:
            sample.append(text)
        elif (slot := rng.randrange(seen + 1)) < args.pages:
            sample[slot] = text
    if len(sample) < args.pages:
        raise SystemExit(f"only {len(sample)} pages with text")
    encoder = PageEncoder(Path(Settings().page_encoder_dir))
    limit = EvidenceParameters().observation_chars
    ReferenceSample(encoder.embed(sample), tuple(prepare_text(text, limit) for text in sample)).save(args.output)
    print(f"{args.output}: {len(sample)} pages, {args.output.stat().st_size} bytes")


if __name__ == "__main__":
    main()
