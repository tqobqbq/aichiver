from __future__ import annotations

import math

import numpy as np
import pytest
from scipy import sparse
from scipy.special import expit

from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.page_targets import (
    SPARSE_DIM,
    PageRegressions,
    PageTargets,
    dense_features,
)
from aichiver.learning.topic.features import SCALAR_FEATURE_COUNT
from aichiver.learning.topic.sections import SECTION_FEATURE_COUNT, section_features


def test_section_hits_distinguish_sidebar_links_from_page_links_without_removing_either() -> None:
    base = KeywordMatcherSnapshot(version="test", primary_terms=("rosarium",), approved_terms=("lily",))
    text = (
        "Title: Rosarium\nDescription: lily\n"
        "A short essay on lily. <a>Rosarium</a>\n[NAV]\n<a>Rosarium</a> lily\n[/NAV]"
    )
    x = section_features(text, base)
    assert x.shape == (39,)
    assert 0 < x[0] < 1 and 0 < x[1] < 1 and x[2] == pytest.approx(math.log(2) / 3)
    # title/description, prose, page links, navigation
    groups = x[3:].reshape(4, 9)
    assert groups[:, 3].tolist() == [1, 0, 1, 1]
    assert groups[:, 7].tolist() == [1, 1, 0, 1]
    assert not section_features("", base).any()


@pytest.mark.parametrize(("label", "discovery", "targets"), [
    ("strong", "useful", (1, 1, 1)), ("weak", "not_useful", (1, 0, 0)),
    ("irrelevant", "useful", (0, np.nan, 1)), ("abstain", "not_useful", (np.nan, np.nan, 0)),
    ("abstain", "unknown", (np.nan, np.nan, np.nan)), ("weak", "unknown", (1, 0, np.nan)),
])
def test_each_unknown_is_masked_in_its_own_regression(label, discovery, targets) -> None:
    assert np.array_equal(PageTargets.from_labels(label, discovery).array(), targets, equal_nan=True)


def test_batch_fit_matches_weighted_logistic_first_order_conditions_and_single_page_scores() -> None:
    rng = np.random.default_rng(42)
    n = 18
    embs = rng.normal(size=(n, 4))
    scalars = rng.normal(size=(n, SCALAR_FEATURE_COUNT))
    sections = rng.normal(size=(n, SECTION_FEATURE_COUNT))
    lexical = sparse.csr_matrix((np.ones(n), (np.arange(n), np.arange(n) % 4)), shape=(n, SPARSE_DIM))
    x = dense_features(embs, scalars, sections)
    deltas = np.array([[-4.0, -1.5, -4.0]])
    targets = np.tile([[1, 0, 1], [1, 1, np.nan], [0, np.nan, 0], [np.nan, np.nan, 1], [0, np.nan, 1], [0, np.nan, 0]], (3, 1))
    sw = np.linspace(0.5, 1.5, n)
    model = PageRegressions(4)
    model.fit(x, lexical, targets, sw)
    probabilities = np.stack([model.predict(x[i], {i % 4: 1.0}) for i in range(n)])
    expected = sparse.hstack((
        np.full((n, 1), 2), 2 * embs, scalars, math.sqrt(0.7) * sections, math.sqrt(8) * lexical,
    ), format="csr")
    np.testing.assert_allclose(probabilities, expit(expected @ model.weights.T + deltas))
    np.testing.assert_allclose(probabilities[:, 0], expit(model.reference_logits(x, lexical)))
    gradient = expected.T @ (sw[:, None] * np.nan_to_num(probabilities - targets)) + model.weights.T
    assert np.max(np.abs(gradient)) < 3e-5
