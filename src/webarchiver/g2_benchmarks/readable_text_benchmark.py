from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
import hashlib
import html as html_lib
import re
import statistics
import time
import unicodedata
from pathlib import Path
from typing import Callable, Iterable

from webarchiver.application.frontier_feedback import quality_factor, shaped_training_reward
from webarchiver.extract.readable_text import readable_text_preview, readability_signal


BENCHMARK_PROFILE = "g2-dragnet-readable-text-v1"
DEFAULT_SEED = "webarchiver-g2-readable-v1"
_CORRECTED_COMMENT_MARKER = "!@#$%^&*()  COMMENTS"
_TOKEN_RE = re.compile(r"[\w]+", re.UNICODE)
_HTML_LANG_RE = re.compile(r"<html\b[^>]*\blang\s*=\s*([\"']?)([^\s\"'>]+)\1", re.IGNORECASE)
_META_LANGUAGE_RE = re.compile(
    r"<meta\b[^>]*(?:http-equiv\s*=\s*['\"]?content-language|name\s*=\s*['\"]?(?:language|dc\.language))"
    r"[^>]*content\s*=\s*([\"'])(.*?)\1",
    re.IGNORECASE | re.DOTALL,
)


@dataclass(frozen=True, slots=True)
class DragnetDocument:
    split: str
    page_id: str
    html: str
    gold_text: str
    gold_comments_text: str
    gold_all_text: str
    html_bytes: int
    gold_bytes: int
    html_sha256: str
    gold_sha256: str


def load_dragnet_documents(
    root: str | Path,
    *,
    split: str = "test",
    limit: int | None = None,
    seed: str = DEFAULT_SEED,
) -> list[DragnetDocument]:
    """Load raw Dragnet HTML and official corrected text without synthetic rewriting."""

    if limit is not None and limit < 0:
        raise ValueError("limit must be >= 0 or None")
    root = Path(root)
    split_name, split_file = _canonical_split(split)
    html_dir = root / "HTML"
    corrected_dir = root / "Corrected"
    manifest = root / split_file
    if not html_dir.is_dir() or not corrected_dir.is_dir() or not manifest.is_file():
        raise FileNotFoundError(f"Dragnet data is incomplete under: {root}")

    page_ids = [line.strip() for line in manifest.read_text(encoding="utf-8").splitlines() if line.strip()]
    page_ids.sort(key=lambda page_id: _stable_key(seed, split_name, page_id))
    if limit is not None:
        page_ids = page_ids[:limit]

    documents: list[DragnetDocument] = []
    for page_id in page_ids:
        html_path = html_dir / f"{page_id}.html"
        corrected_path = corrected_dir / f"{page_id}.html.corrected.txt"
        if not html_path.is_file() or not corrected_path.is_file():
            continue
        html_bytes = html_path.read_bytes()
        gold_bytes = corrected_path.read_bytes()
        page_html = html_bytes.decode("utf-8", errors="surrogateescape")
        corrected = gold_bytes.decode("utf-8", errors="replace")
        gold_text, gold_comments_text, gold_all_text = _dragnet_gold_sections(corrected)
        documents.append(DragnetDocument(
            split=split_name,
            page_id=page_id,
            html=page_html,
            gold_text=gold_text,
            gold_comments_text=gold_comments_text,
            gold_all_text=gold_all_text,
            html_bytes=len(html_bytes),
            gold_bytes=len(gold_bytes),
            html_sha256=hashlib.sha256(html_bytes).hexdigest(),
            gold_sha256=hashlib.sha256(gold_bytes).hexdigest(),
        ))
    return documents


