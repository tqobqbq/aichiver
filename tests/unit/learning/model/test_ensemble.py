from __future__ import annotations

import pytest

import aichiver.learning.model.ensemble as ensemble_module
from aichiver.learning.model.ensemble import (
    DEFAULT_MEMBER_COUNT,
    OnlineBootstrapEnsemble,
    bootstrap_multiplicity,
)
from aichiver.learning.model.ftrl import HashedFtrlModel
from aichiver.learning.model.schemas import (
    HTML_LINK_EXTRACTOR_SCHEMA,
    PAGE_EXTRACTOR_SCHEMA,
)


def _member(**hyperparameters: float) -> HashedFtrlModel:
    return HashedFtrlModel(
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        **hyperparameters,
    )


def _member_state(member: HashedFtrlModel) -> tuple[object, ...]:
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
        bootstrap_seed="test-seed",
    )

    assert ensemble.member_count == DEFAULT_MEMBER_COUNT == 3
    assert len({(m.alpha, m.beta, m.l1, m.l2) for m in ensemble.members}) == 1
    prediction = ensemble.predict((1,))
    assert prediction.mean_expected_value == pytest.approx(0.5)
    assert prediction.member_disagreement == 0.0
    assert prediction.ensemble_agreement == 1.0
    assert prediction.prequential_mae == 0.0


def test_ensemble_rejects_heterogeneous_members() -> None:
    with pytest.raises(ValueError, match="identical hyperparameters"):
        OnlineBootstrapEnsemble(
            members=(_member(), _member(alpha=0.1)),
            bootstrap_seed="test-seed",
        )


def test_ensemble_rejects_members_with_different_feature_schemas() -> None:
    with pytest.raises(ValueError, match="identical feature schema"):
        OnlineBootstrapEnsemble(
            members=(
                _member(),
                HashedFtrlModel(feature_schema=PAGE_EXTRACTOR_SCHEMA),
            ),
            bootstrap_seed="test-seed",
        )


def test_bootstrap_multiplicity_is_deterministic_and_member_specific() -> None:
    first = tuple(
        bootstrap_multiplicity("stable", sample_index=sample, member_index=member)
        for sample in range(16)
        for member in range(3)
    )
    second = tuple(
        bootstrap_multiplicity("stable", sample_index=sample, member_index=member)
        for sample in range(16)
        for member in range(3)
    )

    assert first == second
    assert len(set(first)) > 1
    assert all(isinstance(value, int) and value >= 0 for value in first)


def test_update_uses_hash_derived_poisson_sample_weights() -> None:
    seed = "weighted-bootstrap"
    ensemble = OnlineBootstrapEnsemble.create(
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        bootstrap_seed=seed,
    )
    multiplicities = tuple(
        bootstrap_multiplicity(seed, sample_index=0, member_index=index)
        for index in range(ensemble.member_count)
    )

    before = ensemble.update((11,), 1.0, sample_weight=2.0)

    assert before.member_update_counts == (0, 0, 0)
    assert ensemble.sample_count == 1
    for member, multiplicity in zip(ensemble.members, multiplicities, strict=True):
        assert member.update_count == int(multiplicity > 0)
        if multiplicity:
            assert member.n[11] == pytest.approx(float(multiplicity * multiplicity))
            assert member.feature_observations[11] == 1
        else:
            assert member.n == {}


def test_zero_weight_does_not_advance_bootstrap_sequence() -> None:
    ensemble = OnlineBootstrapEnsemble.create(
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        bootstrap_seed="zero",
    )
    before = tuple(_member_state(member) for member in ensemble.members)

    prediction = ensemble.update((5,), 1.0, sample_weight=0.0)

    assert prediction.mean_expected_value == pytest.approx(0.5)
    assert ensemble.sample_count == 0
    assert tuple(_member_state(member) for member in ensemble.members) == before


def test_member_updates_are_transactional_when_a_later_weight_overflows(
    monkeypatch,
) -> None:
    ensemble = OnlineBootstrapEnsemble.create(
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        bootstrap_seed="overflow",
    )
    monkeypatch.setattr(
        ensemble_module,
        "bootstrap_multiplicity",
        lambda _seed, *, sample_index, member_index: member_index + 1,
    )
    before = tuple(_member_state(member) for member in ensemble.members)

    with pytest.raises(ValueError, match="too large"):
        ensemble.update((13,), 1.0, sample_weight=1e154)

    assert ensemble.sample_count == 0
    assert tuple(_member_state(member) for member in ensemble.members) == before
