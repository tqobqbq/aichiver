"""Smoke test of the real static encoder; it needs the downloaded model files."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from aichiver.config import Settings
from aichiver.learning.page_model import PageEncoder

pytestmark = pytest.mark.integration


def test_real_encoder_embeds_multilingual_text_without_512_token_truncation() -> None:
    model_dir = Path(Settings().page_encoder_dir)
    if not (model_dir / "config.json").is_file():
        pytest.skip(f"page encoder files are not downloaded to {model_dir}")
    encoder = PageEncoder(model_dir)

    topic = encoder.encode("マリア様がみてる 福沢祐巳と小笠原祥子の物語。リリアン女学園。")
    other = encoder.encode("Quarterly earnings of the semiconductor industry rose sharply.")
    empty = encoder.encode("")

    assert topic.shape == (encoder.dimension,)
    assert np.linalg.norm(topic) == pytest.approx(1.0)
    assert np.linalg.norm(other) == pytest.approx(1.0) and not np.allclose(topic, other)
    assert np.isfinite(empty).all() and not empty.any()

    # Long Japanese text beyond 512 tokens must still influence the embedding (no truncation at ~650 chars)
    prefix = "一般的なニュース記事の本文が続きます。" * 120  # ~2,160 Japanese chars (>1,000 tokens)
    long_plain = encoder.encode(prefix)
    long_late_topic = encoder.encode(prefix + "マリア様がみてる 福沢祐巳 小笠原祥子 リリアン女学園 山百合会" * 10)
    assert not np.allclose(long_plain, long_late_topic)
