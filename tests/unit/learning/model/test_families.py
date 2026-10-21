from __future__ import annotations

from dataclasses import replace

import pytest

from tests.helpers.learning_features import link_features, page_features

import aichiver.learning.model.ftrl as ftrl_module
from aichiver.learning.model.calibration import CalibrationTelemetry
from aichiver.learning.model.ensemble import OnlineBootstrapEnsemble
from aichiver.learning.model.families import (
    CALIBRATION_CONTRACT,
    MODEL_FAMILY_NAMES,
    ModelFamilies,
    ModelFamily,
    ModelFamilyName,
    create_model_family,
    feature_schema_for_family,
    model_schema_contract,
)
from aichiver.learning.model.schemas import (
    HTML_LINK_EXTRACTOR_SCHEMA,
    PAGE_EXTRACTOR_SCHEMA,
)
from aichiver.learning.feature_keys import (
    PAGE_FEATURE_FAMILY,
    encode_feature_key,
)
from aichiver.learning.topic.features import (
    PageFeatureChannel,
)


def test_fresh_model_families_are_distinct_three_member_heads() -> None:
    families = ModelFamilies.fresh()

    assert tuple(family.name for family in families.all()) == MODEL_FAMILY_NAMES
    assert tuple(name.artifact_slug for name in MODEL_FAMILY_NAMES) == (
        "page-direct",
        "link-direct",
        "link-one-hop",
        "link-discovery",
    )
    assert all(family.ensemble.member_count == 3 for family in families.all())
    assert len({family.lineage for family in families.all()}) == 4
    assert len({family.ensemble.bootstrap_phase for family in families.all()}) == 4
    assert families.page_direct.ensemble.feature_schema == PAGE_EXTRACTOR_SCHEMA
    assert families.html_link_direct.ensemble.feature_schema == (
        HTML_LINK_EXTRACTOR_SCHEMA
    )
    assert families.html_link_one_hop_expansion.ensemble.feature_schema == (
        HTML_LINK_EXTRACTOR_SCHEMA
    )


@pytest.mark.parametrize("name", MODEL_FAMILY_NAMES)
def test_public_prediction_exposes_its_extractor_version(
    name: ModelFamilyName,
) -> None:
    family = create_model_family(name)

    features = page_features(1) if name is ModelFamilyName.PAGE_DIRECT else link_features(1)
    assert family.predict(features).feature_schema_version == (
        feature_schema_for_family(name).version
    )


def test_page_family_rejects_a_link_schema_ensemble() -> None:
    ensemble = OnlineBootstrapEnsemble.create(
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        bootstrap_phase=0,
    )

    with pytest.raises(ValueError, match="feature schema"):
        ModelFamily(
            name=ModelFamilyName.PAGE_DIRECT,
            ensemble=ensemble,
            calibration=CalibrationTelemetry(),
            lineage="invalid-before-lineage-check",
        )


def test_family_updates_and_calibration_are_independent() -> None:
    families = ModelFamilies.fresh()
    page = families.page_direct
    served = page.predict(page_features(1))

    page.update(page_features(1), (1.0, 0.0, 0.0), sample_weight=0.75, served_prediction=served)

    assert page.update_counter == 1
    assert page.calibration.report()["total_updates"] == 1
    assert families.html_link_direct.update_counter == 0
    assert families.html_link_one_hop_expansion.update_counter == 0


def test_family_prediction_exposes_trust_and_model_contract() -> None:
    family = create_model_family(ModelFamilyName.PAGE_DIRECT)
    for _ in range(40):
        served = family.predict(page_features(17))
        family.update(page_features(17), (1.0, 0.0, 0.0), served_prediction=served)

    prediction = family.predict(page_features(17))

    assert prediction.family is ModelFamilyName.PAGE_DIRECT
    assert prediction.feature_schema_version == PAGE_EXTRACTOR_SCHEMA.version
    assert prediction.calibration_contract == CALIBRATION_CONTRACT
    assert prediction.served_update_counter == 40
    assert prediction.evidence_count > 0
    assert prediction.trust > 0.0


def test_page_dom_channel_contributes_evidence_and_trust() -> None:
    family = create_model_family(ModelFamilyName.PAGE_DIRECT)
    dom_text = encode_feature_key(
        family=PAGE_FEATURE_FAMILY,
        channel=int(PageFeatureChannel.DOM_TEXT),
        value="dom-text:17",
    )
    for _ in range(40):
        served = family.predict((dom_text,))
        family.update((dom_text,), (1.0, 0.0, 0.0), served_prediction=served)

    prediction = family.predict((dom_text,))

    assert prediction.evidence_count > 0
    assert prediction.trust > 0.0


def test_same_lineage_allows_a_finitely_stale_served_prediction() -> None:
    family = create_model_family(ModelFamilyName.HTML_LINK_DIRECT)
    stale = family.predict(link_features(9))

    family.update(link_features(9), (1.0, 0.0, 0.0), served_prediction=stale)
    family.update(link_features(9), (0.0, 0.0, 1.0), served_prediction=stale)

    assert family.update_counter == 2
    assert family.calibration.report()["total_updates"] == 2


def test_incompatible_served_prediction_is_rejected_before_update() -> None:
    family = create_model_family(ModelFamilyName.HTML_LINK_DIRECT)
    incompatible = replace(family.predict(link_features(9)), lineage="different-lineage")

    with pytest.raises(ValueError, match="incompatible"):
        family.update(link_features(9), (1.0, 0.0, 0.0), served_prediction=incompatible)

    assert family.update_counter == 0
    assert family.calibration.report()["total_updates"] == 0


def test_zero_weight_is_a_family_level_no_op() -> None:
    family = create_model_family(ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION)

    family.update(link_features(2), 1.0, sample_weight=0.0)

    assert family.update_counter == 0
    assert family.calibration.report()["total_updates"] == 0


def test_lineage_is_bound_to_family_even_with_the_same_token() -> None:
    direct = create_model_family(
        ModelFamilyName.HTML_LINK_DIRECT,
        lineage_token="shared-token",
    )
    expansion = create_model_family(
        ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION,
        lineage_token="shared-token",
    )

    assert direct.lineage != expansion.lineage
    with pytest.raises(ValueError, match="incompatible"):
        expansion.update(link_features(1), 1.0, served_prediction=direct.predict(link_features(1)))


def test_model_schema_contract_is_complete_and_deterministic() -> None:
    contract = model_schema_contract()
    rows = contract["families"]

    assert isinstance(rows, list)
    assert [row["family"] for row in rows] == [
        name.value for name in MODEL_FAMILY_NAMES
    ]
    assert [row["feature_schema"] for row in rows] == [
        feature_schema_for_family(name).payload() for name in MODEL_FAMILY_NAMES
    ]
    assert model_schema_contract() == contract


def test_model_module_has_no_mutable_process_global_owner() -> None:
    assert not hasattr(ftrl_module, "MODEL")
    assert not hasattr(ftrl_module, "CALIBRATION_TELEMETRY")
    assert not hasattr(ftrl_module, "save_model")
    assert not hasattr(ftrl_module, "predict_reward")
