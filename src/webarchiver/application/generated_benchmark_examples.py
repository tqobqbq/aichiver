from __future__ import annotations

import hashlib


def score_example_expectations(case: dict[str, object]) -> dict[str, object] | None:
    metadata = case.get("metadata")
    if not isinstance(metadata, dict):
        return None
    wanted_profiles = _example_profiles(metadata.get("wanted_examples"), source="wanted_examples")
    negative_profiles = _example_profiles(metadata.get("negative_examples"), source="negative_examples")
    field_profiles = _field_example_profiles(metadata.get("field_examples"))
    if not wanted_profiles and not negative_profiles and not field_profiles:
        return None
    fields = sorted(
        {
            str(profile["field"])
            for profile in [*wanted_profiles, *negative_profiles, *field_profiles]
            if isinstance(profile.get("field"), str) and profile.get("field")
        }
    )
    return {
        "profile": "autoscraper-inspired-benchmark-example-expectations-v1",
        "source": "benchmark_case.metadata",
        "wanted_example_count": len(wanted_profiles),
        "negative_example_count": len(negative_profiles),
        "field_example_count": len(field_profiles),
        "field_count": len(fields),
        "fields": fields,
        "wanted_example_profiles": wanted_profiles,
        "negative_example_profiles": negative_profiles,
        "field_example_profiles": field_profiles,
        "limitations": [
            "compact_example_fingerprints_only",
            "not_raw_example_values",
            "not_selector_model",
        ],
    }


def _example_profiles(value: object, *, source: str) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    profiles: list[dict[str, object]] = []
    for item in value:
        profile = _example_profile(item, source=source)
        if profile is not None:
            profiles.append(profile)
    return profiles


def _field_example_profiles(value: object) -> list[dict[str, object]]:
    if not isinstance(value, dict):
        return []
    profiles: list[dict[str, object]] = []
    for raw_field, raw_examples in value.items():
        field = str(raw_field).strip()
        if not field:
            continue
        examples = raw_examples if isinstance(raw_examples, list) else [raw_examples]
        for example in examples:
            text = _example_text(example)
            if text is None:
                continue
            profiles.append(
                {
                    "field": field,
                    "digest_prefix": _example_digest_prefix(text),
                    "source": "field_examples",
                }
            )
    return profiles


def _example_profile(value: object, *, source: str) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    field = str(value.get("field") or "").strip()
    text = _example_text(value)
    if not field or text is None:
        return None
    return {
        "field": field,
        "digest_prefix": _example_digest_prefix(text),
        "source": source,
    }


def _example_text(value: object) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if not isinstance(value, dict):
        return None
    for key in ("value", "text", "example"):
        candidate = value.get(key)
        if isinstance(candidate, str):
            text = candidate.strip()
            if text:
                return text
    return None


def _example_digest_prefix(value: str) -> str:
    return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()[:16]


__all__ = ["score_example_expectations"]
