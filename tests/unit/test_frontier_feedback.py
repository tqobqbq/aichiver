"""Reward shaping for fast-feedback training (graft P2+C)."""

from __future__ import annotations

from webarchiver.application.frontier_feedback import (
    CONTENT_SIGNATURE_WINDOW,
    RecentContentSignatureWindow,
    hub_credit,
    page_quality_evidence,
    quality_factor,
    shaped_training_reward,
    training_reward,
)


def test_training_reward_bands_unchanged() -> None:
    assert training_reward(70) == 1.0
    assert training_reward(40) == 0.4
    assert training_reward(39) == 0.0


def test_quality_factor_defaults_to_one_when_evidence_missing() -> None:
    assert quality_factor(None) == 1.0
    assert quality_factor({}) == 1.0
    assert quality_factor("not-a-dict") == 1.0


def test_quality_factor_discounts_unreadable_and_noisy_pages() -> None:
    assert quality_factor({"is_probably_readable": False, "template_noise_ratio": 0.0}) == 0.4
    assert quality_factor({"is_probably_readable": True, "template_noise_ratio": 0.8}) == 0.6
    assert quality_factor({"is_probably_readable": True, "template_noise_ratio": 0.1}) == 1.0


def test_hub_credit_tiers_and_cap() -> None:
    assert hub_credit(None) == 0.0
    assert hub_credit(0) == 0.0
    assert hub_credit(1) == 0.2
    assert hub_credit(2) == 0.2
    assert hub_credit(3) == 0.4
    assert hub_credit(50) == 0.4  # capped below the 1.0 of a true topical hit


def test_shaped_reward_keyword_stuffed_search_page_is_discounted() -> None:
    reward, components = shaped_training_reward(
        page_topic_score=90,
        page_quality={"is_probably_readable": False, "template_noise_ratio": 0.7},
        relevant_child_count=0,
        duplicate=False,
    )
    assert reward == 0.4
    assert components["topic_reward"] == 1.0
    assert components["quality_factor"] == 0.4


def test_shaped_reward_pure_hub_page_earns_expander_credit() -> None:
    # off-topic-looking hub (score < 40) with relevant children must not train at 0
    reward, components = shaped_training_reward(
        page_topic_score=10,
        page_quality={"is_probably_readable": False, "template_noise_ratio": 0.6},
        relevant_child_count=4,
        duplicate=False,
    )
    assert reward == 0.4
    assert components["hub_credit"] == 0.4


def test_shaped_reward_quality_does_not_discount_hub_credit() -> None:
    reward, _ = shaped_training_reward(
        page_topic_score=0,
        page_quality={"is_probably_readable": False, "template_noise_ratio": 0.9},
        relevant_child_count=1,
        duplicate=False,
    )
    assert reward == 0.2


def test_shaped_reward_duplicate_content_earns_zero() -> None:
    reward, components = shaped_training_reward(
        page_topic_score=100,
        page_quality=None,
        relevant_child_count=10,
        duplicate=True,
    )
    assert reward == 0.0
    assert components["duplicate"] is True


def test_shaped_reward_genuine_article_keeps_full_reward() -> None:
    reward, _ = shaped_training_reward(
        page_topic_score=85,
        page_quality={"is_probably_readable": True, "template_noise_ratio": 0.05},
        relevant_child_count=0,
        duplicate=False,
    )
    assert reward == 1.0


def test_signature_window_flags_same_content_from_other_url_only() -> None:
    window = RecentContentSignatureWindow(capacity=8)

    assert window.seen_from_other_url("sig-a", url_id=1) is False  # first sighting
    assert window.seen_from_other_url("sig-a", url_id=1) is False  # same url revisit
    assert window.seen_from_other_url("sig-a", url_id=2) is True   # mirror url
    assert window.seen_from_other_url("sig-b", url_id=2) is False


def test_signature_window_evicts_oldest_beyond_capacity() -> None:
    window = RecentContentSignatureWindow(capacity=2)
    window.seen_from_other_url("sig-a", url_id=1)
    window.seen_from_other_url("sig-b", url_id=2)
    window.seen_from_other_url("sig-c", url_id=3)  # evicts sig-a

    assert window.seen_from_other_url("sig-a", url_id=99) is False


def test_module_window_singleton_supports_clear() -> None:
    CONTENT_SIGNATURE_WINDOW.clear()
    assert CONTENT_SIGNATURE_WINDOW.seen_from_other_url("sig-x", url_id=1) is False
    assert CONTENT_SIGNATURE_WINDOW.seen_from_other_url("sig-x", url_id=2) is True
    CONTENT_SIGNATURE_WINDOW.clear()
    assert CONTENT_SIGNATURE_WINDOW.seen_from_other_url("sig-x", url_id=2) is False
    CONTENT_SIGNATURE_WINDOW.clear()


def test_page_quality_evidence_is_compact_subset() -> None:
    signal = {
        "is_probably_readable": True,
        "template_noise_ratio": 0.25,
        "content_block_count": 7,
        "useful_text_signature": {"digest": "x" * 64},
        "near_duplicate_signature": {"fingerprint_hex": "f" * 16},
    }
    evidence = page_quality_evidence(signal)
    assert evidence == {
        "profile": "readable-page-quality-v1",
        "is_probably_readable": True,
        "template_noise_ratio": 0.25,
        "content_block_count": 7,
    }