def score_text_pair(gold: str, predicted: str) -> dict[str, object]:
    """Score normalized useful text with pooled-count-friendly metrics."""

    normalized_gold = _normalize_text(gold)
    normalized_predicted = _normalize_text(predicted)
    gold_tokens = _tokens(normalized_gold)
    predicted_tokens = _tokens(normalized_predicted)
    gold_counter = Counter(gold_tokens)
    predicted_counter = Counter(predicted_tokens)
    token_tp = sum((gold_counter & predicted_counter).values())
    token_fp = sum((predicted_counter - gold_counter).values())
    token_fn = sum((gold_counter - predicted_counter).values())

    gold_unique = set(gold_tokens)
    predicted_unique = set(predicted_tokens)
    unique_tp = len(gold_unique & predicted_unique)
    unique_fp = len(predicted_unique - gold_unique)
    unique_fn = len(gold_unique - predicted_unique)

    gold_char_counter = Counter(normalized_gold)
    predicted_char_counter = Counter(normalized_predicted)
    char_tp = sum((gold_char_counter & predicted_char_counter).values())
    char_fp = sum((predicted_char_counter - gold_char_counter).values())
    char_fn = sum((gold_char_counter - predicted_char_counter).values())

    token_precision, token_recall, token_f1 = _prf(token_tp, token_fp, token_fn)
    unique_precision, unique_recall, unique_f1 = _prf(unique_tp, unique_fp, unique_fn)
    char_precision, char_recall, char_f1 = _prf(char_tp, char_fp, char_fn)
    token_lcs_length = _token_lcs_length(gold_tokens, predicted_tokens)
    rouge_l_recall = (
        token_lcs_length / len(gold_tokens)
        if token_lcs_length is not None and gold_tokens
        else (0.0 if token_lcs_length is not None else None)
    )
    rouge_l_precision = (
        token_lcs_length / len(predicted_tokens)
        if token_lcs_length is not None and predicted_tokens
        else (0.0 if token_lcs_length is not None else None)
    )
    rouge_l_f1 = (
        2 * rouge_l_precision * rouge_l_recall / (rouge_l_precision + rouge_l_recall)
        if rouge_l_precision is not None
        and rouge_l_recall is not None
        and rouge_l_precision + rouge_l_recall
        else (0.0 if token_lcs_length is not None else None)
    )
    sequence_similarity = _sequence_similarity(normalized_gold, normalized_predicted)
    return {
        "normalized_exact_match": normalized_gold == normalized_predicted,
        "gold_chars": len(normalized_gold),
        "predicted_chars": len(normalized_predicted),
        "gold_tokens": len(gold_tokens),
        "predicted_tokens": len(predicted_tokens),
        "token_precision": token_precision,
        "token_recall": token_recall,
        "token_f1": token_f1,
        "token_tp": token_tp,
        "token_fp": token_fp,
        "token_fn": token_fn,
        "unique_token_precision": unique_precision,
        "unique_token_recall": unique_recall,
        "unique_token_f1": unique_f1,
        "unique_token_tp": unique_tp,
        "unique_token_fp": unique_fp,
        "unique_token_fn": unique_fn,
        "char_precision": char_precision,
        "char_recall": char_recall,
        "char_f1": char_f1,
        "char_tp": char_tp,
        "char_fp": char_fp,
        "char_fn": char_fn,
        "rouge_l_precision": rouge_l_precision,
        "rouge_l_recall": rouge_l_recall,
        "rouge_l_f1": rouge_l_f1,
        "sequence_similarity": sequence_similarity,
        "predicted_to_gold_char_ratio": len(normalized_predicted) / len(normalized_gold) if normalized_gold else None,
        "noise_token_rate": token_fp / len(predicted_tokens) if predicted_tokens else 0.0,
        "missing_token_rate": token_fn / len(gold_tokens) if gold_tokens else 0.0,
        "empty_output": not normalized_predicted,
    }


def run_readable_text_benchmark(
    dragnet_root: str | Path,
    *,
    split: str = "both",
    limit: int | None = 100,
    seed: str = DEFAULT_SEED,
    reward_probe_limit: int = 12,
    include_rows: bool = False,
    extractor: Callable[[str], str] = readable_text_preview,
) -> dict[str, object]:
    """Benchmark G2 readable text, readability evidence, and reward shaping."""

    if reward_probe_limit < 0:
        raise ValueError("reward_probe_limit must be >= 0")
    split_names = _requested_splits(split)
    started = time.perf_counter()
    documents: list[DragnetDocument] = []
    load_errors: list[dict[str, str]] = []
    for split_name in split_names:
        try:
            documents.extend(load_dragnet_documents(
                dragnet_root,
                split=split_name,
                limit=limit,
                seed=seed,
            ))
        except Exception as exc:
            load_errors.append({
                "split": split_name,
                "error_type": type(exc).__name__,
                "message": str(exc),
            })

    rows: list[dict[str, object]] = []
    execution_errors: list[dict[str, str]] = []
    for document in documents:
        try:
            rows.append(_evaluate_document(document, extractor=extractor))
        except Exception as exc:
            execution_errors.append({
                "split": document.split,
                "page_id": document.page_id,
                "error_type": type(exc).__name__,
                "message": str(exc),
            })

    summary = _aggregate_rows(rows, include_slices=True)
    split_summaries = {
        split_name: _aggregate_rows([row for row in rows if row["split"] == split_name], include_slices=True)
        for split_name in split_names
    }
    probes = _run_quality_reward_probes(documents[:reward_probe_limit])
    status_reasons: list[str] = []
    if load_errors:
        status_reasons.append("dataset_load_errors")
    if not documents:
        status_reasons.append("no_documents_loaded")
    if execution_errors:
        status_reasons.append("document_evaluation_errors")
    if documents and not rows:
        status_reasons.append("no_documents_evaluated")
    status = "failed" if not rows else ("partial" if status_reasons else "ok")
    report: dict[str, object] = {
        "profile": BENCHMARK_PROFILE,
        "status": status,
        "status_reasons": status_reasons,
        "uses_real_llm": False,
        "seed": seed,
        "parameters": {
            "dragnet_root": str(Path(dragnet_root)),
            "split": split,
            "limit_per_split": limit,
            "reward_probe_limit": reward_probe_limit,
            "include_rows": include_rows,
        },
        "dataset": {
            "name": "Dragnet corrected text",
            "loaded_document_count": len(documents),
            "evaluated_document_count": len(rows),
            "input_fingerprint_sha256": _input_fingerprint(documents),
            "manifest": [_document_manifest(document) for document in documents],
            "load_errors": load_errors,
            "execution_errors": execution_errors,
        },
        "summary": summary,
        "splits": split_summaries,
        "quality_reward_probes": probes,
        "scope_limits": [
            "Dragnet validates useful-text extraction, not topic relevance or link importance.",
            "Raw corrected text labels useful content but does not identify every boilerplate span in the HTML.",
            "Reward probes validate deterministic reward invariants; they are not an end-to-end frontier utility label set.",
            "Language is inferred from HTML metadata and Unicode script, not human gold labels.",
        ],
        "elapsed_seconds": round(time.perf_counter() - started, 6),
    }
    report["improvements"] = _find_improvements(report)
    if include_rows:
        report["rows"] = rows
    return report


