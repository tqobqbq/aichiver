from dataclasses import replace
from types import SimpleNamespace

import pytest

from aichiver.db.enums import PageDiscoveryLabel

from site_package_sdk import FeatureVector, FetchedResponse

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.crawl.frontier.fast_feedback import FastFeedbackTicket
from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.crawl.learning.providers import PageLabelChoice, human_page_label_decision
from aichiver.crawl.learning.review import TopicReviewService
from aichiver.crawl.learning.runtime import CoordinatorLearningRuntime
from aichiver.crawl.learning.stream import FastFeedbackLearner
from aichiver.db.models import GetUrl, GetUrlState, SiteAiPackage, TopicPageLabelRecord
from aichiver.learning.discovery.features import FeatureNamespace
from aichiver.learning.discovery.link_features import link_feature_index
from aichiver.learning.discovery.policy import LearningMode, load_topic_learning_policy
from aichiver.learning.model.checkpoint import FamilyCheckpointStore
from aichiver.learning.model.families import ModelFamilies, ModelFamilyName
from aichiver.learning.topic.profile import TopicProfile, TopicSeedUrl
from aichiver.packages.context.archive import DirectArchive


def test_real_fast_capture_online_label_correction_and_checkpoint_without_replay(postgres_session_factory, tmp_path):
    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)
    response = FetchedResponse(
        requested_url="https://stream.example/page", request_method="GET",
        request_body=None, request_content_type=None,
        body=b"<article><p>Multilingual tokenization discovers domain phrases through streaming text and learns useful language boundaries.</p></article>",
        status_code=200, content_type="text/html", final_url="https://stream.example/page",
    )
    with postgres_session_factory() as db:
        db.add(SiteAiPackage(id=0))
        db.flush()
        capture = DirectArchive(db, storage=storage).store(response).capture
        url_id = db.query(GetUrl.id).scalar()
        db.commit()
    profile = TopicProfile(
        canonical_name="tokenization", aliases=(), transliterations=(), negative_terms=(),
        seed_urls=(TopicSeedUrl("https://stream.example/page"),), approved_terms=(),
    )
    matcher = TopicKeywordMatcherRuntime(profile, checkpoint_path=tmp_path / "lexicon.json")
    store = FamilyCheckpointStore(tmp_path / "models")
    runtime = CoordinatorLearningRuntime(
        policy=replace(load_topic_learning_policy(), mode=LearningMode.TRAINING),
        checkpoint_store=store, families=ModelFamilies.fresh(), checkpoint_every_updates=1,
        keyword_matcher_snapshot=matcher.snapshot,
    )
    review = TopicReviewService(storage=storage)
    provider = SimpleNamespace(label=lambda req: human_page_label_decision(PageLabelChoice.WEAK))
    learner = FastFeedbackLearner(
        learning=runtime, matcher=matcher, review=review, sessions=postgres_session_factory,
        provider=provider, checkpoint_path=tmp_path / "sampling.json",
    )
    runtime.bind_stream_learning(observer=learner.observe_fast, lexicon=matcher)
    matcher.bind_terms_changed(runtime.sync_lexicon_features)
    review.bind_online_label(learner.observe_label)
    try:
        indices = (link_feature_index(FeatureNamespace.ANCHOR, "tokenization"),)
        direct, expansion, discovery = runtime.predict_links_batch((FeatureVector(indices),))[0]
        ticket = FastFeedbackTicket(url_id, indices, direct, expansion, discovery_prediction=discovery)
        learner.observe_fast(ticket, None, capture.id)
        learner._queue.join()
        assert runtime.families.page_direct.update_counter == 1
        assert runtime.families.html_link_direct.update_counter == 1
        assert matcher.to_payload()["observations"] == 1
        with postgres_session_factory() as db:
            assert db.get(GetUrlState, url_id).learning_capture_id == capture.id
            assert db.query(TopicPageLabelRecord).count() == 1
            features = review.page_features(db, url_id=url_id, vocabulary=matcher.snapshot())
            review.record_page_label(
                db, url_id=url_id, features=features,
                decision=human_page_label_decision(PageLabelChoice.STRONG),
                expected_capture_id=capture.id,
            )
            assert db.query(TopicPageLabelRecord).count() == 1
        assert runtime.families.page_direct.update_counter == 2
        assert matcher.to_payload()["observations"] == 2
        # A later ordinary capture can be reviewed, but contributes no new training.
        with postgres_session_factory() as db:
            ordinary = DirectArchive(db, storage=storage).store(replace(response, body=response.body + b" ordinary")).capture
            db.commit()
            features = review.page_features(db, url_id=url_id, vocabulary=matcher.snapshot())
            review.record_page_label(
                db, url_id=url_id, features=features,
                decision=human_page_label_decision(PageLabelChoice.IRRELEVANT),
                expected_capture_id=ordinary.id,
            )
        assert runtime.families.page_direct.update_counter == 2
        assert matcher.to_payload()["observations"] == 2
    finally:
        learner.close()
        runtime.close()
    restored = store.load_family(ModelFamilyName.PAGE_DIRECT)
    assert restored.update_counter == 2
    restored_words = TopicKeywordMatcherRuntime(profile, checkpoint_path=tmp_path / "lexicon.json")
    assert restored_words.to_payload()["observations"] == 2


