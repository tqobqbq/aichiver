from __future__ import annotations

import re


REVIEWABLE_FRONTIER_STATUSES = {"queued", "retry", "revisit"}
HIGH_TOPIC_THRESHOLD = 50
UNCERTAIN_TOPIC_THRESHOLD = 50
TERM_STOPWORDS = {"about", "click here", "continue", "home", "next", "previous", "read more", "search"}
LABEL_STUDIO_IMPORT_PROFILE = "label-studio-inspired-topic-review-annotation-import-v1"


def is_reviewable_frontier_candidate(state: object, url: object) -> bool:
    if getattr(url, "is_deleted", False):
        return False
    if getattr(state, "suppression_reason", None):
        return False
    return str(getattr(state, "crawl_status", "") or "") in REVIEWABLE_FRONTIER_STATUSES


def serialize_review_candidate(state: object, url: object) -> dict[str, object]:
    topic_score = int(getattr(state, "topic_score", 0) or 0)
    uncertainty_score = int(getattr(state, "uncertainty_score", 0) or 0)
    discovered_at = getattr(state, "discovered_at", None)
    return {
        "url_id": getattr(url, "id"),
        "url": getattr(url, "original_url"),
        "crawl_status": getattr(state, "crawl_status"),
        "topic_hit_score": topic_score,
        "topic_uncertainty_score": uncertainty_score,
        "priority_score": int(getattr(state, "priority_score", 0) or 0),
        "score_breakdown": getattr(state, "score_breakdown_json", None) or {},
        "discovered_at": discovered_at.isoformat() if discovered_at else None,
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
            "crawl_status": item.get("crawl_status"),
            "topic_hit_score": topic_hit_score,
            "topic_uncertainty_score": int(item.get("topic_uncertainty_score") or 0),
            "priority_score": int(item.get("priority_score") or 0),
            "score_breakdown": item.get("score_breakdown") if isinstance(item.get("score_breakdown"), dict) else {},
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
    state: object | None,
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
        "features": training_features(state, scorer_version=scorer_version),
    }


def training_features(state: object | None, *, scorer_version: str) -> dict[str, object]:
    if state is None:
        return {"scorer_version": scorer_version}
    features: dict[str, object] = {
        "topic_hit_score": int(getattr(state, "topic_score", 0) or 0),
        "topic_uncertainty_score": int(getattr(state, "uncertainty_score", 0) or 0),
        "priority_score": int(getattr(state, "priority_score", 0) or 0),
        "crawl_status": getattr(state, "crawl_status"),
        "score_breakdown": getattr(state, "score_breakdown_json", None) or {},
        "scorer_version": scorer_version,
    }
    metadata = getattr(state, "metadata_json", None)
    feature_log = metadata.get("topic_feature_log") if isinstance(metadata, dict) else None
    if isinstance(feature_log, dict):
        features["feature_log"] = feature_log
    return features


def training_dataset_evaluation_report(
    examples: list[dict[str, object]],
    *,
    scorer_version: str,
) -> dict[str, object]:
    label_counts: dict[str, int] = {}
    hit_score_totals: dict[str, int] = {}
    uncertainty_score_totals: dict[str, int] = {}
    matched_signal_counts: dict[str, int] = {}
    feature_log_coverage_count = 0
    trap_feature_count = 0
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
        feature_log = features.get("feature_log")
        if isinstance(feature_log, dict):
            feature_log_coverage_count += 1
            if bool(feature_log.get("looks_like_trap")):
                trap_feature_count += 1
            matched_signals = feature_log.get("matched_signals")
            if isinstance(matched_signals, list):
                for signal in matched_signals:
                    if isinstance(signal, str) and signal:
                        matched_signal_counts[signal] = matched_signal_counts.get(signal, 0) + 1

    return {
        "example_count": len(examples),
        "label_counts": dict(sorted(label_counts.items())),
        "average_topic_hit_score_by_label": _averages_by_label(hit_score_totals, label_counts),
        "average_topic_uncertainty_score_by_label": _averages_by_label(uncertainty_score_totals, label_counts),
        "feature_log_coverage_count": feature_log_coverage_count,
        "feature_log_coverage_rate": round(feature_log_coverage_count / len(examples), 2) if examples else 0.0,
        "matched_signal_counts": dict(sorted(matched_signal_counts.items())),
        "trap_feature_count": trap_feature_count,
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


def candidate_terms_from_frontier(state: object, url: object) -> list[str]:
    metadata = getattr(state, "metadata_json", None) if isinstance(getattr(state, "metadata_json", None), dict) else {}
    terms: list[str] = []
    for value in (
        metadata.get("title"),
        metadata.get("page_title"),
        metadata.get("anchor_text"),
        getattr(url, "path", None),
    ):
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


def term_example(state: object, url: object) -> dict[str, object]:
    return {
        "url_id": getattr(state, "url_id"),
        "url": getattr(url, "original_url"),
        "topic_score": int(getattr(state, "topic_score", 0) or 0),
    }


def frontier_state_snapshot(state: object) -> dict[str, object]:
    return {
        "crawl_status": getattr(state, "crawl_status"),
        "suppression_reason": getattr(state, "suppression_reason", None),
        "priority_score": int(getattr(state, "priority_score", 0) or 0),
        "topic_score": int(getattr(state, "topic_score", 0) or 0),
        "uncertainty_score": int(getattr(state, "uncertainty_score", 0) or 0),
        "metadata": getattr(state, "metadata_json", None) or {},
    }


def _averages_by_label(totals: dict[str, int], counts: dict[str, int]) -> dict[str, int]:
    return {label: round(totals[label] / counts[label]) for label in sorted(counts)}