def _evaluate_document(
    document: DragnetDocument,
    *,
    extractor: Callable[[str], str],
) -> dict[str, object]:
    input_html = document.html
    decode_repair = False
    decode_repair_error: str | None = None
    decode_repair_mode: str | None = None
    started = time.perf_counter()
    try:
        predicted = extractor(input_html)
    except UnicodeEncodeError as exc:
        decode_repair = True
        decode_repair_error = str(exc)
        decode_repair_mode = "replacement-retry"
        input_html = document.html.encode("utf-8", errors="replace").decode("utf-8")
        predicted = extractor(input_html)
    extraction_ms = (time.perf_counter() - started) * 1000
    signal_started = time.perf_counter()
    try:
        signal = readability_signal(input_html)
    except UnicodeEncodeError as exc:
        if not decode_repair:
            decode_repair = True
            decode_repair_error = str(exc)
            decode_repair_mode = "replacement-retry"
            input_html = document.html.encode("utf-8", errors="replace").decode("utf-8")
        signal = readability_signal(input_html)
    signal_ms = (time.perf_counter() - signal_started) * 1000
    if signal.get("encoding_repair"):
        decode_repair = True
        decode_repair_mode = str(signal["encoding_repair"])
    metrics = score_text_pair(document.gold_text, predicted)
    content_plus_comments = score_text_pair(document.gold_all_text, predicted)
    readable = signal.get("is_probably_readable") is True
    html_size_bucket = _html_size_bucket(document.html_bytes)
    length_bucket = _gold_length_bucket(int(metrics["gold_tokens"]))
    language = _language_bucket(document.html, document.gold_text)
    return {
        "split": document.split,
        "page_id": document.page_id,
        "html_bytes": document.html_bytes,
        "gold_bytes": document.gold_bytes,
        "html_sha256": document.html_sha256,
        "gold_sha256": document.gold_sha256,
        "language_bucket": language,
        "gold_length_bucket": length_bucket,
        "html_size_bucket": html_size_bucket,
        "extraction_ms": round(extraction_ms, 6),
        "readability_signal_ms": round(signal_ms, 6),
        "decode_repair": decode_repair,
        "decode_repair_error": decode_repair_error,
        "decode_repair_mode": decode_repair_mode,
        "readability_signal": {
            "is_probably_readable": readable,
            "score": signal.get("score"),
            "text_length": signal.get("text_length"),
            "paragraph_count": signal.get("paragraph_count"),
            "content_block_count": signal.get("content_block_count"),
            "template_noise_text_length": signal.get("template_noise_text_length"),
            "template_noise_ratio": signal.get("template_noise_ratio"),
            "encoding_repair": signal.get("encoding_repair"),
        },
        "quality_factor": quality_factor(signal),
        "raw_html_fallback": predicted == input_html and "<" in input_html and ">" in input_html,
        "gold_comment_tokens": len(_tokens(document.gold_comments_text)),
        "content_plus_comments": content_plus_comments,
        **metrics,
    }


