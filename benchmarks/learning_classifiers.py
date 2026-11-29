"""Fit supervised baselines on the shared site-held-out split."""

from __future__ import annotations

import argparse
import json
from html import escape
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.naive_bayes import ComplementNB
from sklearn.preprocessing import StandardScaler

from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.features import extract_vocabulary_page_features
from benchmarks.learning_dataset import ARCHIVE, ROOT, load_pages


def compare(directory: Path) -> None:
    pages = load_pages()
    y = np.array([p.y for p in pages])
    folds = np.array([p.fold for p in pages])
    texts = [p.text[:4096] for p in pages]
    profile = json.loads((ROOT / "config/topic-profile.json").read_text())
    vocab = KeywordMatcherSnapshot.from_terms(version="benchmark", **{k: v for k, v in profile.items() if k != "seed_urls"})
    scalars = np.array([extract_vocabulary_page_features("<article><p>" + escape(p.text) + "</p></article>", vocab).scalar_features()
                        for p in pages])
    models = {"profile-lr": scalars}
    for encoder in ("potion-multi", "e5-base", "ruri-130m", "bge-m3"):
        with np.load(ARCHIVE / f"emb-hard-{encoder}.npz") as vectors:
            by_id = {int(u): i for i, u in enumerate(vectors["url_ids"])}
            emb = np.nan_to_num(vectors["docs"][[by_id[p.url_id] for p in pages]]).astype(float)
        models[encoder + "-profile-lr"] = np.column_stack([emb, scalars])
    result = {name: np.empty(len(y)) for name in (*models, "char-tfidf-lr", "char-tfidf-cnb", "prevalence")}
    for fold in range(5):
        train, test = np.flatnonzero(folds != fold), np.flatnonzero(folds == fold)
        result["prevalence"][test] = y[train].mean()
        for name, x in models.items():
            scale = StandardScaler().fit(x[train])
            # L2 strength is fixed before model comparison. Keep prior variance
            # across the standardized embedding dimensions comparable to production.
            c = 4 / x.shape[1]
            lr = LogisticRegression(C=c, max_iter=250).fit(scale.transform(x[train]), y[train])
            result[name][test] = lr.predict_proba(scale.transform(x[test]))[:, 1]
        vectorizer = TfidfVectorizer(analyzer="char", ngram_range=(3, 3), min_df=2, max_features=40000,
                                     sublinear_tf=True, dtype=np.float32)
        train_x = vectorizer.fit_transform(texts[i] for i in train)
        test_x = vectorizer.transform(texts[i] for i in test)
        result["char-tfidf-lr"][test] = LogisticRegression(C=4, max_iter=250).fit(train_x, y[train]).predict_proba(test_x)[:, 1]
        result["char-tfidf-cnb"][test] = ComplementNB().fit(train_x, y[train]).predict_proba(test_x)[:, 1]
    directory.mkdir(parents=True, exist_ok=True)
    for name, values in result.items():
        with (directory / f"{name}.jsonl").open("w") as output:
            for p, score in zip(pages, values, strict=True):
                print(json.dumps({"url_id": p.url_id, "fold": p.fold, "y": p.y, "p": score, "budget": "all"}), file=output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    compare(parser.parse_args().directory)
