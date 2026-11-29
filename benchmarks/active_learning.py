"""Compare streaming active labels with a random control at equal exposure and label budgets."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import random
from collections import Counter
from dataclasses import asdict, replace
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np
from sklearn.metrics import average_precision_score, balanced_accuracy_score, log_loss

from aichiver.crawl.learning.label_sampler import LabelSampler
from aichiver.crawl.learning.runtime import prediction_from_score
from aichiver.db.enums import LabelArm
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.page_model import (
    ModelParameters,
    PageEncoder,
    PageModel,
    fast_sparse_hash,
)
from aichiver.learning.policy import load_topic_learning_policy
from aichiver.learning.topic.features import extract_vocabulary_page_features
from benchmarks.learning_dataset import HARD_SET, ROOT, SEED, load_pages


def prepare(background_path):
    pages = load_pages()
    with gzip.open(background_path, "rt") as source:
        background = [json.loads(line)["text"] for _, line in zip(range(256), source)]
    profile = json.loads((ROOT / "config/topic-profile.json").read_text())
    vocab = KeywordMatcherSnapshot.from_terms(version="benchmark", **{k: v for k, v in profile.items() if k != "seed_urls"})
    features = [
        extract_vocabulary_page_features("<article><p>" + escape(text) + "</p></article>", vocab)
        for text in [*(p.text for p in pages), *background]
    ]
    encoder = PageEncoder(ROOT / "data/models/potion-multilingual-128M")
    embeddings = np.concatenate([
        encoder.embed([f.readable_text for f in features[j:j + 32]]) for j in range(0, len(features), 32)
    ])
    observations = [(vec, f.scalar_features(), fast_sparse_hash(f.readable_text, confirmed_terms=vocab.confirmed_dictionary))
                    for vec, f in zip(embeddings, features, strict=True)]
    usable = [i for i in range(len(pages)) if features[i].has_sufficient_label_evidence and features[i].label_skip_reason is None]
    return pages, observations, usable


def measure(model, observations, pages, test):
    predictions = []
    for i in test:
        dense, scalars, sparse = observations[i]
        predictions.append(model.score(dense, scalars, sparse_vec=sparse).p)
    y = [pages[i].y for i in test]
    return {
        "ap": float(average_precision_score(y, predictions)),
        "balanced_accuracy": float(balanced_accuracy_score(y, np.asarray(predictions) >= 0.5)),
        "log_loss": float(log_loss(y, predictions, labels=[0, 1])),
    }


def replay(observations, pages, train, test, policy, model_params, seed, checkpoint):
    arms = tuple(a.name.lower() for a in LabelArm)
    dim = len(observations[0][0])
    active, control = (PageModel(dim, model_params, arms) for _ in range(2))
    for emb, scalars, sparse in observations[len(pages):]:
        for model in (active, control):
            model.observe_unlabeled(emb, sparse, scalars=scalars)
    sampler = LabelSampler(
        learning=SimpleNamespace(convergence_metrics=lambda: (active.labels, active.last_delta_w)),
        review=None, sessions=None, provider=None, checkpoint_path=checkpoint, policy=policy,
        rng=random.Random(seed),
    )
    rng = random.Random(seed + 1)
    hosts = {apex: i for i, apex in enumerate(sorted({p.apex for p in pages}))}
    rows = []
    try:
        for start in range(0, len(train), 100):
            batch = train[start:start + 100]
            selected = Counter()
            for i in batch:
                page = pages[i]
                emb, scalars, sparse = observations[i]
                pred = prediction_from_score(active.score(emb, scalars, sparse_vec=sparse))
                active.observe_unlabeled(emb, sparse, scalars=scalars)
                arm, prop = sampler._choose(pred, apex_id=hosts[page.apex])
                if arm is None:
                    continue
                selected[arm.name.lower()] += 1
                if arm is LabelArm.WARM:
                    sampler._warm_selected += 1
                    sampler._apex_warm_counts[hosts[page.apex]] += 1
                active.update(emb, scalars, page.y, arm.name.lower(), sparse_vec=sparse, propensity=prop,
                              apex_key=hosts[page.apex])
            # Spend exactly the active policy's budget in this exposure block.
            # Draw before revealing control labels and present both streams in the same order.
            n = sum(selected.values())
            sample = set(rng.sample(batch, n))
            for i in batch:
                page = pages[i]
                emb, scalars, sparse = observations[i]
                control.observe_unlabeled(emb, sparse, scalars=scalars)
                if i in sample:
                    control.update(emb, scalars, page.y, "random", sparse_vec=sparse,
                                   propensity=n / len(batch), apex_key=hosts[page.apex])
            assert control.labels == active.labels
            rows.append({
                "exposed": start + len(batch), "block_size": len(batch), "labels": active.labels,
                "block_arms": dict(selected), "scheduled_rate": sampler.current_rate(),
                "active": measure(active, observations, pages, test),
                "random": measure(control, observations, pages, test),
            })
    finally:
        sampler.close()
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--background", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    policy = load_topic_learning_policy()
    pages, observations, usable = prepare(args.background)
    model_params = ModelParameters(**asdict(policy.model))
    files = [HARD_SET, args.background.resolve(), Path(__file__).resolve(),
             ROOT / "benchmarks/learning_dataset.py", ROOT / "config/topic-learning-policy.json",
             ROOT / "config/topic-profile.json", ROOT / "src/aichiver/crawl/learning/label_sampler.py",
             ROOT / "src/aichiver/crawl/learning/runtime.py", ROOT / "src/aichiver/learning/page_model.py",
             ROOT / "src/aichiver/learning/topic/features.py", ROOT / "src/aichiver/learning/topic/term_proposals.py"]
    hashes = {str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path):
              hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    result = {"scored": len(usable), "positive": sum(pages[i].y for i in usable), "sha256": hashes, "runs": []}
    scenarios = {
        "default": policy.labeling,
        # A short labelled archive has few post-warm labels at a 1% starting
        # rate. Exercise the adaptive phase separately on the same folds.
        "short_stream": replace(policy.labeling, warm_labels=12, rate=0.25, min_rate=0.06,
                                decay_half_labels=32, window=100),
    }
    with TemporaryDirectory() as temp:
        for name, labeling in scenarios.items():
            for seed in (SEED, SEED + 100):
                for fold in range(5):
                    train = [i for i in usable if pages[i].fold != fold]
                    test = [i for i in usable if pages[i].fold == fold]
                    random.Random(seed + fold).shuffle(train)
                    rows = replay(observations, pages, train, test, labeling, model_params, seed + fold,
                                  Path(temp) / f"{name}-{seed}-{fold}.json")
                    result["runs"].append({
                        "scenario": name, "seed": seed, "fold": fold, "test": len(test), "rows": rows,
                    })
                    print(name, seed, fold, rows[-1]["labels"], flush=True)
    args.out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