def _aggregate_rows(rows: list[dict[str, object]], *, include_slices: bool) -> dict[str, object]:
    if not rows:
        return {"status": "no_rows", "page_count": 0}
    token_tp = sum(int(row["token_tp"]) for row in rows)
    token_fp = sum(int(row["token_fp"]) for row in rows)
    token_fn = sum(int(row["token_fn"]) for row in rows)
    char_tp = sum(int(row["char_tp"]) for row in rows)
    char_fp = sum(int(row["char_fp"]) for row in rows)
    char_fn = sum(int(row["char_fn"]) for row in rows)
    pooled_token_precision, pooled_token_recall, pooled_token_f1 = _prf(token_tp, token_fp, token_fn)
    pooled_char_precision, pooled_char_recall, pooled_char_f1 = _prf(char_tp, char_fp, char_fn)
    all_token_tp = sum(int(row["content_plus_comments"]["token_tp"]) for row in rows)
    all_token_fp = sum(int(row["content_plus_comments"]["token_fp"]) for row in rows)
    all_token_fn = sum(int(row["content_plus_comments"]["token_fn"]) for row in rows)
    all_token_precision, all_token_recall, all_token_f1 = _prf(all_token_tp, all_token_fp, all_token_fn)
    predicted_readable_count = sum(_row_readable(row) for row in rows)
    summary: dict[str, object] = {
        "status": "ok",
        "page_count": len(rows),
        "exact_match_count": sum(bool(row["normalized_exact_match"]) for row in rows),
        "exact_match_rate": _rate(sum(bool(row["normalized_exact_match"]) for row in rows), len(rows)),
        "empty_output_count": sum(bool(row["empty_output"]) for row in rows),
        "empty_output_rate": _rate(sum(bool(row["empty_output"]) for row in rows), len(rows)),
        "raw_html_fallback_count": sum(bool(row["raw_html_fallback"]) for row in rows),
        "raw_html_fallback_rate": _rate(sum(bool(row["raw_html_fallback"]) for row in rows), len(rows)),
        "decode_repair_count": sum(bool(row["decode_repair"]) for row in rows),
        "decode_repair_rate": _rate(sum(bool(row["decode_repair"]) for row in rows), len(rows)),
        "decode_repair_modes": dict(
            Counter(
                str(row["decode_repair_mode"])
                for row in rows
                if row.get("decode_repair_mode")
            )
        ),
        "token_pooled": {
            "precision": pooled_token_precision,
            "recall": pooled_token_recall,
            "f1": pooled_token_f1,
            "tp": token_tp,
            "fp": token_fp,
            "fn": token_fn,
        },
        "token_macro": _metric_distribution(rows, "token_f1"),
        "token_precision_macro": _metric_distribution(rows, "token_precision"),
        "token_recall_macro": _metric_distribution(rows, "token_recall"),
        "unique_token_f1_macro": _metric_distribution(rows, "unique_token_f1"),
        "content_plus_comments_token_pooled": {
            "precision": all_token_precision,
            "recall": all_token_recall,
            "f1": all_token_f1,
            "tp": all_token_tp,
            "fp": all_token_fp,
            "fn": all_token_fn,
            "comment_policy": "diagnostic only; readable_text_preview intentionally suppresses comment-class blocks",
        },
        "pages_with_gold_comments": sum(int(row["gold_comment_tokens"]) > 0 for row in rows),
        "character_pooled": {
            "precision": pooled_char_precision,
            "recall": pooled_char_recall,
            "f1": pooled_char_f1,
            "tp": char_tp,
            "fp": char_fp,
            "fn": char_fn,
        },
        "character_f1_macro": _metric_distribution(rows, "char_f1"),
        "rouge_l_f1": _metric_distribution(rows, "rouge_l_f1"),
        "sequence_similarity": _metric_distribution(rows, "sequence_similarity"),
        "noise_token_rate": _metric_distribution(rows, "noise_token_rate"),
        "missing_token_rate": _metric_distribution(rows, "missing_token_rate"),
        "predicted_to_gold_char_ratio": _metric_distribution(rows, "predicted_to_gold_char_ratio"),
        "readability_positive_coverage": {
            "gold_definition": "every loaded Dragnet page has non-empty corrected useful-content text",
            "positive_page_count": len(rows),
            "predicted_readable_count": predicted_readable_count,
            "missed_positive_count": len(rows) - predicted_readable_count,
            "recall": _rate(predicted_readable_count, len(rows)),
            "precision": None,
            "specificity": None,
            "note": "Dragnet contains no gold negative/noise-only pages; discrimination is reported only in synthetic probes.",
        },
        "quality_factor": _metric_distribution(rows, "quality_factor"),
        "template_noise_ratio": _signal_metric_distribution(rows, "template_noise_ratio"),
        "runtime": {
            "extraction_ms": _metric_distribution(rows, "extraction_ms"),
            "readability_signal_ms": _metric_distribution(rows, "readability_signal_ms"),
            "total_pages_per_second": len(rows) / max(
                1e-9,
                sum(float(row["extraction_ms"]) + float(row["readability_signal_ms"]) for row in rows) / 1000,
            ),
            "html_megabytes_per_second": (
                sum(int(row["html_bytes"]) for row in rows) / (1024 * 1024)
            ) / max(
                1e-9,
                sum(float(row["extraction_ms"]) + float(row["readability_signal_ms"]) for row in rows) / 1000,
            ),
            "html_bytes": sum(int(row["html_bytes"]) for row in rows),
        },
    }
    if include_slices:
        summary["slices"] = {
            field: {
                value: _aggregate_rows(group, include_slices=False)
                for value, group in sorted(_group_rows(rows, field).items())
            }
            for field in ("split", "language_bucket", "gold_length_bucket", "html_size_bucket")
        }
    return summary


