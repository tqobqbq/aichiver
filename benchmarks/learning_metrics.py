"""Summarize out-of-fold scores and site-paired differences for learning replay."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import HashingVectorizer
from sklearn.metrics import (
    average_precision_score,
    confusion_matrix,
    log_loss,
    roc_auc_score,
)

from benchmarks.learning_dataset import HARD_SET, SEED, load_pages


def classification(y, p):
    tn, fp, fn, tp = confusion_matrix(y, p >= 0.5, labels=[0, 1]).ravel().tolist()
    return {
        "tn": tn, "fp": fp, "fn": fn, "tp": tp, "accuracy": (tn + tp) / len(y),
        "precision": tp / (tp + fp) if tp + fp else None, "recall": tp / (tp + fn),
        "specificity": tn / (tn + fp), "ap": average_precision_score(y, p),
        "auroc": roc_auc_score(y, p), "log_loss": log_loss(y, p),
        "brier": float(np.mean((y - p) ** 2)), "mean_p": float(p.mean()),
    }


def signal_diagnostics(rows):
    p = np.array([r["p"] for r in rows])
    y = np.array([r["y"] for r in rows])
    error = (p >= 0.5) != y
    result = {"error_rate": float(error.mean()), "signals": {}}
    edges = [0, 0.05, 0.2, 0.5, 0.8, 1.00000001]
    result["probability_bins"] = []
    for lo, hi in itertools.pairwise(edges):
        selected = (lo <= p) & (p < hi)
        if selected.any():
            result["probability_bins"].append({"lower": lo, "n": int(selected.sum()),
                                                   "observed": float(y[selected].mean()), "predicted": float(p[selected].mean())})
    if "verify" in rows[0]:
        verify = np.array([row["verify"] for row in rows])
        if not np.array_equal(verify, p >= 0.5):
            raise ValueError("the production verification decision differs from the report threshold")
        result["verify"] = {"flagged": int(verify.sum()), "true_positives": int(y[verify].sum())}
    for key in ("percentile", "fisher_info", "disagreement", "acquisition"):
        if rows[0].get(key) is None:
            continue
        score = np.array([r[key] for r in rows])
        target = y if key == "percentile" else error
        top = score >= np.quantile(score, 0.9)
        result["signals"][key] = {"target": "positive" if key == "percentile" else "prediction error",
                                     "auroc": roc_auc_score(target, score), "ap": average_precision_score(target, score),
                                     "top_decile_size": int(top.sum()), "top_decile_rate": float(target[top].mean())}
    return result


def paired_interval(y, old, new, sites):
    groups = [np.flatnonzero(sites == host) for host in np.unique(sites)]
    rng = np.random.default_rng(SEED)
    delta = defaultdict(list)
    for _ in range(1000):
        indices = np.concatenate([groups[i] for i in rng.integers(len(groups), size=len(groups))])
        target, before, after = y[indices], old[indices], new[indices]
        delta["ap"].append(average_precision_score(target, after) - average_precision_score(target, before))
        delta["accuracy"].append(np.mean((after >= 0.5) == target) - np.mean((before >= 0.5) == target))
        delta["log_loss"].append(log_loss(target, after) - log_loss(target, before))
    return {name: np.quantile(draws, (0.025, 0.975)).tolist() for name, draws in delta.items()}


def near_duplicates(pages):
    """Flag cross-fold pairs with at least 80% Jaccard similarity in character 5-grams."""
    texts = [page.text for page in pages]
    folds = np.array([p.fold for p in pages])
    vectors = HashingVectorizer(analyzer="char", ngram_range=(5, 5), binary=True, alternate_sign=False,
                                n_features=2**20).transform(texts)
    # Screen by approximate cosine before the more expensive exact Jaccard check.
    similar = (vectors @ vectors.T).toarray() >= 0.78
    rows = np.zeros(len(pages), dtype=bool)
    pairs = 0
    for a, b in np.argwhere(np.triu(similar, k=1) & (folds[:, None] != folds)):
        left = {texts[a][i:i + 5] for i in range(len(texts[a]) - 4)}
        right = {texts[b][i:i + 5] for i in range(len(texts[b]) - 4)}
        if len(left & right) >= 0.8 * len(left | right):
            rows[a] = rows[b] = True
            pairs += 1
    return rows, pairs


def summarize(directory: Path, baseline: str, candidate: str) -> dict:
    pages = load_pages()
    expected = [(p.url_id, p.fold, p.y) for p in pages]
    y = np.array([p.y for p in pages])
    strata = np.array([p.stratum for p in pages])
    sites = np.array([p.apex for p in pages])
    result = {"pages": len(pages), "positives": int(y.sum()), "sites": len(np.unique(sites)),
              "hard_set_sha256": hashlib.sha256(HARD_SET.read_bytes()).hexdigest(),
              "folds_sha256": hashlib.sha256(json.dumps(expected).encode()).hexdigest(), "models": {}}
    final = {}
    versions = dict.fromkeys(("0b1242a", "8e6b8a6", baseline, candidate))
    paths = [directory / f"{name}.jsonl" for name in versions]
    for path in (*paths, *sorted((directory / "classifiers").glob("*.jsonl"))):
        data = defaultdict(list)
        with path.open() as source:
            for row in map(json.loads, source):
                data[row["budget"]].append(row)
        curve = {}
        for budget, rows in data.items():
            rows.sort(key=lambda r: r["url_id"])
            if [(r["url_id"], r["fold"], r["y"]) for r in rows] != expected:
                raise ValueError(f"incomplete or inconsistent split in {path}, {budget=}")
            scored = np.array([r["p"] is not None for r in rows])
            p = np.array([r["p"] for r in rows if r["p"] is not None])
            curve[budget] = {"scored": int(scored.sum()), **classification(y[scored], p)}
            if budget == "all":
                if not scored.all():
                    raise ValueError("paired comparison requires complete scores")
                final[path.stem] = p
                result["models"][path.stem] = {"diagnostics": signal_diagnostics(rows)}
        result["models"][path.stem]["budgets"] = curve
    result["paired_95ci_candidate_minus_baseline"] = paired_interval(y, final[baseline], final[candidate], sites)
    duplicate, pairs = near_duplicates(pages)
    result["near_duplicate_sensitivity"] = {
        "pairs": pairs, "pages": int(sum(duplicate)), "positives": int(y[duplicate].sum()),
        "after_excluding": {model: classification(y[~duplicate], final[model][~duplicate])
                            for model in (baseline, candidate)}}
    p = final[candidate]
    result["random_stratum"] = {
        "n": int(np.sum(strata == "uniform_unlabeled")), "positives": int(y[strata == "uniform_unlabeled"].sum()),
        "mean_p": float(p[strata == "uniform_unlabeled"].mean()),
        "flagged": int(np.sum(p[strata == "uniform_unlabeled"] >= 0.5))}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--baseline", default="2589482")
    parser.add_argument("--candidate", default="worktree")
    args = parser.parse_args()
    result = summarize(args.directory, args.baseline, args.candidate)
    print(json.dumps(result, indent=2, allow_nan=False))
