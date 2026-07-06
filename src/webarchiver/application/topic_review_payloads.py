from __future__ import annotations

import re

from webarchiver.application.frontier_projection_policy import OVERRIDE_URL_STATES


HIGH_TOPIC_THRESHOLD = 50
UNCERTAIN_TOPIC_THRESHOLD = 50
TERM_STOPWORDS = {"about", "click here", "continue", "home", "next", "previous", "read more", "search"}
LABEL_STUDIO_IMPORT_PROFILE = "label-studio-inspired-topic-review-annotation-import-v1"


def is_reviewable_url(url: object) -> bool:
    if getattr(url, "is_deleted", False):
        return False
    if getattr(url, "suppression_reason", None):
        return False
    return str(getattr(url, "state", "") or "") not in OVERRIDE_URL_STATES


def serialize_review_candidate(url: object) -> dict[str, object]:
    topic_score = int(getattr(url, "topic_score", 0) or 0)
    uncertainty_score = int(getattr(url, "uncertainty", 0) or 0)
    return {
        "url_id": getattr(url, "id"),
        "url": getattr(url, "original_url"),
        "state": getattr(url, "state"),
        "topic_hit_score": topic_score,
        "topic_uncertainty_score": uncertainty_score,
        "priority_score": int(getattr(url, "score", 0) or 0),
        "review_reason": review_reason(topic_score=topic_score, uncertainty_score=uncertainty_score),
    }


def review_reason(*, topic_score: int, uncertainty_score: int) -> str:
    if topic_score >= HIGH_TOPIC_THRESHOLD:
        return "high-topic"
    if uncertainty_score >= UNCERTAIN_TOPIC_THRESHOLD:
        return "uncertain-topic"
    return "frontier-candidate"


def label_studio_task(item: dict[str, object], *, scorer_version: str) -> dict[str, object]:
    url_id = int(item["url_id"])
    topic_hit_score = int(item.get("topic_hit_score") or 0)
    suggested_label = "strong" if topic_hit_score >= HIGH_TOPIC_THRESHOLD else "weak"
    return {
        "id": f"topic-review-url-{url_id}",
        "data": {
            "url_id": url_id,
            "url": item.get("url"),
            "review_reason": item.get("review_reason"),
        },
        "predictions": [
            {
                "model_version": scorer_version,
                "score": round(max(0, min(topic_hit_score, 100)) / 100, 2),
                "result": [
                    {
                        "from_name": "topic_label",
                        "to_name": "url",
                        "type": "choices",
                        "value": {"choices": [suggested_label]},
                    }
                ],
            }
        ],
        "meta": {
            "state": item.get("state"),
            "topic_hit_score": topic_hit_score,
            "topic_uncertainty_score": int(item.get("topic_uncertainty_score") or 0),
            "priority_score": int(item.get("priority_score") or 0),
            "raw_html_included": False,
            "raw_page_text_included": False,
        },
    }


def label_studio_selected_annotation(task: dict[str, object]) -> dict[str, object]:
    annotations = task.get("annotations")
    if not isinstance(annotations, list) or not annotations:
        raise ValueError("missing annotation")
    annotation = annotations[-1]
    if not isinstance(annotation, dict):
        raise ValueError("invalid annotation")
    return annotation


def label_studio_selected_prediction(task: dict[str, object]) -> dict[str, object] | None:
    predictions = task.get("predictions")
    if not isinstance(predictions, list) or not predictions:
        return None
    prediction = predictions[0]
    return prediction if isinstance(prediction, dict) else None


def label_studio_choice(container: dict[str, object]) -> str:
    results = container.get("result")
    if not isinstance(results, list):
        raise ValueError("missing label result")
    for result in results:
        if not isinstance(result, dict):
            continue
        if result.get("from_name") != "topic_label" or result.get("type") != "choices":
            continue
        value = result.get("value")
        choices = value.get("choices") if isinstance(value, dict) else None
        if isinstance(choices, list) and choices:
            return str(choices[0]).strip().lower()
    raise ValueError("missing topic label choice")


def label_studio_url_id(task: dict[str, object]) -> int:
    data = task.get("data")
    if isinstance(data, dict) and data.get("url_id") is not None:
        return int(data["url_id"])
    task_id = str(task.get("id") or "")
    match = re.fullmatch(r"topic-review-url-(\d+)", task_id)
    if match is None:
        raise ValueError("missing url_id")
    return int(match.group(1))