def _run_quality_reward_probes(documents: list[DragnetDocument]) -> dict[str, object]:
    if not documents:
        return {"status": "not_run", "probe_count": 0}
    rows: list[dict[str, object]] = []
    per_document_checks: list[dict[str, object]] = []
    reward_branch_rows: list[dict[str, object]] = []
    for document in documents:
        body = _probe_body(document.gold_text)
        noise = _probe_noise(body)
        variants = {
            "clean": (f"<html><body><main><article><p>{html_lib.escape(body)}</p></article></main></body></html>", 90, False),
            "noisy_shell": (
                "<html><body>"
                f"<nav>{html_lib.escape(noise)}</nav>"
                f"<main><article><p>{html_lib.escape(body)}</p></article></main>"
                f"<aside class='related-links'>{html_lib.escape(noise)}</aside>"
                "</body></html>",
                90,
                False,
            ),
            "noise_only_keyword_stuffed": (
                f"<html><body><nav>{html_lib.escape(noise)}</nav>"
                f"<aside class='promo related'>{html_lib.escape(noise)}</aside></body></html>",
                90,
                False,
            ),
            "clean_body_with_sidebar_layout_class": (
                "<html><body class='article-page page-sidebar'>"
                f"<main><article><p>{html_lib.escape(body)}</p></article></main></body></html>",
                90,
                False,
            ),
            "duplicate": (f"<html><body><main><article><p>{html_lib.escape(body)}</p></article></main></body></html>", 90, True),
            "empty": ("<html><body></body></html>", 0, False),
        }
        document_rows: dict[str, dict[str, object]] = {}
        for variant, (page_html, topic_score, duplicate) in variants.items():
            signal = readability_signal(page_html)
            factor = quality_factor(signal)
            reward, components = shaped_training_reward(
                page_topic_score=topic_score,
                page_quality=signal,
                relevant_child_count=0,
                duplicate=duplicate,
            )
            row = {
                "page_id": document.page_id,
                "variant": variant,
                "is_probably_readable": signal.get("is_probably_readable"),
                "template_noise_ratio": signal.get("template_noise_ratio"),
                "quality_factor": factor,
                "topic_score": topic_score,
                "duplicate": duplicate,
                "reward": reward,
                "reward_components": components,
                "raw_html_fallback": readable_text_preview(page_html) == page_html,
            }
            rows.append(row)
            document_rows[variant] = row
        clean_signal = readability_signal(variants["clean"][0])
        branch_specs = (
            ("hub_strong", 0, clean_signal, 3, False, 0.4),
            ("hub_weak", 0, clean_signal, 1, False, 0.2),
            ("duplicate_overrides_hub", 90, clean_signal, 3, True, 0.0),
            ("malformed_quality_fails_open", 90, {}, 0, False, 1.0),
        )
        for name, topic_score, page_quality, child_count, duplicate, expected in branch_specs:
            reward, components = shaped_training_reward(
                page_topic_score=topic_score,
                page_quality=page_quality,
                relevant_child_count=child_count,
                duplicate=duplicate,
            )
            reward_branch_rows.append({
                "page_id": document.page_id,
                "branch": name,
                "reward": reward,
                "expected_reward": expected,
                "components": components,
                "passed": reward == expected,
            })
        clean_factor = float(document_rows["clean"]["quality_factor"])
        noisy_factor = float(document_rows["noisy_shell"]["quality_factor"])
        noise_only_factor = float(document_rows["noise_only_keyword_stuffed"]["quality_factor"])
        per_document_checks.append({
            "page_id": document.page_id,
            "clean_marked_readable": document_rows["clean"]["is_probably_readable"] is True,
            "noise_only_marked_unreadable": (
                document_rows["noise_only_keyword_stuffed"]["is_probably_readable"] is False
            ),
            "quality_ordering": clean_factor >= noisy_factor >= noise_only_factor,
            "noisy_discounted": float(document_rows["noisy_shell"]["reward"]) < float(document_rows["clean"]["reward"]),
            "noise_only_discounted": float(document_rows["noise_only_keyword_stuffed"]["reward"]) <= 0.4,
            "sidebar_layout_class_preserves_clean_reward": (
                float(document_rows["clean_body_with_sidebar_layout_class"]["reward"])
                == float(document_rows["clean"]["reward"])
                and document_rows["clean_body_with_sidebar_layout_class"]["raw_html_fallback"] is False
            ),
            "duplicate_zero": float(document_rows["duplicate"]["reward"]) == 0.0,
            "empty_zero": float(document_rows["empty"]["reward"]) == 0.0,
        })
    by_variant = _group_rows(rows, "variant")
    return {
        "status": "ok",
        "source_document_count": len(documents),
        "probe_count": len(rows),
        "variant_summary": {
            variant: {
                "probe_count": len(group),
                "readable_rate": _rate(sum(row["is_probably_readable"] is True for row in group), len(group)),
                "template_noise_ratio": _metric_distribution(group, "template_noise_ratio"),
                "quality_factor": _metric_distribution(group, "quality_factor"),
                "reward": _metric_distribution(group, "reward"),
            }
            for variant, group in sorted(by_variant.items())
        },
        "invariants": {
            name: {
                "passed": sum(bool(row[name]) for row in per_document_checks),
                "checked": len(per_document_checks),
                "rate": _rate(sum(bool(row[name]) for row in per_document_checks), len(per_document_checks)),
            }
            for name in (
                "clean_marked_readable",
                "noise_only_marked_unreadable",
                "quality_ordering",
                "noisy_discounted",
                "noise_only_discounted",
                "sidebar_layout_class_preserves_clean_reward",
                "duplicate_zero",
                "empty_zero",
            )
        },
        "reward_branch_probes": {
            "status": "ok",
            "branch_count": len(reward_branch_rows),
            "by_branch": {
                branch: {
                    "checked": len(group),
                    "passed": sum(bool(row["passed"]) for row in group),
                    "rate": _rate(sum(bool(row["passed"]) for row in group), len(group)),
                    "reward_values": sorted({float(row["reward"]) for row in group}),
                }
                for branch, group in sorted(_group_rows(reward_branch_rows, "branch").items())
            },
            "rows": reward_branch_rows,
        },
        "checks": per_document_checks,
    }


