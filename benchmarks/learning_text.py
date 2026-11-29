"""Grouped text-only ablations on the audited crawl. Run with python -m benchmarks.learning_text."""

from __future__ import annotations

import json
from collections import Counter, defaultdict

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, confusion_matrix, log_loss
from tokenizers import Tokenizer, models, pre_tokenizers, trainers

from aichiver.extract.primitives.lexical import lexical_words, normalize_text
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.term_evidence import log_odds_lower_bound, matched_terms
from aichiver.learning.topic.term_proposals import propose, sparse_lexical_tokens
from benchmarks.learning_dataset import ROOT, load_pages


def fit_lexical(train_docs, train_y, test_docs):
    vectorizer = TfidfVectorizer(analyzer=list, sublinear_tf=True, min_df=2)
    train_x = vectorizer.fit_transform(train_docs)
    classifier = LogisticRegression(C=10, solver="liblinear", random_state=0)
    classifier.fit(train_x, train_y)
    return classifier.predict_proba(vectorizer.transform(test_docs))[:, 1]


def rank_terms(pages, positions, candidates, texts, fixed):
    """Compare raw positive frequency and conservative host-rate contrast on identical proposals."""
    pos_hosts, neg_hosts = defaultdict(set), defaultdict(set)
    classes = [set(), set()]
    positive_pages = Counter()
    discovered = defaultdict(set)
    for i in positions:
        if pages[i].y:
            for term in candidates[i]:
                discovered[term].add(pages[i].apex)
    eligible = sorted(t for t, hosts in discovered.items() if len(hosts) >= 2 and t not in fixed)
    for i in positions:
        p = pages[i]
        classes[p.y].add(p.apex)
        host_hits = pos_hosts if p.y else neg_hosts
        matches = matched_terms(texts[i], eligible)
        for term in matches:
            host_hits[term].add(p.apex)
        if p.y:
            positive_pages.update(matches)
    frequency = sorted(eligible, key=lambda t: -positive_pages[t])[:24]
    contrasts = {t: log_odds_lower_bound(len(pos_hosts[t]), len(classes[1]), len(neg_hosts[t]), len(classes[0]))
                 for t in eligible}
    ranked = sorted((t for t in eligible if contrasts[t] > 0), key=lambda t: -contrasts[t])
    diverse = []
    for t in ranked:
        if any((t in peer or peer in t) and len(pos_hosts[t] & pos_hosts[peer]) >=
               0.9 * min(len(pos_hosts[t]), len(pos_hosts[peer])) for peer in diverse):
            continue
        diverse.append(t)
        if len(diverse) == 24:
            break
    return {"positive_df": frequency, "host_log_odds": ranked[:24], "host_log_odds_pruned": diverse}


def summarize(labels, values):
    tn, fp, fn, tp = confusion_matrix(labels, np.asarray(values) >= 0.5).ravel().tolist()
    return {"ap": round(float(average_precision_score(labels, values)), 5),
            "log_loss": round(float(log_loss(labels, values)), 5), "tp": tp, "fp": fp, "tn": tn, "fn": fn}


def evaluate():
    pages = load_pages()
    y = np.array([p.y for p in pages])
    folds = np.array([p.fold for p in pages])
    texts = [normalize_text(p.text[:4096]) for p in pages]
    profile = json.loads((ROOT / "config/topic-profile.json").read_text())
    base = KeywordMatcherSnapshot.from_terms(version="benchmark", **{
        k: profile[k] for k in ("canonical_name", "aliases", "transliterations", "approved_terms", "negative_terms")
    })
    fixed = (*base.confirmed_dictionary, *base.negative_terms)
    icu = [[w.value for w in lexical_words(t) if len(w.value) >= 2 and not w.value.isdecimal()] for t in texts]
    native = [sparse_lexical_tokens(t) for t in texts]
    seed = [sparse_lexical_tokens(t, confirmed_terms=base.confirmed_dictionary) for t in texts]
    proposals = [{p.term for p in propose(t, confirmed_terms=base.confirmed_dictionary)
                  if len(p.term) >= 2 and any(c.isalpha() for c in p.term)} for t in texts]
    predictions = defaultdict(lambda: np.zeros(len(y)))
    counts = defaultdict(lambda: np.zeros(len(y), dtype=int))
    fold_terms = []
    for fold in range(5):
        train, test = np.flatnonzero(folds != fold), np.flatnonzero(folds == fold)
        keywords = rank_terms(pages, train, proposals, texts, fixed)
        fold_terms.append(keywords)
        for method, terms in keywords.items():
            for i in test:
                counts[method][i] = len(matched_terms(texts[i], terms))
        bpe = Tokenizer(models.BPE(unk_token="[UNK]"))
        bpe.pre_tokenizer = pre_tokenizers.Whitespace()
        bpe.train_from_iterator(
            (texts[i] for i in train),
            trainer=trainers.BpeTrainer(vocab_size=4096, min_frequency=2, special_tokens=["[UNK]"], show_progress=False),
        )
        learned = (*base.confirmed_dictionary, *keywords["host_log_odds_pruned"])
        docs = {
            "icu": icu, "mecab_icu": native, "mecab_icu_profile": seed,
            "bpe_4096": [row.tokens for row in bpe.encode_batch(texts)],
            "mecab_icu_profile_plus_mined": [sparse_lexical_tokens(t, confirmed_terms=learned) for t in texts],
        }
        for method, rows in docs.items():
            predictions[method][test] = fit_lexical([rows[i] for i in train], y[train], [rows[i] for i in test])
    mining = {}
    for method, hits in counts.items():
        tn, fp, fn, tp = confusion_matrix(y, hits > 0).ravel().tolist()
        mining[method] = {"ap_by_number_of_hits": round(float(average_precision_score(y, hits)), 5),
                          "tp": tp, "fp": fp, "tn": tn, "fn": fn}
    return {"n": len(y), "positives": int(y.sum()), "text_classifiers": {
        method: summarize(y, values) for method, values in predictions.items()
    }, "top24_keyword_coverage": mining, "fold_terms": fold_terms}


if __name__ == "__main__":
    print(json.dumps(evaluate(), ensure_ascii=False, indent=2))
