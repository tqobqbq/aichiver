from __future__ import annotations

import pytest

from aichiver.crawl.learning.label_authority import PAGE_LABEL_TARGETS, page_label_target
from aichiver.db.enums import TopicPageLabel


def test_page_label_targets_are_fixed_and_abstain_is_not_gold() -> None:
    assert PAGE_LABEL_TARGETS == {TopicPageLabel.STRONG: 1.0, TopicPageLabel.WEAK: 0.4, TopicPageLabel.IRRELEVANT: 0.0}
    assert page_label_target("weak") == 0.4
    with pytest.raises(ValueError):
        page_label_target("abstain")