def _find_improvements(report: dict[str, object]) -> list[dict[str, str]]:
    improvements: list[dict[str, str]] = []
    summary = report.get("summary")
    if not isinstance(summary, dict) or summary.get("status") != "ok":
        return [_improvement(
            "P0",
            "benchmark execution",
            "No evaluable Dragnet rows were produced.",
            "Resolve dataset layout or document evaluation failures before interpreting quality metrics.",
        )]
    pooled = summary["token_pooled"]
    if float(pooled["f1"]) < 0.80:
        improvements.append(_improvement(
            "P1",
            "useful-text extraction",
            f"Pooled token F1 is {float(pooled['f1']):.3f} on raw Dragnet pages.",
            "Add block-density/content scoring instead of relying only on tag and class-name suppression.",
        ))
    if float(pooled["precision"]) < 0.90:
        improvements.append(_improvement(
            "P1",
            "boilerplate leakage",
            f"Pooled token precision is {float(pooled['precision']):.3f}; unmatched predicted tokens are treated as leakage.",
            "Learn or tune repeated navigation, recommendation, form, and utility-block suppression from false-positive blocks.",
        ))
    if float(pooled["recall"]) < 0.90:
        improvements.append(_improvement(
            "P1",
            "content recall",
            f"Pooled token recall is {float(pooled['recall']):.3f}.",
            "Audit false negatives from title, byline, date, comments, and article containers currently skipped by broad rules.",
        ))
    empty_rate = float(summary["empty_output_rate"])
    if empty_rate > 0.01:
        improvements.append(_improvement(
            "P0",
            "empty extraction",
            f"{empty_rate:.2%} of labeled pages returned empty readable text.",
            "Avoid falling back to raw HTML when parsing yields no text; record an explicit extraction failure and add parser recovery.",
        ))
    raw_fallback_rate = float(summary["raw_html_fallback_rate"])
    if raw_fallback_rate > 0:
        improvements.append(_improvement(
            "P0",
            "raw HTML fallback",
            f"{raw_fallback_rate:.2%} of labeled pages returned the original HTML string when parsed text was empty.",
            "Return an explicit empty/failure result instead of feeding tag names, attributes, and scripts into topic scoring.",
        ))
    decode_repair_rate = float(summary["decode_repair_rate"])
    if decode_repair_rate > 0:
        modes = summary.get("decode_repair_modes", {})
        replacement_count = int(modes.get("replacement-retry", 0)) if isinstance(modes, dict) else 0
        improvements.append(_improvement(
            "P0" if replacement_count else "P1",
            "input encoding robustness",
            (
                f"{decode_repair_rate:.2%} of pages required encoding handling; "
                f"{replacement_count} required replacement retry."
            ),
            (
                "Make HTML text extraction tolerant of surrogate-escaped bytes while preserving an explicit encoding diagnostic."
                if replacement_count
                else "Keep the byte-preserving diagnostic path and add malformed-encoding monitoring to capture quality dashboards."
            ),
        ))
    quality = summary["readability_positive_coverage"]
    if float(quality["recall"]) < 0.95:
        improvements.append(_improvement(
            "P1",
            "readability positive coverage",
            f"Only {float(quality['recall']):.3f} of corrected-content Dragnet pages are marked probably readable.",
            "Audit misses by gold-length and HTML-layout slices, then calibrate fixed score/length thresholds without inventing negative labels.",
        ))
    probes = report.get("quality_reward_probes")
    if isinstance(probes, dict) and probes.get("status") == "ok":
        for name, payload in probes["invariants"].items():
            if float(payload["rate"]) < 1.0:
                if name == "sidebar_layout_class_preserves_clean_reward":
                    improvements.append(_improvement(
                        "P0",
                        "attribute noise scope",
                        (
                            "A clean article inside <body class='page-sidebar'> was treated as template noise in "
                            f"{int(payload['checked']) - int(payload['passed'])}/{int(payload['checked'])} probes."
                        ),
                        "Do not apply subtree-suppression class tokens such as sidebar to the html/body layout containers.",
                    ))
                    continue
                improvements.append(_improvement(
                    "P0",
                    "reward shaping",
                    f"Reward invariant {name} passed {int(payload['passed'])}/{int(payload['checked'])} probes.",
                    "Refine page-quality evidence or reward ordering before using it as an online FTRL target.",
                ))
        branch_probes = probes.get("reward_branch_probes")
        if isinstance(branch_probes, dict):
            for branch, payload in branch_probes.get("by_branch", {}).items():
                if float(payload.get("rate", 0.0)) < 1.0:
                    improvements.append(_improvement(
                        "P0",
                        "reward algebra",
                        f"Reward branch {branch} passed {int(payload.get('passed', 0))}/{int(payload.get('checked', 0))} probes.",
                        "Fix hub/duplicate/fail-open reward branch semantics before online model updates depend on them.",
                    ))
    improvements.append(_improvement(
        "P2",
        "reward ground truth",
        "Dragnet has no topic, downstream discovery-gain, duplicate-pair, or fetch-cost labels.",
        "Build a time-split crawl replay set before treating shaped reward as validated frontier utility.",
    ))
    return improvements


