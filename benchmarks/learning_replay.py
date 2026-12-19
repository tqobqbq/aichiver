"""Replay a production revision on the same labelled pages and independent background."""

from __future__ import annotations

import argparse
import gzip
import io
import json
import math
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import asdict
from functools import lru_cache
from html import escape
from pathlib import Path

import numpy as np

from benchmarks.learning_dataset import ARCHIVE, ROOT, SEED, load_pages


def memoize_historical_background(evidence, texts):
    """Accelerate the v3 replay's repeated exact searches without changing reservoir membership."""
    corpus = tuple(dict.fromkeys(texts))
    original_hits = evidence.TermCandidateEvidence._bg_host_hits
    original_matches = evidence.matched_terms
    boundaries = lru_cache(maxsize=len(corpus))(evidence._term_boundaries)
    # term_spans mutates the returned boundary flags for Latin compounds.
    evidence._term_boundaries = lambda text: boundaries(text).copy()

    @lru_cache(maxsize=65536)
    def single_match(page, term):
        return bool(original_matches(page, (term,)))

    def matches(page, terms):
        if isinstance(terms, tuple) and len(terms) == 1:
            return set(terms) if single_match(page, terms[0]) else set()
        return original_matches(page, terms)

    evidence.matched_terms = matches

    @lru_cache(maxsize=8192)
    def posting(term):
        return tuple(page for page in corpus if term in page)

    def hits(self, term, state, **counts):
        if getattr(self, "_replay_version", None) != self._bg_version:
            self._replay_version = self._bg_version
            self._replay_slots = {}
            for i, (host, page) in enumerate(self._bg_pages):
                self._replay_slots.setdefault(page, []).append((i, host, page))
        # The original matcher can stop early. Preserve positions, duplicate
        # pages and each host exactly as they were in the current reservoir.
        slots = sorted(slot for page in posting(term) for slot in self._replay_slots.get(page, ()))
        full = self._bg_pages
        self._bg_pages = [(host, page) for _, host, page in slots]
        try:
            return original_hits(self, term, state, **counts)
        finally:
            self._bg_pages = full

    evidence.TermCandidateEvidence._bg_host_hits = hits


