from __future__ import annotations

import pytest

from tests.helpers.learning_features import link_features, page_features

import aichiver.learning.model.ensemble as ensemble_module
from aichiver.learning.model.ensemble import (
    DEFAULT_MEMBER_COUNT,
    OnlineBootstrapEnsemble,
    bootstrap_multiplicity,
)
from aichiver.learning.model.ftrl import SparseFtrlModel
from aichiver.learning.model.schemas import (
    HTML_LINK_EXTRACTOR_SCHEMA,
    PAGE_EXTRACTOR_SCHEMA,
)


def _member(**hyperparameters: float) -> SparseFtrlModel:
    return SparseFtrlModel(
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        **hyperparameters,
    )


def _member_state(member: SparseFtrlModel) -> tuple[object, ...]:
    return (
        dict(member.z),
        dict(member.n),
        dict(member.feature_observations),
        member.update_count,
        member.correct_count,
        member.absolute_error_sum,
    )


def test_default_ensemble_has_three_homogeneous_members() -> None:
    ensemble = OnlineBootstrapEnsemble.create(
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        bootstrap_phase=2,
    )

    assert ensemble.member_count == DEFAULT_MEMBER_COUNT == 3
    assert len({(m.alpha, m.beta, m.l1, m.l2) for m in ensemble.members}) == 1
    prediction = ensemble.predict(link_features(1))
    assert prediction.mean_expected_value == pytest.approx(0.5)
    assert prediction.member_disagreement == 0.0
    assert prediction.ensemble_agreement == 1.0


@pytest.mark.parametrize("ensemble", (False, True))
@pytest.mark.parametrize("index", (0, 7, page_features(7)[0]))
def test_model_entry_points_reject_unencoded_or_foreign_features(
    ensemble: bool, index: int,
) -> None:
    model = (
        OnlineBootstrapEnsemble.create(feature_schema=HTML_LINK_EXTRACTOR_SCHEMA)
        if ensemble else _member()
    )
    members = model.members if ensemble else (model,)
    before = tuple(_member_state(member) for member in members)

    with pytest.raises(ValueError, match="extractor schema"):
        model.predict((index,))
    with pytest.raises(ValueError, match="extractor schema"):
        model.update((index,), 1.0)

    assert tuple(_member_state(member) for member in members) == before


def test_ensemble_rejects_heterogeneous_members() -> None:
    with pytest.raises(ValueError, match="identical hyperparameters"):
        OnlineBootstrapEnsemble(
            members=(_member(), _member(alpha=0.1)),
            bootstrap_phase=2,
        )


def test_ensemble_rejects_members_with_different_feature_schemas() -> None:
    with pytest.raises(ValueError, match="identical feature schema"):
        OnlineBootstrapEnsemble(
            members=(
                _member(),
                SparseFtrlModel(feature_schema=PAGE_EXTRACTOR_SCHEMA),
            ),
            bootstrap_phase=2,
        )


def test_bootstrap_multiplicity_is_deterministic_and_member_specific() -> None:
    first = tuple(
        bootstrap_multiplicity(3, sample_index=sample, member_index=member)
        for sample in range(16)
        for member in range(3)
    )
    second = tuple(
        bootstrap_multiplicity(3, sample_index=sample, member_index=member)
        for sample in range(16)
        for member in range(3)
    )

    assert first == second
    assert len(set(first)) > 1
    assert all(isinstance(value, int) and value >= 0 for value in first)


def test_update_uses_declared_cyclic_sample_weights() -> None:
    phase = 4
    ensemble = OnlineBootstrapEnsemble.create(
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        bootstrap_phase=phase,
    )
    multiplicities = tuple(
        bootstrap_multiplicity(phase, sample_index=0, member_index=index)
        for index in range(ensemble.member_count)
    )

    ensemble.update(link_features(11), 1.0, sample_weight=2.0)

    assert ensemble.sample_count == 1
    for member, multiplicity in zip(ensemble.members, multiplicities, strict=True):
        assert member.update_count == int(multiplicity > 0)
        if multiplicity:
            assert member.n[link_features(11)[0]] == pytest.approx(float(multiplicity * multiplicity))
            assert member.feature_observations[link_features(11)[0]] == 1
        else:
            assert member.n == {}


def test_zero_weight_does_not_advance_bootstrap_sequence() -> None:
    ensemble = OnlineBootstrapEnsemble.create(
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        bootstrap_phase=7,
    )
    before = tuple(_member_state(member) for member in ensemble.members)

    ensemble.update(link_features(5), 1.0, sample_weight=0.0)

    assert ensemble.sample_count == 0
    assert tuple(_member_state(member) for member in ensemble.members) == before


def test_update_only_predicts_once_per_member_for_its_gradient(monkeypatch) -> None:
    ensemble = OnlineBootstrapEnsemble.create(feature_schema=HTML_LINK_EXTRACTOR_SCHEMA)
    original = SparseFtrlModel._predict_unlocked
    predictions = []

    def predict(member, indices):
        predictions.append(member)
        return original(member, indices)

    def no_confidence(*_args):
        pytest.fail("training must not compute confidence or feature support")

    monkeypatch.setattr(SparseFtrlModel, "_predict_unlocked", predict)
    monkeypatch.setattr(SparseFtrlModel, "_predict_grouped", no_confidence)

    ensemble.update(link_features(5), 1.0)

    assert len(predictions) == ensemble.member_count
    assert all(observed is member for observed, member in zip(predictions, ensemble.members, strict=True))
    predictions.clear()
    ensemble.update(link_features(5), 1.0, sample_weight=0.0)
    assert predictions == []


def test_member_updates_are_transactional_when_a_later_weight_overflows(
    monkeypatch,
) -> None:
    ensemble = OnlineBootstrapEnsemble.create(
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        bootstrap_phase=1,
    )
    monkeypatch.setattr(
        ensemble_module,
        "bootstrap_multiplicity",
        lambda _phase, *, sample_index, member_index: member_index + 1,
    )
    before = tuple(_member_state(member) for member in ensemble.members)

    with pytest.raises(ValueError, match="too large"):
        ensemble.update(link_features(13), 1.0, sample_weight=1e154)

    assert ensemble.sample_count == 0
    assert tuple(_member_state(member) for member in ensemble.members) == before
