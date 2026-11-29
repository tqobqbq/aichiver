"""Train the streaming keyword validator and score its published terms on held-out sites."""

from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path

import numpy as np

from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.learning.topic.profile import TopicProfile
from aichiver.learning.topic.term_evidence import matched_terms
from aichiver.learning.topic.term_proposals import prepare_text
from benchmarks.learning_dataset import ROOT, SEED, load_pages


def run(background: Path, output: Path):
    pages = load_pages()
    hosts = {host: i for i, host in enumerate(sorted({p.apex for p in pages}))}
    order = np.random.default_rng(SEED).permutation(len(pages))
    profile = TopicProfile(**json.loads((ROOT / "config/topic-profile.json").read_text()))
    with gzip.open(background, "rt") as source:
        reference = tuple(prepare_text(json.loads(line)["text"]) for line in source)
    with output.open("w") as out:
        for fold in range(5):
            runtime = TopicKeywordMatcherRuntime(profile, reference_texts=reference)
            for i in order:
                p = pages[i]
                if p.fold != fold:
                    runtime.observe_term_label(p.text, "strong" if p.y else "irrelevant", apex_key=hosts[p.apex])
            snapshot = runtime.snapshot()
            base = runtime.base_snapshot()
            groups = {
                "profile": base.confirmed_dictionary,
                "tier_a": sorted(set(snapshot.confirmed_dictionary) - set(base.confirmed_dictionary)),
                "context": [t for t, _ in snapshot.context_terms],
                "mined_negative": sorted(set(snapshot.negative_terms) - set(base.negative_terms)),
            }
            coverage = {kind: [0, 0] for kind in (*groups, "profile_or_tier_a")}
            for p in pages:
                if p.fold == fold:
                    text = prepare_text(p.text)
                    hits = {kind: bool(matched_terms(text, terms)) for kind, terms in groups.items()}
                    hits["profile_or_tier_a"] = hits["profile"] or hits["tier_a"]
                    for kind, hit in hits.items():
                        coverage[kind][p.y] += int(hit)
            print(json.dumps({"fold": fold, "negative_positive_hits": coverage, "terms": groups},
                             ensure_ascii=False), file=out, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--background", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    options = parser.parse_args()
    run(options.background, options.out)
