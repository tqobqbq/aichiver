from unittest.mock import Mock

from site_package_sdk import FeatureVector, LearningLineageSnapshot, LearningPrediction

from aichiver.packages.context.parent import OperationLearning, PackageAdmission


def test_lineage_is_frozen_for_one_operation_and_refreshed_for_the_next():
    first = LearningLineageSnapshot()
    second = LearningLineageSnapshot()
    runtime = Mock()
    runtime.status_lineage.side_effect = [first, second]
    operation = OperationLearning(runtime, 12.5)
    assert operation.status_lineage() is first
    assert operation.status_lineage() is first
    runtime.status_lineage.assert_called_once_with(deadline=12.5)
    assert OperationLearning(runtime, None).status_lineage() is second


def test_learning_fails_open_without_or_after_a_failing_owner():
    failing = Mock()
    failing.predict_page.side_effect = RuntimeError("model unavailable")
    failing.predict_links_batch.side_effect = RuntimeError("model unavailable")
    failing.status_lineage.side_effect = RuntimeError("model unavailable")
    for runtime in (None, failing):
        learning = OperationLearning(runtime, None)
        assert learning.predict_page(FeatureVector(())) == LearningPrediction.unavailable()
        assert learning.predict_links_batch([FeatureVector(())]) == [
            (LearningPrediction.unavailable(), LearningPrediction.unavailable(), LearningPrediction.unavailable()),
        ]
        assert learning.status_lineage() == LearningLineageSnapshot()


def test_admission_asks_each_target_once():
    local, foreign = [], []
    admission = PackageAdmission(
        3,
        admit_local=lambda urls: local.append(urls) or [True] * len(urls),
        admit_foreign=lambda package_id, urls: foreign.append((package_id, urls)) or [False],
    )
    assert admission.can_admit_many(package_id=3, urls=["https://a.example/1", "https://a.example/2"]) == [True, True]
    assert admission.can_admit_many(package_id=0, urls=["https://b.example/"]) == [False]
    assert admission.can_admit_many(package_id=0, urls=[]) == []
    assert local == [["https://a.example/1", "https://a.example/2"]]
    assert foreign == [(0, ["https://b.example/"])]