def run(code: Path, background_path: Path, output_path: Path, *, learn_terms: bool = False) -> None:
    sys.path.insert(0, str(code / "src"))
    from aichiver.keyword_matcher import KeywordMatcherSnapshot
    from aichiver.learning import page_model as pm
    from aichiver.learning.topic.features import extract_vocabulary_page_features

    version = pm.CHECKPOINT_VERSION
    if version >= 4:
        from aichiver.crawl.learning.runtime import prediction_from_score
    if version >= 5:
        from aichiver.learning.page_targets import PageTargets
        from aichiver.learning.topic.sections import section_features
    pages = load_pages()
    with gzip.open(background_path, "rt") as source:
        background_rows = list(map(json.loads, source))
    background = [row["text"] for row in background_rows]
    texts = background + [p.text for p in pages]
    profile = json.loads((code / "config/topic-profile.json").read_text())
    terms = {k: v for k, v in profile.items() if k != "seed_urls"}
    vocab = KeywordMatcherSnapshot.from_terms(version="benchmark", **terms)
    params = pm.ModelParameters(**json.loads((code / "config/topic-learning-policy.json").read_text())["model"])
    model_dir = ROOT / "data/models/potion-multilingual-128M"
    encoder_args = [model_dir]
    if version == 1:
        all_terms = dict.fromkeys((terms["canonical_name"], *terms["aliases"], *terms["transliterations"], *terms["approved_terms"]))
        encoder_args.append((terms["canonical_name"], " ".join(all_terms)))
    encoder = pm.PageEncoder(*encoder_args)
    # The export contains normalized readable text but drops the original DOM. Use
    # identical single-paragraph markup for all revisions and retain each extractor.
    features = [
        extract_vocabulary_page_features("<article><p>" + escape(text) + "</p></article>", vocab)
        for text in texts
    ]
    if version == 1:
        raw = [encoder.raw_features(f.readable_text, f.keyword_score) for f in features]
    else:
        embed = np.concatenate([encoder.embed([f.readable_text for f in features[i:i + 32]])
                                for i in range(0, len(texts), 32)])
        if version == 2:
            raw = [np.append(e, 3 * math.log1p(f.keyword_score)) for e, f in zip(embed, features, strict=True)]
        else:
            scalars = [f.scalar_features() for f in features]
            sparse = [pm.fast_sparse_hash(f.readable_text, confirmed_terms=vocab.confirmed_dictionary) for f in features]
    sections = [
        {"sections": section_features(f.label_text or f.readable_text, vocab)} if version >= 5 else {}
        for f in features
    ]
    dim = encoder.dimension
    del encoder
    offset = len(background)
    background_apex = {}
    if learn_terms:
        if version < 3:
            raise ValueError("This comparison needs the two-view model and adaptive term dictionary")
        from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
        from aichiver.learning.topic.profile import TopicProfile
        if version == 3:
            from aichiver.learning.topic import term_evidence
            from aichiver.learning.topic.term_proposals import prepare_text
            observation_chars = term_evidence.EvidenceParameters().observation_chars
            memoize_historical_background(term_evidence, (prepare_text(text, observation_chars) for text in (
                *background, *(f.readable_text for f in features[offset:]))))
        wanted = {row["url_id"] for row in background_rows}
        with (ARCHIVE / "graph-nodes.jsonl").open() as nodes:
            background_apex = {r["url_id"]: r["apex"] for r in map(json.loads, nodes) if r["url_id"] in wanted}
    host_id = {h: i for i, h in enumerate(sorted({p.apex for p in pages} | set(background_apex.values())))}
    train_order = np.random.default_rng(SEED).permutation(len(pages))
    arms = ("value", "random", "audit")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    vocabularies = {}
    with output_path.open("w") as output:
        for fold in range(5):
            matcher = None
            if learn_terms:
                matcher = TopicKeywordMatcherRuntime(TopicProfile(**profile))
                for row in background_rows:
                    matcher.observe_background(row["text"], apex_key=host_id[background_apex[row["url_id"]]])

            def lexical_views(j, matcher=matcher):
                if matcher is None:
                    return scalars[j], sparse[j]
                current = matcher.snapshot()
                f = features[j]
                updated = extract_vocabulary_page_features("<article><p>" + escape(texts[j]) + "</p></article>", current)
                if version >= 5:
                    return updated.scalar_features(), sparse[j]
                return updated.scalar_features(), pm.fast_sparse_hash(f.readable_text, confirmed_terms=current.confirmed_dictionary)

            train = [i for i in train_order if pages[i].fold != fold and features[offset + i].has_sufficient_label_evidence]
            test = [i for i, p in enumerate(pages) if p.fold == fold]
            if version == 1:
                model = pm.PageModel(len(raw[0]), params)
                for value in raw[:offset]:
                    model.score(value, observe=True)
            elif version == 2:
                model = pm.PageModel(embed[:offset], params, arms)
            else:
                model = pm.PageModel(dim, params, arms)
                for j in range(offset):
                    if version == 3:
                        model.observe_unlabeled(embed[j], sparse[j])
                    else:
                        model.observe_unlabeled(embed[j], sparse[j], scalars=scalars[j], **sections[j])
            budgets = {0: "0", 50: "50", 200: "200", 400: "400", len(train): "all"}
            for n in range(len(train) + 1):
                if n in budgets:
                    for i in test:
                        j = offset + i
                        if not features[j].has_sufficient_label_evidence:
                            scores = {"p": None, "percentile": None}
                        elif version == 1:
                            scores = asdict(model.score(raw[j], observe=False))
                        elif version == 2:
                            scores = asdict(model.score(raw[j]))
                        else:
                            sc, sp_vec = lexical_views(j)
                            score = model.score(embed[j], sc, sparse_vec=sp_vec, **sections[j])
                            scores = asdict(score)
                            if version >= 4:
                                prediction = prediction_from_score(score)
                                scores.update(verify=prediction.verify, acquisition=prediction.acquisition)
                        row = dict(url_id=pages[i].url_id, fold=fold, y=pages[i].y,
                                   budget=budgets[n], labels=n, **scores)
                        print(json.dumps(row, allow_nan=False), file=output)
                if n == len(train):
                    break
                i = train[n]
                p = pages[i]
                j = offset + i
                # Only the uniformly drawn unlabelled stratum is a valid sample of
                # unlabelled traffic. Other strata use the targeted arm.
                arm = "random" if p.stratum == "uniform_unlabeled" else "value"
                if version == 1:
                    model.score(raw[j], observe=True)
                    model.update(raw[j], p.y)
                elif version == 2:
                    model.update(raw[j], p.y, arm)
                else:
                    sc, sp_vec = lexical_views(j)
                    if version == 3:
                        model.observe_unlabeled(embed[j], sp_vec)
                    else:
                        model.observe_unlabeled(embed[j], sp_vec, scalars=sc, **sections[j])
                    target = PageTargets(p.y, None, None) if version >= 5 else p.y
                    model.update(embed[j], sc, target, arm, sparse_vec=sp_vec, apex_key=host_id[p.apex], **sections[j])
                    if matcher is not None:
                        matcher.observe_background(features[j].readable_text, apex_key=host_id[p.apex])
                        matcher.observe_term_label(features[j].readable_text, "strong" if p.y else "irrelevant",
                                                  apex_key=host_id[p.apex])
            if matcher is not None:
                vocabularies[fold] = asdict(matcher.snapshot())
            output.flush()
            print(f"fold {fold}: {len(train)} labels, {len(test)} held out", flush=True)
    if learn_terms:
        output_path.with_suffix(".vocabulary.json").write_text(json.dumps(vocabularies, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="worktree")
    parser.add_argument("--background", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--learn-terms", action="store_true", help="Feed each training label through the live keyword learner")
    args = parser.parse_args()
    if args.revision == "worktree":
        run(ROOT, args.background, args.out, learn_terms=args.learn_terms)
    else:
        with tempfile.TemporaryDirectory() as temp:
            archive = subprocess.check_output(["git", "-C", str(ROOT), "archive", args.revision, "src", "config"])
            with tarfile.open(fileobj=io.BytesIO(archive)) as source:
                source.extractall(temp, filter="data")
            run(Path(temp), args.background, args.out, learn_terms=args.learn_terms)


if __name__ == "__main__":
    main()
