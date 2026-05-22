# LangExtract

## What To Borrow

- LangExtract frames LLM extraction as structured information extraction from unstructured text, with user-defined instructions and examples.
- Its useful design point for WebArchiver is source grounding: extracted entities should map back to the source text so reviewers can verify whether the output is actually supported.
- Few-shot examples and schema-shaped output are first-class controls, which matches WebArchiver's Generated Spec and validation-driven repair loop.
- Long-document extraction uses chunking, parallelism, and multiple passes for recall; WebArchiver should keep that as an offline/runtime design option, not as a hot operator endpoint default.

## WebArchiver Decision

Generated crawler run summaries already record compact saved-information evidence: saved record counts, structured field counts, low-noise readability, useful text digest uniqueness, near-duplicate advisory counts, failed quality metrics, failed schema fields, provenance failures, and confidence failures. The immediate integration should therefore be a compact usefulness pressure profile, not a raw extraction store.

`GET /api/generated-scripts/usefulness-pressure-profile` returns `langextract-unstructured-inspired-generated-usefulness-pressure-profile-v1` with `source=generated_script_runs.saved_information_summary_and_validation_evidence`. It reads `saved_information_summary` and validation evidence, then emits `pressure_signal_counts`, `recommended_action_counts`, bounded `run_profiles`, `pressure_score`, `pressure_signals`, and `recommended_action`.

The compact `pressure_signals` are `field_grounding_gap`, `template_noise_pressure`, `saved_information_gap`, `near_duplicate_pressure`, and `low_useful_text_diversity`. Recommended actions are low-cardinality repair hints such as `add_or_repair_field_grounding`, `tighten_save_policy_template_noise`, `improve_saved_information_capture`, `tighten_near_duplicate_storage_skip_policy`, `review_useful_text_diversity`, or `monitor`.

`usefulness_policy.grounding_reference=langextract_source_grounded_extractions`. Field grounding gaps are ranked ahead of template-noise and near-duplicate pressure because an unsupported field is more dangerous than a low-value readable text block.

## Boundaries

- `bounded_run_profiles`
- `not_raw_text_store`
- `not_source_span_store`
- `not_storage_skip_decision`
- `not_training_job`
- `not_auto_script_promotion`
- `raw_urls_not_returned`
- `raw_field_values_not_returned`
- `raw_script_source_not_returned`

The profile does not persist source spans, raw page text, raw field values, URLs, prompts, completions, or script source. It also does not execute a crawler, train a model, skip storage, delete payloads, or promote a generated script.

## Source

- GitHub: https://github.com/google/langextract
