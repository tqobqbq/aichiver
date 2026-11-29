"""Replay page-link admission on labelled destinations with held-out source predictions."""

import argparse
import gzip
import json
import random
from collections import Counter
from pathlib import Path

import numpy as np

from aichiver.db.enums import UrlKind
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.policy import load_topic_learning_policy
from aichiver.packages.context.urls import _decide
from benchmarks.learning_dataset import ARCHIVE, ROOT, SEED
from site_package_sdk import DiscoveredLinkReference, LearningPrediction


def replay(predictions: Path) -> dict:
    with predictions.open() as rows:
        pages = {p["url_id"]: p for p in map(json.loads, rows) if p["budget"] == "all"}
    with (ARCHIVE / "graph-nodes.jsonl").open() as nodes:
        nodes = [(row["url_id"], row["fetched"]) for row in map(json.loads, nodes)]
    ids = np.array([u for u, _ in nodes])
    fetched_at = dict(nodes)
    with np.load(ARCHIVE / "graph.npz") as graph:
        src, dst = ids[graph["src"]], ids[graph["dst"]]
    known = np.array(list(pages))
    indices = np.flatnonzero(np.isin(src, known) & np.isin(dst, known))
    # The source model must also have held out the destination and its domain.
    selected = {i for i in indices if pages[src[i]]["fold"] == pages[dst[i]]["fold"]}
    with gzip.open(ARCHIVE / "graph-edge-text.jsonl.gz", "rt") as stream:
        # submit_identified_links keeps the last anchor per canonical target on a page.
        edges = {(src[i], dst[i]): json.loads(line) for i, line in enumerate(stream) if i in selected}

    frontier = load_topic_learning_policy().frontier
    profile = json.loads((ROOT / "config/topic-profile.json").read_text())
    matcher = KeywordMatcherSnapshot.from_terms(version="offline", **{k: v for k, v in profile.items() if k != "seed_urls"})
    snapshots = predictions.with_suffix(".vocabulary.json")
    by_fold = {int(k): KeywordMatcherSnapshot(**v) for k, v in json.loads(snapshots.read_text()).items()} if snapshots.exists() else {}
    children_of_trusted = set()
    rng = random.Random(SEED)
    reasons = Counter()
    targets = {}
    for u, v in sorted(edges, key=lambda pair: (fetched_at[pair[0]], *pair)):
        anchor, _, url = edges[u, v]
        source = LearningPrediction(pages[u]["p"], pages[u]["percentile"])
        link = DiscoveredLinkReference(url, source=source, anchor_text=anchor or "")
        draw = rng.random()  # same per edge when comparing two revisions
        vocabulary = by_fold.get(pages[u]["fold"], matcher)
        decision = _decide(frontier, vocabulary, link, UrlKind.PAGE, u in children_of_trusted, lambda draw=draw: draw)
        if decision.reason == "trusted":
            children_of_trusted.add(v)
        reasons[decision.reason] += 1
        targets[v] = targets.get(v, False) or decision.admitted
    counts = Counter((pages[v]["y"], flag) for v, flag in targets.items())
    return {
        "raw_edges": len(selected), "edges": len(edges), "sources": len({u for u, _ in edges}),
        "targets": len(targets), "folds": len({pages[u]["fold"] for u in targets}),
        "reasons": dict(reasons), "admitted_positive": counts[1, True], "pruned_positive": counts[1, False],
        "admitted_negative": counts[0, True], "pruned_negative": counts[0, False],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("predictions", type=Path, nargs="+")
    args = parser.parse_args()
    print(json.dumps({path.stem: replay(path) for path in args.predictions}, indent=2))