@pytest.mark.parametrize("discovery_label", tuple(PageDiscoveryLabel))
def test_real_discovery_only_feedback_never_trains_direct_or_one_hop(postgres_session_factory, tmp_path, discovery_label):
    storage = LocalArtifactStorage(tmp_path / 'artifacts', packfile_max_bytes=1 << 20)
    response = FetchedResponse(
        requested_url='https://index.example/topic', request_method='GET', request_body=None,
        request_content_type=None, status_code=200, content_type='text/html', final_url='https://index.example/topic',
        body=b'<nav><a href="part1">Topic fan fiction archive and related reading directory</a> '
             b'<a href="part2">More topic stories and character discussion links</a></nav>',
    )
    with postgres_session_factory() as db:
        db.add(SiteAiPackage(id=0)); db.flush()
        capture = DirectArchive(db, storage=storage).store(response).capture
        url_id = db.query(GetUrl.id).scalar(); db.commit()
    store = FamilyCheckpointStore(tmp_path / 'models')
    runtime = CoordinatorLearningRuntime(
        policy=replace(load_topic_learning_policy(), mode=LearningMode.ACTIVE),
        checkpoint_store=store, families=ModelFamilies.fresh(), checkpoint_every_updates=1,
    )
    review = TopicReviewService(storage=storage)
    learner = FastFeedbackLearner(
        learning=runtime, matcher=None, review=review, sessions=postgres_session_factory,
        provider=SimpleNamespace(label=lambda request: human_page_label_decision(
            PageLabelChoice.ABSTAIN, discovery=discovery_label,
        )), checkpoint_path=tmp_path / 'sampling.json',
    )
    try:
        indices = (link_feature_index(FeatureNamespace.ANCHOR, 'topic archive'),)
        direct, expansion, discovery = runtime.predict_links_batch((FeatureVector(indices),))[0]
        ticket = FastFeedbackTicket(url_id, indices, direct, expansion, discovery_prediction=discovery)
        learner.observe_fast(ticket, None, capture.id); learner._queue.join()
        assert learner.status_snapshot()['state'] == 'ready'
        known = discovery_label is not PageDiscoveryLabel.UNKNOWN
        assert runtime.families.html_link_discovery.update_counter == int(known)
        assert runtime.families.page_direct.update_counter == 0
        assert runtime.families.html_link_direct.update_counter == 0
        assert runtime.families.html_link_one_hop_expansion.update_counter == 0
        with postgres_session_factory() as db:
            label = db.query(TopicPageLabelRecord).one_or_none()
            state = db.get(GetUrlState, url_id)
            assert state.topic_score == 0 and state.one_hop_score is None
            if known:
                assert label.label is None and label.discovery is discovery_label
                assert label.capture_id == capture.id
                assert state.score == (50 if discovery_label is PageDiscoveryLabel.USEFUL else 0)
            else:
                assert label is None and state.discovery_score is None
    finally:
        learner.close(); runtime.close()
    assert store.load_family(ModelFamilyName.HTML_LINK_DISCOVERY).update_counter == int(known)