def label_studio_reviewer(annotation: dict[str, object]) -> str | None:
    completed_by = annotation.get("completed_by")
    if isinstance(completed_by, dict):
        for key in ("email", "username", "id"):
            value = completed_by.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
    if completed_by is not None and str(completed_by).strip():
        return str(completed_by).strip()
    return None


def label_studio_agreement_status(label: str, model_label: str | None) -> str:
    if model_label is None:
        return "no_prediction"
    if label == model_label:
        return "agreed"
    return "disagreed"


def label_studio_review_reason(task: dict[str, object]) -> str | None:
    data = task.get("data")
    if isinstance(data, dict) and data.get("review_reason") is not None:
        return str(data["review_reason"])
    return None


def serialize_training_example(
    label: object,
    url: object,
    *,
    scorer_version: str,
) -> dict[str, object]:
    label_value = getattr(getattr(label, "label", None), "value", getattr(label, "label", None))
    return {
        "url_id": getattr(label, "url_id"),
        "url": getattr(url, "original_url"),
        "label": str(label_value),
        "reviewer": getattr(label, "reviewer", None),
        "evidence": getattr(label, "evidence_json", None) or {},
        "features": training_features(url, scorer_version=scorer_version),
    }


def training_features(url: object | None, *, scorer_version: str) -> dict[str, object]:
    if url is None:
        return {"scorer_version": scorer_version}
    return {
        "topic_hit_score": int(getattr(url, "topic_score", 0) or 0),
        "topic_uncertainty_score": int(getattr(url, "uncertainty", 0) or 0),
        "priority_score": int(getattr(url, "score", 0) or 0),
        "state": getattr(url, "state", None),
        "scorer_version": scorer_version,
    }


def training_dataset_evaluation_report(
    examples: list[dict[str, object]],
    *,
    scorer_version: str,
) -> dict[str, object]:
    label_counts: dict[str, int] = {}
    hit_score_totals: dict[str, int] = {}
    uncertainty_score_totals: dict[str, int] = {}
    for example in examples:
        label = str(example.get("label") or "unknown")
        features = example.get("features")
        if not isinstance(features, dict):
            features = {}
        label_counts[label] = label_counts.get(label, 0) + 1
        hit_score_totals[label] = hit_score_totals.get(label, 0) + int(features.get("topic_hit_score") or 0)
        uncertainty_score_totals[label] = uncertainty_score_totals.get(label, 0) + int(
            features.get("topic_uncertainty_score") or 0
        )
    return {
        "example_count": len(examples),
        "label_counts": dict(sorted(label_counts.items())),
        "average_topic_hit_score_by_label": _averages_by_label(hit_score_totals, label_counts),
        "average_topic_uncertainty_score_by_label": _averages_by_label(uncertainty_score_totals, label_counts),
        "scorer_version": scorer_version,
    }


def serialize_term_candidate(candidate: object) -> dict[str, object]:
    status = getattr(candidate, "status", None)
    return {
        "id": getattr(candidate, "id"),
        "term": getattr(candidate, "term"),
        "status": status.value if hasattr(status, "value") else str(status),
        "evidence": getattr(candidate, "evidence_json", None) or {},
    }


def candidate_terms_from_url(url: object) -> list[str]:
    terms: list[str] = []
    for value in (getattr(url, "path", None),):
        term = normalize_candidate_term(str(value) if value is not None else None)
        if term is not None:
            terms.append(term)
    return list(dict.fromkeys(terms))


def normalize_candidate_term(text: str | None) -> str | None:
    if text is None:
        return None
    term = re.sub(r"\s+", " ", text).strip()
    if not 2 <= len(term) <= 80:
        return None
    if term.lower() in TERM_STOPWORDS:
        return None
    if term.startswith(("http://", "https://")):
        return None
    if len(term.split()) > 6:
        return None
    return term


def normalize_term_key(term: str | None) -> str:
    return re.sub(r"\s+", " ", term or "").strip().casefold()


def term_example(url: object) -> dict[str, object]:
    return {
        "url_id": getattr(url, "id"),
        "url": getattr(url, "original_url"),
        "topic_score": int(getattr(url, "topic_score", 0) or 0),
    }


def _averages_by_label(totals: dict[str, int], counts: dict[str, int]) -> dict[str, int]:
    return {label: round(totals[label] / counts[label]) for label in sorted(counts)}
