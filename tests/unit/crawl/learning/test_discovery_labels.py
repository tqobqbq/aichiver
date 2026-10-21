from dataclasses import replace

import pytest

from site_package_sdk import FeatureVector, LearningPrediction
from tests.helpers.learning_features import link_features

from aichiver.admission import assess_admission_values
from aichiver.crawl.frontier.fast_feedback import FastFeedbackTicket
from aichiver.crawl.learning.review import TopicReviewService
from aichiver.crawl.learning.runtime import CoordinatorLearningRuntime
from aichiver.db.enums import PageDiscoveryLabel, TopicPageLabel
from aichiver.db.models import GetUrlState, TopicPageLabelRecord
from aichiver.learning.discovery.policy import LearningMode, load_topic_learning_policy
from aichiver.learning.model.checkpoint import FamilyCheckpointStore
from aichiver.learning.model.families import ModelFamilies
from aichiver.packages.context.urls import _prediction_total


@pytest.mark.parametrize("label", tuple(PageDiscoveryLabel))
def test_discovery_label_trains_only_its_own_head_and_unknown_has_no_target(tmp_path, label):
    runtime = CoordinatorLearningRuntime(
        policy=replace(load_topic_learning_policy(), mode=LearningMode.ACTIVE),
        checkpoint_store=FamilyCheckpointStore(tmp_path), families=ModelFamilies.fresh(),
        checkpoint_every_updates=1,
    )
    features = FeatureVector(link_features(1, 3))
    direct, expansion, discovery = runtime.predict_links_batch((features,))[0]
    ticket = FastFeedbackTicket(7, features.indices, direct, expansion, discovery_prediction=discovery)
    try:
        assert runtime.record_link_discovery(ticket, label) is (label is not PageDiscoveryLabel.UNKNOWN)
        assert runtime.families.page_direct.update_counter == 0
        assert runtime.families.html_link_direct.update_counter == 0
        assert runtime.families.html_link_one_hop_expansion.update_counter == 0
        assert runtime.families.html_link_discovery.update_counter == int(label is not PageDiscoveryLabel.UNKNOWN)
        predicted = runtime.predict_links_batch((features,))[0][2]
        if label is PageDiscoveryLabel.USEFUL:
            assert predicted.expected_value > discovery.expected_value
        elif label is PageDiscoveryLabel.NOT_USEFUL:
            assert predicted.expected_value < discovery.expected_value
        else:
            assert predicted == discovery
    finally:
        runtime.close()


def _prediction(value, trust=1):
    return LearningPrediction(value, trust, trust, "lineage", 1, "test", 0)


def test_trusted_discovery_opens_admission_without_inventing_one_hop_reward():
    direct, expansion = _prediction(0.05), _prediction(0.9)
    cold = _prediction_total(direct, expansion, _prediction(1, trust=0), expansion_active=False)
    useless = _prediction_total(direct, expansion, _prediction(0), expansion_active=False)
    useful = _prediction_total(direct, expansion, _prediction(1), expansion_active=False)
    assert cold == useless == (pytest.approx(0.05), 1)
    assert useful == (pytest.approx(0.525), 1)
    assert expansion.expected_value == 0.9
    kwargs = dict(threshold=0.5, floor=0.1, cold_exploration=0.3, mature_exploration=0.02,
                  learning_available=True, exploration_bonus=0.3)
    low = assess_admission_values(**kwargs, predicted_total=useless[0], trust=useless[1])
    high = assess_admission_values(**kwargs, predicted_total=useful[0], trust=useful[1])
    assert low.probability == 0.02
    assert high.probability == 1.0


def test_discovery_only_label_affects_scheduling_but_never_marks_page_related():
    state = GetUrlState(url_id=7, score=0, topic_score=0, one_hop_score=None, uncertainty=70, score_version=0)
    label = TopicPageLabelRecord(label=None, discovery=PageDiscoveryLabel.USEFUL)
    TopicReviewService._apply_authoritative_page_label(state, label)
    assert state.topic_score == 0
    assert state.one_hop_score is None
    assert state.discovery_score == 100
    assert state.score == 50
    assert state.score_version == 1

    label.label = TopicPageLabel.STRONG
    label.discovery = PageDiscoveryLabel.NOT_USEFUL
    TopicReviewService._apply_authoritative_page_label(state, label)
    assert state.score == state.topic_score == 100
    assert state.discovery_score == 0
    assert state.one_hop_score is None


@pytest.mark.parametrize(("label", "topic_score", "one_hop_score", "expected_score"), [
    (None, 20, None, 20),
    (TopicPageLabel.IRRELEVANT, 20, None, 0),
    (TopicPageLabel.WEAK, 20, None, 40),
    (TopicPageLabel.IRRELEVANT, 20, 60, 60),
])
def test_unknown_discovery_clears_previous_capture_value_and_recomputes_priority(
    label, topic_score, one_hop_score, expected_score,
):
    state = GetUrlState(
        url_id=7, score=90, topic_score=topic_score, one_hop_score=one_hop_score,
        uncertainty=70, score_version=0,
    )
    row = TopicPageLabelRecord(label=None, discovery=PageDiscoveryLabel.USEFUL)
    TopicReviewService._apply_authoritative_page_label(state, row)
    assert state.discovery_score == 100
    assert state.score > expected_score

    row.label = label
    row.discovery = PageDiscoveryLabel.UNKNOWN
    TopicReviewService._apply_authoritative_page_label(state, row)

    assert state.discovery_score is None
    assert state.score == expected_score
    assert state.one_hop_score == one_hop_score
    assert state.uncertainty == 70
    assert state.score_version == 2