def _improvement(priority: str, area: str, evidence: str, action: str) -> dict[str, str]:
    return {"priority": priority, "area": area, "evidence": evidence, "action": action}


def _document_manifest(document: DragnetDocument) -> dict[str, object]:
    return {
        "split": document.split,
        "page_id": document.page_id,
        "html_bytes": document.html_bytes,
        "gold_bytes": document.gold_bytes,
        "html_sha256": document.html_sha256,
        "gold_sha256": document.gold_sha256,
    }


def _input_fingerprint(documents: Iterable[DragnetDocument]) -> str:
    digest = hashlib.sha256()
    for document in sorted(documents, key=lambda item: (item.split, item.page_id)):
        digest.update(
            f"{document.split}\0{document.page_id}\0{document.html_sha256}\0{document.gold_sha256}\n".encode()
        )
    return digest.hexdigest()


def _dragnet_gold_sections(corrected: str) -> tuple[str, str, str]:
    main, marker, comments = corrected.partition(_CORRECTED_COMMENT_MARKER)
    normalized_main = _normalize_text(main)
    normalized_comments = _normalize_text(comments) if marker else ""
    normalized_all = _normalize_text(f"{normalized_main} {normalized_comments}")
    return normalized_main, normalized_comments, normalized_all


def _canonical_split(split: str) -> tuple[str, str]:
    aliases = {
        "train": ("training", "training.txt"),
        "training": ("training", "training.txt"),
        "test": ("test", "test.txt"),
        "testing": ("test", "test.txt"),
    }
    try:
        return aliases[split.casefold()]
    except KeyError as exc:
        raise ValueError("split must be one of: train, training, test, testing") from exc


def _requested_splits(split: str) -> tuple[str, ...]:
    if split.casefold() == "both":
        return ("training", "test")
    canonical, _filename = _canonical_split(split)
    return (canonical,)


def _normalize_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", html_lib.unescape(value)).casefold()
    return " ".join(normalized.split())


def _tokens(value: str) -> list[str]:
    return [match.group(0) for match in _TOKEN_RE.finditer(value)]


