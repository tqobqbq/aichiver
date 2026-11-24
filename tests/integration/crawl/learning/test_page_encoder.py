"""Smoke test of the real static encoder; it needs the downloaded model files."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from aichiver.config import Settings
from aichiver.learning.page_model import PageEncoder

pytestmark = pytest.mark.integration


def test_real_encoder_embeds_multilingual_text_and_zeroes_unknown_text() -> None:
    model_dir = Path(Settings().page_encoder_dir)
    if not (model_dir / "config.json").is_file():
        pytest.skip(f"page encoder files are not downloaded to {model_dir}")
    encoder = PageEncoder(model_dir)

    topic = encoder.raw_features("マリア様がみてる 福沢祐巳と小笠原祥子の物語。リリアン女学園。", 4.0)
    other = encoder.raw_features("Quarterly earnings of the semiconductor industry rose sharply.", 0.0)
    empty = encoder.raw_features("", 0.0)

    assert topic.shape == (encoder.dimension + 1,)
    assert np.linalg.norm(topic[:-1]) == pytest.approx(1.0)
    assert np.linalg.norm(other[:-1]) == pytest.approx(1.0) and not np.allclose(topic[:-1], other[:-1])
    assert topic[-1] == pytest.approx(3 * np.log1p(4.0))
    assert np.isfinite(empty).all() and not empty.any()
