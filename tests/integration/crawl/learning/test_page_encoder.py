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


def test_default_topic_uses_the_pretrained_model_before_receiving_live_labels(tmp_path) -> None:
    from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
    from aichiver.crawl.learning.runtime import (
        PRETRAINED_MODEL,
        build_coordinator_learning_runtime,
    )
    from aichiver.learning.topic.features import extract_vocabulary_page_features
    from aichiver.learning.topic.profile import load_topic_profile

    settings = Settings(topic_profile_path="config/topic-profile.json")
    model_dir = Path(settings.page_encoder_dir)
    if not (model_dir / "config.json").is_file():
        pytest.skip(f"page encoder files are not downloaded to {model_dir}")
    profile = load_topic_profile(settings)
    matcher = TopicKeywordMatcherRuntime(profile)
    # A previous-generation file must neither disable the new model nor overwrite the seed.
    previous = tmp_path / "page-model.npz"
    previous.write_bytes(b"old format")
    runtime = build_coordinator_learning_runtime(
        checkpoint_dir=tmp_path, checkpoint_every_updates=2, encoder_dir=model_dir, keyword_matcher=matcher,
    )
    try:
        assert runtime.enabled and runtime.pretrained_path == PRETRAINED_MODEL
        counts = runtime.status_snapshot()["model"]["target_counts"]
        assert counts == {"direct": 1622, "strong_given_direct": 86, "discovery": 1601}
        evidence = extract_vocabulary_page_features(
            "<main>作品名目録。今までの読書記録と感想の一覧です。作品名を選んでください。"
            f"<a href='/detail'>{profile.canonical_name}</a> 新刊とその他の作品</main>",
            matcher.snapshot(),
        )
        score = runtime.predict_page(evidence)
        assert score.available and score.value > 0.5
        assert 0 < score.strong < score.weak < score.value
        assert 0 < score.discovery < 1
        assert score.expected_value == pytest.approx(score.strong + 0.4 * score.weak)
    finally:
        runtime.close()
    assert previous.read_bytes() == b"old format"
    assert not runtime.checkpoint_path.exists()