def _prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def _token_lcs_length(gold: list[str], predicted: list[str], *, limit: int = 3_000) -> int | None:
    if len(gold) > limit or len(predicted) > limit:
        return None
    if len(gold) < len(predicted):
        shorter, longer = gold, predicted
    else:
        shorter, longer = predicted, gold
    previous = [0] * (len(shorter) + 1)
    for longer_token in longer:
        current = [0]
        for index, shorter_token in enumerate(shorter, start=1):
            if longer_token == shorter_token:
                current.append(previous[index - 1] + 1)
            else:
                current.append(max(previous[index], current[-1]))
        previous = current
    return previous[-1]


def _sequence_similarity(gold: str, predicted: str, *, limit: int = 200_000) -> float | None:
    if len(gold) > limit or len(predicted) > limit:
        return None
    return SequenceMatcher(None, gold, predicted, autojunk=True).ratio()


def _row_readable(row: dict[str, object]) -> bool:
    signal = row.get("readability_signal")
    return isinstance(signal, dict) and signal.get("is_probably_readable") is True


def _metric_distribution(rows: Iterable[dict[str, object]], field: str) -> dict[str, float | int | None]:
    values = [
        float(row[field])
        for row in rows
        if field in row and isinstance(row[field], (int, float)) and not isinstance(row[field], bool)
    ]
    if not values:
        return {"count": 0, "mean": None, "p50": None, "p95": None, "min": None, "max": None}
    ordered = sorted(values)
    return {
        "count": len(values),
        "mean": statistics.fmean(values),
        "p50": _percentile(ordered, 0.50),
        "p95": _percentile(ordered, 0.95),
        "min": ordered[0],
        "max": ordered[-1],
    }


def _signal_metric_distribution(rows: Iterable[dict[str, object]], field: str) -> dict[str, float | int | None]:
    projected = []
    for row in rows:
        signal = row.get("readability_signal")
        if isinstance(signal, dict):
            projected.append({field: signal.get(field)})
    return _metric_distribution(projected, field)


def _percentile(ordered: list[float], fraction: float) -> float:
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1, round((len(ordered) - 1) * fraction)))
    return ordered[index]


def _rate(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def _group_rows(rows: Iterable[dict[str, object]], field: str) -> dict[str, list[dict[str, object]]]:
    grouped: dict[str, list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        grouped[str(row.get(field, "unknown"))].append(row)
    return dict(grouped)


def _gold_length_bucket(token_count: int) -> str:
    if token_count < 50:
        return "short_lt_50"
    if token_count < 200:
        return "medium_50_199"
    if token_count < 800:
        return "long_200_799"
    return "very_long_ge_800"


def _html_size_bucket(byte_count: int) -> str:
    if byte_count < 50_000:
        return "small_lt_50kb"
    if byte_count < 250_000:
        return "medium_50_249kb"
    if byte_count < 1_000_000:
        return "large_250_999kb"
    return "very_large_ge_1mb"


def _language_bucket(page_html: str, gold_text: str) -> str:
    metadata = _language_metadata(page_html)
    if metadata:
        return metadata.split("-", 1)[0].split("_", 1)[0].casefold()
    letters = [char for char in gold_text if char.isalpha()]
    if not letters:
        return "unknown"
    cjk = sum(_is_cjk(char) for char in letters)
    latin = sum("LATIN" in unicodedata.name(char, "") for char in letters)
    if cjk / len(letters) >= 0.20:
        return "cjk"
    if latin / len(letters) >= 0.80:
        return "latin-unknown"
    return "mixed-or-other"


def _language_metadata(page_html: str) -> str | None:
    matched = _HTML_LANG_RE.search(page_html[:32_768])
    if matched is not None:
        return matched.group(2).strip()
    matched = _META_LANGUAGE_RE.search(page_html[:65_536])
    if matched is not None:
        return matched.group(2).split(",", 1)[0].strip()
    return None


def _is_cjk(char: str) -> bool:
    codepoint = ord(char)
    return (
        0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0x3040 <= codepoint <= 0x30FF
        or 0xAC00 <= codepoint <= 0xD7AF
    )


def _probe_body(gold_text: str) -> str:
    body = " ".join(gold_text.split())
    if not body:
        body = "A useful article body with enough natural language to test readable-page quality evidence."
    while len(body) < 180:
        body = f"{body} {body}"
    return body[:6_000]


def _probe_noise(body: str) -> str:
    base = "Navigation login register subscribe advertisement promoted related share privacy terms topic keyword "
    target_length = max(600, min(12_000, len(body) * 3))
    return (base * (target_length // len(base) + 1))[:target_length]


def _stable_key(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


__all__ = [
    "BENCHMARK_PROFILE",
    "DEFAULT_SEED",
    "DragnetDocument",
    "load_dragnet_documents",
    "run_readable_text_benchmark",
    "score_text_pair",
]
