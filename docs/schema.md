# 数据模型说明

## 如何使用本文

本文描述的是 WebArchiver 的目标数据模型，同时明确指出当前仓库里的三层现实：

- Alembic 迁移层已经声明了哪些表（见下方"迁移层完整表清单"）
- `src/webarchiver/db/models.py` 当前映射了哪些 ORM 模型（见下方"ORM 映射现状"表格）
- 主文档把哪些结构视为未来稳定契约

本文的核心价值在于：通过迁移层表清单和 ORM 映射现状表格，读者可以快速判断任何一张表属于"已存在且已映射"、"已存在但未映射"、还是"仅作为目标契约"。

因此，本文不是“ORM 已完全覆盖”的宣称。若要看当前偏差，请配合阅读 `docs/current-state-and-architecture-debt.md`。

## 当前对齐状态摘要

当前仓库里，至少存在以下几类差异：

- 初始 Alembic 迁移已经创建了多用户、工作区、令牌和审计相关表（已决策移除，见下方说明）
- `db/models.py` 当前更偏向抓取运行时、artifact、route package 和 trial staging 模型
- 历史 `script_routes` 表和 `src/webarchiver/routes/` 模块已经退休，主文档不再把它视为未来默认路由真相
- 迁移 0003 删除了旧 `crawl_jobs` 和 `crawl_frontier` 表；迁移 0025 以新的调度事实语义重新引入 `crawl_jobs`，并新增 `frontier_attempts`
- 当前 frontier 不恢复旧通用 frontier 队列表；URL 身份、topic frontier 状态、crawl job、attempt、lease、host budget 和 learning event 已拆成不同事实表
- `db/enums.py` 中旧 `FrontierStatus`、`CrawlJobStatus` 枚举已清理

因此，后续实现若依赖某张表，需要先确认它属于：

- 已在迁移中存在并已被 ORM 映射
- 已在迁移中存在但尚未被 ORM 完整映射
- 仅作为目标契约存在，尚需补齐

## 身份与授权（已移除）

以下表在 Alembic 初始迁移中存在，但已决策不作为项目目标保留：

- `users`
- `workspaces`
- `workspace_members`
- `plan_limits`
- `access_tokens`
- `audit_logs`

这些表已由迁移 `0009_cleanup_identity_workspace_schema` 清理移除。项目不需要多用户多工作区模型。

## 代码表

### `scheme_codes`

协议整数码，例如 `http`、`https`。

### `request_method_codes`

请求方法整数码，例如 `get`、`post`。

### `content_type_codes`

内容类型整数码。

这些表已经稳定，是脚本和平台共享的基础字典。

## 域名与 URL

### `apex_domains`

按 apex hostname 聚合统计、冷却和未来域级策略。

`apex_hostname` 使用 public-suffix-aware registered domain（eTLD+1，包含 PSL private domains）作为规范值；例如 `forum.example.co.uk` 归到 `example.co.uk`，`bar.github.io` 归到 `bar.github.io`，避免把不同站点错误折叠到 `co.uk` 或 `github.io` 这样的公共/私有后缀。迁移 `0039_backfill_psl_apex_domains` 会按现有 `full_domains` 的旧 `(subdomain, apex_hostname)` 还原 host，用同一 PSL 规则重算规范 apex/subdomain，合并已存在的目标 `full_domains`，并重写 `urls.full_domain_id` 与 `frontier_ready_queue` 的 `full_domain_id` / `apex_domain_id`。当某个旧 apex 只映射到单一新 apex 时，迁移也会把 `host_budget_states` 和 `domain_route_packages` 的 apex FK 指向新 row；若同一旧 apex 会拆到多个新 apex，则保守跳过这些只含 apex FK 的聚合表，避免把历史预算或 route package 错配到任一新站点。该迁移是 one-way data backfill，不读取 payload、不创建新 frontier queue，也不执行抓取。

### `full_domains`

指向 `apex_domains` 的完整域名表；apex 域名的 `subdomain` 为 `NULL`。

### `urls`

统一 URL 表。唯一性基于：

- `full_domain_id`
- `scheme_code`
- `method_code`
- `path`

其中 `path` 包含 query，不包含 fragment。

### 当前状态说明

- 目标模型继续保留这一组合。
- 迁移和 ORM 都已经围绕该模型工作。
- 身份与工作区模型已决策移除；迁移 `0009_cleanup_identity_workspace_schema` 已删除旧 `workspace_id` / `user_id` / reviewer 外键残留。

## 脚本登记与治理

### `crawler_scripts`

最小脚本登记表，记录：

- 脚本路径
- 状态
- 审核时间与审核说明
- 是否 active

### `script_trials`

脚本 trial 执行记录，记录：

- `capture_kind`
- `capture_id`
- `ddl_mode`
- `success`
- `self_validation_passed`
- `validation_report_json`

### `generated_script_runs`

AI 生成脚本流水线的审计记录。每次 `POST /api/generated-scripts` 收到至少一个带非空 `url` 的 sample，并完成可选 deterministic `site_structure` enrichment、sample summarization、profile、generate、register、evaluate 后，平台会写入一条 run 记录并在响应中返回 `run_id`。

该表记录：

- `script_id`
- provider / pipeline stage / status
- 模型 lineage：`model`、`provider_id`、`provider_name`、`base_url`、`wire_api`
- `acceptance_status` 与 `acceptance_reason`
- `samples_json`（保存送入 profile / generate 的增强 samples，可包含 `site_structure` 和 `ai_summary`）
- `sample_summaries_json`
- `profile_json`
- `generation_json`
- `evaluation_json`
- `registration_json`
- `lineage_json`

API key、token、password 等 secret 不进入 `lineage_json`。操作员可通过 `GET /api/generated-scripts/runs/{run_id}` 查询该次生成的公开审计证据；`GET /api/generated-scripts/runs` 的列表摘要和 `GET /api/generated-scripts/runs/{run_id}` 的详情响应会在存在有效 generation `extraction_schema` 或 Generated Spec `compiled_script_plan.extraction_schema` 时返回 `extraction_schema_summary`，在 generation plan / compiled plan template hints 携带 `generated_spec_save_policy` 时返回 `save_policy_summary`，在 Generated Spec 字段质量约束存在时返回 `field_quality_summary`，在 Generated Spec evidence 存在时返回 `generated_spec_manifest_summary.profile=airbyte-inspired-generated-spec-manifest-summary-v1`，把 `generated_spec_review_summary` 中的 `record_identity`、`workflow_graph`、route/capability 摘要和 `generated_spec_comparable` 的稳定 `manifest_hash` 汇总成 compact manifest review surface；该 hash 使用 canonical JSON（key 排序、紧凑 separators）计算，因此同一 manifest 只因字段顺序变化不会改变。列表/详情都不复制完整 manifest 到摘要中，完整 `generated_spec` / `generated_spec_comparable` 仍保存在 `generation_json`。在 samples 携带 HTML/text 结构化证据时返回 `site_structure_summary`，在 evaluation 携带 benchmark scoring 时返回 `benchmark_score_summary`，在 trial result 携带 `browser_action_trace` / `browser_trace` / `trace` 时返回 `browser_trace_summary.profile=playwright-stagehand-inspired-browser-action-trace-summary-v1`，用 action/failed counts、tool/action names、canonical trace digest 和 bounded failed preview 提供 compact browser evidence，并声明 `raw_trace_persisted=false`、`raw_dom_snapshot_persisted=false`、`not_playwright_trace_zip`、`not_dom_snapshot_store` 和 `not_screenshot_store`；trial result 中 `success=false` 时还会返回 `runtime_failure_summary.profile=generated-crawler-runtime-failure-summary-v1`，只汇总 trial count、failed trial count 和低基数 error kind profiles，raw-like / URL-like / stack-like error kind 会归并为 `runtime_error`，不返回 raw URL 或 raw error text；在逐 URL `benchmark_expectation.quality_expectations` 存在时返回 `benchmark_quality_summary`，用于快速查看涉及哪些 quality metric、哪些 metric 失败，以及每个 metric result 的 `expected_values`、`actual_values`、`actual_count`、`missing_actual_count`、`failed_url_count`、bounded `failed_urls`、bounded `failed_examples` 和可回传模型或 reviewer 的 `repair_hint`；`expected_useful_text_digest` mismatch 会把 expected / actual digest 写入这些 compact summary 字段，目标 evidence 是 `readable_text_extraction.readability_signal.useful_text_signature.digest`。同一 readability signal 也可携带 `near_duplicate_signature.profile=simhash-inspired-readable-near-duplicate-signature-v1`、`fingerprint_hex` 和 limitations `near_duplicate_evidence_only` / `not_deduplication_decision`，作为 reviewer 判断轻微改写正文是否近似重复的 compact evidence，不作为 benchmark 自动去重 gate。`failed_examples` 会为失败 URL 保留该 metric 的 expected / actual 观测值，`repair_hint.profile=guardrails-inspired-benchmark-quality-repair-v1` 会把失败 metric 绑定到建议修复的 evidence target。列表/详情还会在存在 benchmark expectation 时返回 `validation_outcome_summary.profile=great-expectations-guardrails-inspired-generated-validation-outcomes-v1`，用 `quality_gate_status`、pass/fail counts、failed quality metrics、failed schema fields、confidence/provenance failure counts 和 repair targets 表示 runtime validation outcome；在存在 Generated Spec validation repair 或 workflow evaluation repair 时返回 `repair_attempt_summary.profile=guardrails-instructor-inspired-generated-repair-attempt-summary-v1`，只汇总 generation/evaluation repair attempt counts、evaluation repair cycle count 和 `repair_attempt_source_counts`，不复制 raw validation errors、raw evaluation feedback、raw URL、raw field value 或 raw prompt/completion；在 workflow 生成浏览器升级建议时返回 `browser_escalation_summary.profile=stagehand-browser-use-inspired-browser-escalation-summary-v1`，只保留 current/recommended runtime mode、trigger、reason count 和 reasons，用于人工判断是否需要 selective render，不复制 raw validation payload 或 raw URL；limitations 包含 `summary_only`、`not_raw_validation_store`、`not_prompt_retry`、`not_auto_activation_decision`、`not_automatic_trial_rerun` 和 `not_runtime_browser_capability_grant`。

`benchmark_quality_summary.metric_results`、`metrics` 和 `failed_metrics` 是 bounded preview，不是完整 metric catalog；summary 会暴露 `metric_result_limit`、`metric_result_count`、`metric_result_total_count`、`metric_result_truncated`、`metric_limit`、`metric_count`、`metric_total_count`、`metric_truncated`、`failed_metric_limit`、`failed_metric_count`、`failed_metric_total_count` 和 `failed_metric_truncated`。`benchmark_quality_summary.metric_results[*].failed_urls` 和 `failed_examples` 也是 bounded preview，不是完整失败列表；每个 metric result 同时暴露 `failed_url_preview_limit`、`failed_url_preview_count`、`failed_url_preview_truncated`、`failed_example_preview_limit`、`failed_example_preview_count` 和 `failed_example_preview_truncated`。

`max_evaluation_repair_cycles` 是 `POST /api/generated-scripts` 的 workflow 参数，不新增表。它只在 `use_generated_spec=true` 时生效：workflow 把 evaluation 中失败 schema fields、`benchmark_expectation.quality_expectations` 失败、`benchmark_expectation.schema_field_expectations` 失败、`benchmark_expectation.example_expectations`、trial runtime failures 和 `selector_relocation_evidence` 中 `needs_review` / `rejected` 的 selector drift evidence 聚合为 compact `evaluation_repair_feedback`，并调用 `generate_spec(..., previous_evaluation_failures=[...])`，通过 `previous_evaluation_failures` 参数重新生成 Generated Spec、编译脚本、注册并评估。多轮 repair 会把前面每一轮 compact feedback 累计传入下一次 `generate_spec`，使模型同时看到早期失败字段、质量门禁和后续 runtime/schema/selector drift 失败，而不是只看到最近一次失败。该 feedback 包含 `failed_schema_fields`、`failed_schema_field_counts`、`failed_quality_metrics`、`failed_quality_metric_counts`、`quality_repair_hints`、`save_policy_repair_directives`、`failed_benchmark_schema_fields`、`failed_benchmark_schema_field_counts`、`benchmark_schema_repair_hints`、`benchmark_example_failed_trial_count`、`example_repair_directives.profile=autoscraper-inspired-generated-example-repair-v1`、`selector_drift_failed_trial_count`、`selector_drift_repair_directives.profile=scrapling-robula-inspired-generated-selector-drift-repair-v1`、`runtime_failed_trial_count`、`runtime_failure_profiles`、benchmark confidence/provenance failure counts、均值 fill rate 和 compact acceptance status / reason；selector drift directive 只保留字段名、decision counts、similarity buckets、candidate count total 和 field profiles，accepted relocation 只作为 observation，不触发 repair；runtime failure profile 只保留短的低基数 error kind，raw-like / URL-like / stack-like error kind 会归并为 `runtime_error`；raw-like acceptance reason 会按 status 归并；不复制 raw selector、raw DOM、raw URL、raw field value、raw example value、raw error text、benchmark expected/actual 或完整 validation report，并带有 `not_raw_example_values`、`raw_selectors_not_returned` 和 `raw_dom_not_returned` limitation。`save_policy_repair_directives.profile=crawl4ai-readability-inspired-generated-save-policy-repair-v1` 只在 readability / template-noise / useful-text digest 类 benchmark quality failure 存在时出现，内容包括失败 metric 列表、建议保存的 useful information、应避开的 template noise、prefer/avoid selector strategy、`browser_escalation_signals.rendered_content_required=true` 和 `directive_only` / `not_automatic_runtime_change` / `not_raw_benchmark_values` / `not_raw_urls` 限制。`example_repair_directives` 来自 benchmark case `metadata.wanted_examples`、`metadata.negative_examples` 和 `metadata.field_examples` 的 bounded digest profiles，只用于下一轮 Generated Spec 修复 selector artifact / save policy，不是 AutoScraper learned selector model；`selector_drift_repair_directives` 也只是 compact Generated Spec repair input，不是 selector relocation runtime，也不会自动 promotion 或自动采用 relocated selector。即时响应会返回 `evaluation_repair_attempts` 和 `evaluation_repair_cycles_used` 作为 compact attempt evidence；`generated_script_runs.generation_json`、`evaluation_json` 和 `script_id` 记录最终尝试的生成与评估结果，并额外保存 compact `generated_spec_repair_summary` / `evaluation_repair_summary`，供列表/详情派生 `repair_attempt_summary` 和 scorecard 聚合。accepted 且 schema 字段全通过、没有失败 quality metric / benchmark schema field、没有 runtime failure、且没有 `needs_review` / `rejected` selector drift evidence 的 validation report 不触发 repair feedback；legacy `generate()` 路径不进入该循环；该循环不自动晋升脚本、不写新 promotion 表。

generated run 列表/详情的 `saved_information_summary.profile=generated-crawler-saved-information-summary-v1` 还会从 trial results 汇总 `saved_record_count`、`structured_field_count`、readability / quality evidence，并在可从 `record_identity`、`saved_records`、`records`、`structured_fields` 或 `fields` 推导记录身份时输出 `record_identity_evidence.profile=airbyte-singer-inspired-saved-record-identity-v1`。该 evidence 只保存 bounded identity digest、field names、digest count、truncation flag 和 hashed cursor evidence，不保存 raw record value，不建立 entity store，也不是 deduplication decision。若 trial results 中有多个 SimHash `near_duplicate_signature.fingerprint_hex` 且 hamming distance 小于等于 8，summary 会附加 `near_duplicate_storage_skip_advisory.profile=simhash-inspired-generated-near-duplicate-storage-skip-advisory-v1`，记录 `observed_fingerprint_count`、完整 `near_duplicate_candidate_count`、`near_duplicate_cluster_count` 和 bounded `candidate_pairs`；pair preview 用 `candidate_pair_limit`、`candidate_pair_count` 和 `candidate_pair_truncated` 暴露边界。它只使用 compact fingerprint，不返回 raw text / raw URL，limitations 包含 `compact_advisory_only`、`not_storage_skip_decision`、`not_payload_delete_decision` 和 `not_exact_content_hash`。

`GET /api/generated-scripts/validation-outcome-scorecard` 的响应是 whylogs-inspired compact profile，不是新表。`validation_outcome_scorecard.profile=whylogs-inspired-generated-validation-profile-v1` 会从最近 generated run summaries 中读取 `validation_outcome_summary`，输出 input/profiled/unprofiled run counts、trial / validated trial counts、expectation pass/fail counts、pass rate、`quality_gate_status_counts`、`acceptance_status_counts`、failed quality metric profiles、failed schema field profiles 和 repair target profiles。limitations 包含 `compact_profile_only`、`recent_runs_only`、`not_raw_validation_store`、`not_prompt_retry`、`not_auto_script_promotion` 和 `not_drift_detector`。

`GET /api/generated-scripts/saved-information-scorecard` 的响应是 Unstructured-inspired compact profile，不是新表。`saved_information_scorecard.profile=unstructured-inspired-generated-saved-information-profile-v1` 会从最近 generated run summaries 中读取 `saved_information_summary`，输出 input/profiled/unprofiled run counts、trial / successful trial counts、saved record / structured field counts、readability / low-noise readable counts、useful text digest counts、near-duplicate fingerprint counts、`near_duplicate_storage_skip_advisory_run_count`、`near_duplicate_storage_skip_candidate_count`、`near_duplicate_storage_skip_cluster_count`、record identity evidence coverage、field profiles、failed quality metric profiles 和 failed schema field profiles。limitations 包含 `compact_profile_only`、`recent_runs_only`、`not_raw_text_store`、`not_element_store`、`not_entity_resolution` 和 `not_auto_script_promotion`；它不新增 element table、不复制 raw saved values，也不做 entity resolution、storage-skip 或 payload deletion。

`GET /api/generated-scripts/usefulness-pressure-profile` 的响应是 LangExtract / Unstructured-inspired compact pressure profile，不是新表。`langextract-unstructured-inspired-generated-usefulness-pressure-profile-v1` 会从最近 generated run summaries 中读取 `saved_information_summary` 与 validation evidence，`source=generated_script_runs.saved_information_summary_and_validation_evidence`，输出 input/profiled/unprofiled run counts、`pressure_run_count`、`pressure_signal_counts`、`recommended_action_counts`、bounded `run_profiles`、`run_profile_limit`、`run_profile_count`、`run_profile_total_count` 和 `run_profile_truncated`。每个 run profile 只保存 run/script id、acceptance status、`pressure_score`、`pressure_signals`、`recommended_action`、saved-information hit rate、low-noise readable rate、template noise max、useful text uniqueness、near-duplicate candidate / cluster counts、failed quality/schema field counts 和 provenance/confidence failure counts。`pressure_signals` 包含 `field_grounding_gap`、`template_noise_pressure`、`saved_information_gap`、`near_duplicate_pressure` 和 `low_useful_text_diversity`，recommended action 可输出 `add_or_repair_field_grounding`、`tighten_save_policy_template_noise`、`improve_saved_information_capture`、`tighten_near_duplicate_storage_skip_policy`、`review_useful_text_diversity` 或 `monitor`。`usefulness_policy.grounding_reference=langextract_source_grounded_extractions`，并声明 raw text / raw field values 不持久化或返回。limitations 包含 `compact_profile_only`、`recent_runs_only`、`bounded_run_profiles`、`not_raw_text_store`、`not_source_span_store`、`not_storage_skip_decision`、`not_training_job`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_field_values_not_returned` 和 `raw_script_source_not_returned`；它只提供 generated crawler usefulness repair 排序 evidence，不保存 source span、raw text、raw URL、raw field value 或脚本源码，也不执行 storage-skip、训练、crawler 或 promotion。

`GET /api/generated-scripts/structured-metadata-scorecard` 的响应是 extruct-inspired compact profile，不是新表。`extruct-inspired-generated-structured-metadata-profile-v1` 会从最近 generated run summaries 中读取 `structured_metadata_summary`，该 summary 来自 trial result 的 `result.structured_metadata` / `result.embedded_metadata` / `result.extruct`。profile 输出 structured metadata hit rate、item count、`json_ld` / `microdata` / `rdfa` / `opengraph` / `microformats` / `dublin_core` vocabulary counts、bounded type profiles 和 bounded field profiles。limitations 包含 `not_raw_metadata_store`、`not_raw_metadata_values`、`not_entity_resolution`、`not_schema_org_validation`、`raw_urls_not_returned` 和 `not_auto_script_promotion`；因此它只记录 embedded structured metadata 的覆盖形状，不保存 raw metadata values、raw URL、raw title、raw author 或 page text。

`GET /api/generated-scripts/quality-improvement-profile` 的响应是 whylogs / Evidently-inspired compact trend profile，不是新表。`quality_improvement_profile.profile=whylogs-evidently-inspired-generated-quality-improvement-profile-v1` 会从最近 generated run summaries 中读取 `saved_information_summary`、`validation_outcome_summary` 和 `runtime_failure_summary`，按 script 对 first/latest run 输出 saved-information hit rate、low-noise readable rate、validation gate、repair pressure penalty 组成的 quality score，并暴露 `quality_score_delta`、`saved_information_hit_rate_delta`、`low_noise_readable_rate_delta`、repair-pressure deltas、`latest_acceptance_status`、`improvement_status` 和 `improvement_status_counts`。`script_profiles` 是 bounded preview，并用 `script_profile_limit`、`script_profile_count`、`script_profile_total_count` 和 `script_profile_truncated` 标明边界。limitations 包含 `compact_profile_only`、`recent_runs_only`、`bounded_script_profiles`、`not_time_series_store`、`not_model_training_signal`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned`、`raw_field_values_not_returned` 和 `raw_text_not_returned`；它只提供 operator 趋势 evidence，不返回 raw URL、raw saved value、raw text、validation payload、脚本源码或 worker identity，也不训练模型、创建 repair job、执行 crawler 或晋升脚本。

`GET /api/generated-scripts/learning-backlog-profile` 的响应是 Evidently / Guardrails-inspired compact learning backlog profile，不是新表。`generated_learning_backlog_profile.profile=evidently-guardrails-inspired-generated-learning-backlog-profile-v1` 会从最近 generated run summaries 中读取 `validation_outcome_summary`、`runtime_failure_summary`、`saved_information_summary` 和 selector drift compact evidence，只保留每个 script 的 latest run，并把 validation failures、template noise、schema failures、runtime failures、saved-information gap、low-noise gap、near-duplicate storage pressure 和 selector drift 转成低基数 learning signals。响应包含 `learning_priority_counts`、`learning_signal_counts`、bounded `backlog_items`、`learning_backlog_item_limit`、`learning_backlog_item_count`、`learning_backlog_item_total_count` 和 `learning_backlog_item_truncated`；item 只包含 script/run id、priority、score、signals 和 recommended focus，例如 `tighten_save_policy_template_noise`、`repair_schema_extraction`、`stabilize_runtime_execution`、`improve_saved_information_capture`、`tighten_near_duplicate_storage_skip_policy`、`repair_selector_artifact` 或 `monitor_quality_regression`。limitations 包含 `compact_profile_only`、`recent_runs_only`、`bounded_backlog_items`、`not_training_job`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`raw_text_not_returned` 和 `raw_script_source_not_returned`；它只提供模型/spec/save-policy 改进排序 evidence，不创建训练任务、repair job、crawler run、promotion 或 cursor advancement，也不返回 raw URL、raw field value、raw text、validation payload 或脚本源码。

`GET /api/generated-scripts/selector-robustness-scorecard` 不新增表；它读取最近 generated run 的 `generation_json` selector artifacts，返回 `robula-scrapling-inspired-generated-selector-robustness-profile-v1`。profile 输出 selector artifact / primary selector / fingerprint / fallback counts、robust artifact rate、`risk_counts` 和 bounded field profiles；risk label 包含 missing primary selector、missing selector fingerprint、missing fallback selector、missing DOM region、missing/low confidence threshold、absolute XPath、positional selector 和 dynamic-token-heavy selector。它只返回低基数 lint evidence，不返回 raw selector、raw DOM、raw URL 或 raw field value，也不是 Robula+ XPath generator、Scrapling automatch runtime、selector relocation runtime、auto selector promotion 或脚本自动晋升。

`GET /api/generated-scripts/learning-export-capacity-plan` 的响应是 Label Studio / MLflow / Delta-inspired compact learning export capacity plan，不是新表。`label-studio-mlflow-delta-inspired-generated-learning-export-capacity-plan-v1` 会按 `expected_run_count`、`average_compact_row_bytes`、`learning_backlog_candidate_rate`、`validation_holdout_fraction`、`retained_export_window_count` 和 `shard_count` 估算 generated run learning evidence snapshot 的 `estimated_learning_candidate_row_count`、training/validation rows、`estimated_export_row_count`、总 GiB 和 per-shard rows/bytes。`compact_row_shape` 只保留 script/run id、export window、evidence schema version、acceptance status、learning priority/signals、recommended focus、quality counters、saved-information rates、runtime/selector buckets，以及人工 review / promotion / repair outcome labels；它显式声明 `raw_url_persisted=false`、`raw_text_persisted=false`、`raw_script_source_persisted=false` 和 `raw_prompt_persisted=false`。limitations 包含 `capacity_plan_only`、`not_runtime_export_job`、`not_training_job`、`not_model_registry`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`raw_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`；因此它只是离线学习证据容量诊断，不导出 raw validation、prompt、completion、URL、字段值、正文或脚本源码，也不启动训练/repair/crawler/promotion。

`GET /api/generated-scripts/learning-snapshot-manifest-plan` 的响应是 Delta CDF / OpenLineage-inspired compact snapshot manifest capacity plan，不是新表。`delta-openlineage-inspired-generated-learning-snapshot-manifest-plan-v1` 会按 `expected_export_row_count`、`average_manifest_entry_bytes`、`export_window_count`、`shard_count` 和 `checkpoint_interval_windows` 估算 `estimated_manifest_entry_count`、`estimated_manifest_bytes`、`estimated_checkpoint_count`、`estimated_rows_per_export_window` 和 `estimated_rows_per_shard_per_window`。`manifest_entry_shape` 只保留 `snapshot_id`、`export_window`、`shard_id`、schema version、source watermark、producer version、input profile digest、row/byte/stat counters 和 digest fields；它显式声明 `raw_url_persisted=false`、`raw_text_persisted=false`、`raw_script_source_persisted=false`、`raw_prompt_persisted=false` 和 `raw_completion_persisted=false`。`snapshot_boundaries` 声明 manifest + compact JSONL/Parquet parts、monotonic snapshot id、OpenLineage-style dataset facets without payloads、Delta CDF-style append snapshot manifest only 和 manual review gate。limitations 包含 `capacity_plan_only`、`not_runtime_export_job`、`not_snapshot_writer`、`not_delta_table`、`not_lineage_server`、`not_training_job`、`not_model_registry`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`raw_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`；因此它只是 snapshot manifest metadata 容量诊断，不新增 snapshot writer、Delta table、lineage server、训练、repair、crawler 或 promotion runtime。

`GET /api/generated-scripts/saved-field-coverage-plan` 的响应是 Singer / Great Expectations-inspired compact saved-field coverage capacity plan，不是新表。`singer-great-expectations-inspired-generated-saved-field-coverage-plan-v1` 会按 `expected_run_count`、`average_declared_field_count`、`observed_field_coverage_rate`、`average_field_evidence_row_bytes`、`retained_evidence_window_count` 和 `shard_count` 估算 declared field observations、`estimated_observed_field_evidence_count`、`estimated_missing_field_evidence_count`、retained evidence rows、总 TiB 和 per-shard sizing。`coverage_model=compact_saved_field_presence_and_quality_evidence`；`field_evidence_row_shape` 只保留 script id、field name hash、evidence window、schema version、presence/missing/non-empty/validation counters、template-noise bucket 和 saved-record bucket，并声明 raw URL、raw field value、raw text 和 raw script source 均不持久化。`coverage_boundaries` 声明 evidence source 是 `saved_information_summary_and_schema_validation_field_summary`，质量门槛是 manual review before spec/script promotion，missing field policy 是 aggregate gap without raw values。limitations 包含 `capacity_plan_only`、`not_runtime_field_store`、`not_training_job`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`raw_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`；因此它只是字段覆盖证据容量诊断，不保存 raw 字段值、不训练、不 repair、不执行爬虫或自动 promotion。

`GET /api/generated-scripts/content-near-duplicate-index-plan` 的响应是 datasketch / text-dedup / DataTrove-inspired compact MinHash LSH content near-duplicate index capacity plan，不是新表。`datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1` 会按 `expected_saved_record_count`、`retained_signature_window_count`、`minhash_permutation_count`、`minhash_hash_bytes`、`average_signature_metadata_bytes`、`lsh_band_count`、`average_lsh_bucket_entry_bytes`、`candidate_pair_rate`、`average_candidate_pair_row_bytes`、`shard_count` 和 `target_lsh_entries_per_shard` 估算 `estimated_signature_row_count`、`estimated_signature_bytes`、`estimated_lsh_bucket_entry_count`、`estimated_lsh_bucket_bytes`、`estimated_candidate_pair_count`、总 GiB/TiB、per-shard rows/bytes 和 `index_pressure`。`dedupe_model=compact_minhash_lsh_saved_content_signature_index`；`signature_row_shape`、`lsh_bucket_entry_shape` 和 `candidate_pair_row_shape` 只保留 site/window/band/hash key、record identity digest、MinHash signature bytes、useful text digest prefix、low-cardinality quality/template/field buckets 和 candidate-pair bucket，不持久 raw URL、raw text、raw field value 或 raw script source。`dedupe_boundaries.signature_source=saved_information_summary_useful_text_digest_and_readability_signal`，`index_strategy=minhash_lsh_candidate_generation_before_manual_storage_policy_activation`，`storage_skip_policy=manual_strategy_descriptor_required_before_runtime_skip`。limitations 包含 `capacity_plan_only`、`contract_plan_only`、`not_runtime_minhash_index`、`not_runtime_lsh_query`、`not_storage_skip_decision`、`not_payload_delete_decision`、`not_exact_content_hash`、`not_training_job`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_text_not_returned`、`raw_field_values_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`；因此它只是近重复正文 signature / LSH bucket / candidate pair sizing，不创建 runtime MinHash index、不查询 LSH、不跳过存储、不删除 payload、不训练或晋升脚本。

`GET /api/generated-scripts/recurring-schedule-capacity-plan` 的响应是 Dagster / Temporal / Kubernetes CronJob-inspired recurring schedule capacity plan，不是新表。`dagster-temporal-inspired-generated-recurring-schedule-capacity-plan-v1` 会按 `expected_site_count`、`topics_per_site`、`average_interval_hours`、`average_urls_per_run`、`average_schedule_row_bytes`、`worker_count` 和 `shard_count` 估算 `estimated_site_topic_schedule_count`、`estimated_daily_run_count`、`estimated_daily_url_budget`、daily compact schedule row bytes、worker pressure 和 per-shard schedule row sizing。`schedule_model=site_topic_recurring_generated_crawler_runs`；`schedule_row_shape` 只保留 site/topic/schedule/due bucket key、script/generated spec version、last success bucket、next due watermark 和 priority bucket，并声明 `raw_url_persisted=false`、`raw_page_text_persisted=false`、`raw_script_source_persisted=false`。响应还包含 `cronjob_control_plane.profile=kubernetes-cronjob-inspired-generated-schedule-control-plane-v1`，记录 `concurrency_policy`、`starting_deadline_seconds`、`successful_history_limit`、`failed_history_limit`、`time_zone`、missed-run policy、retained history rows/bytes 和 `scheduled_timestamp_field=due_at_bucket`；默认 `concurrency_policy=Forbid` 表示同一 site/topic 前一次运行未完成时跳过本次 due tick。`schedule_boundaries` 声明 trigger policy 是 due bucket + site/topic hash，dedupe key 是 site/topic/schedule version/due bucket，cursor policy 是 compact last-success / next-due watermark，learning feedback sink 仍是 generated runs 与 learning export snapshots，schedule activation 需要 manual review。limitations 包含 `capacity_plan_only`、`cronjob_control_plane_only`、`not_schedule_daemon`、`not_workflow_runtime`、`not_run_launcher`、`not_automation_request_creation`、`not_crawler_execution`、`not_training_job`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_page_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`；因此它只是 site_topic_recurring_generated_crawler_runs 容量诊断，不创建 automation request、不启动 workflow、不执行爬虫或训练。

`GET /api/generated-scripts/monitoring-window-capacity-plan` 的响应是 Dagster / NATS-inspired monitoring window capacity plan，不是新表。`dagster-nats-inspired-generated-monitoring-window-capacity-plan-v1` 会按 `expected_site_count`、`topics_per_site`、`monitoring_window_hours`、`average_interval_hours`、`average_urls_per_run`、`average_monitoring_row_bytes`、`worker_count` 和 `shard_count` 估算 `estimated_due_run_count`、`estimated_due_url_budget`、window compact row bytes、worker pressure 和 per-shard due row sizing。`monitoring_model=site_topic_due_window_generated_crawler_monitoring`；`monitoring_row_shape` 只保留 site/topic/due window/schedule version key、script/generated spec version、last success bucket、next due bucket 和 quality gate status，并声明 raw URL、page text 和 script source 均不持久化。`monitoring_boundaries` 声明 due window policy 是 `bounded_due_window_scan_by_site_topic_hash`，request creation 必须由 operator 或 scheduler 单独执行。limitations 包含 `capacity_plan_only`、`not_schedule_daemon`、`not_due_window_scan_runtime`、`not_automation_request_creation`、`not_crawler_execution`、`not_training_job`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_page_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`；因此它只是 due monitoring window sizing，不扫描运行时 due queue、不创建 request、不执行 crawler 或训练。

`GET /api/generated-scripts/browser-escalation-scorecard` 的响应是 Stagehand / browser-use-inspired compact profile，不是新表。`browser_escalation_scorecard.profile=stagehand-browser-use-inspired-browser-escalation-profile-v1` 会从最近 generated run summaries 中读取 `browser_escalation_summary`，输出 input/profiled/unprofiled run counts、`escalation_advisory_run_count`、`current_runtime_mode_counts`、`recommended_runtime_mode_counts`、`trigger_counts`、`reason_counts`、recommended runtime mode profiles 和 trigger profiles。limitations 包含 `compact_profile_only`、`recent_runs_only`、`advisory_only`、`not_automatic_trial_rerun`、`not_runtime_browser_capability_grant`、`not_raw_validation_store` 和 `raw_urls_not_returned`；它不自动发起 selective-render 重跑、不授予 runtime browser capability，也不返回 raw URLs 或 raw validation payload。

`GET /api/generated-scripts/repair-readiness-scorecard` 的响应是 Guardrails / Instructor-inspired compact profile，不是新表。`repair_readiness_scorecard.profile=guardrails-instructor-inspired-generated-repair-readiness-profile-v1` 会从最近 generated run summaries 中读取 `validation_outcome_summary`、`runtime_failure_summary`、`repair_attempt_summary` 和 `saved_information_summary.near_duplicate_storage_skip_advisory`，输出 input/profiled/unprofiled run counts、needs-repair / passed run counts、`reask_candidate_count`、failed quality metric profiles、failed schema field profiles、`runtime_failure_profiles`、repair target profiles、`save_policy_repair_directive_count`、`save_policy_repair_directive_profiles`、`storage_policy_repair_directive_count`、`storage_policy_repair_directive_profiles`、`near_duplicate_storage_skip_candidate_count`、`near_duplicate_storage_skip_cluster_count`、confidence/provenance failure counts、`repair_attempted_run_count`、`generated_spec_repair_attempt_count`、`evaluation_repair_attempt_count`、`evaluation_repair_cycle_count`、`total_repair_attempt_count`、`repair_attempt_source_counts` 和 `repair_attempt_source_profiles`。`runtime_failure_profiles` 只来自 run summary 的归一化低基数 error kind，避免 raw-like URL、stack 或错误文本进入聚合面。`save_policy_repair_directive_profiles` 由 failed quality metric compact 列表派生：`max_template_noise_ratio` -> `reduce_template_noise`，`require_probably_readable` / `min_readability_score` / `expected_useful_text_digest` -> `preserve_reader_main_content`；storage-policy directive 由 near-duplicate advisory 派生为 `near_duplicate_storage_skip_pressure`。`GET /api/generated-scripts/repair-plan` 继续从 validation / runtime compact summary 和 `saved_information_summary.near_duplicate_storage_skip_advisory` 派生 `generated_repair_plan.profile=guardrails-instructor-inspired-generated-repair-plan-v1`，输出 `plan_status`、`prompt_context_policy` 和按 failed quality metric / save policy / storage policy / runtime failure / schema field / repair target 排序的 `repair_batches`，每个 batch 只有类型、名称、run_count、priority 和 instruction kind；save-policy batch 的 instruction kind 包括 `tighten_save_policy_template_noise` 和 `improve_save_policy_content_selection`，storage-policy batch 可输出 `tighten_near_duplicate_storage_skip_policy`，runtime failure batch 可输出 `stabilize_runtime_timeout` 或 `repair_runtime_execution`。limitations 包含 `compact_plan_only`、`recent_runs_only`、`not_raw_validation_store`、`not_prompt_retry`、`not_auto_runtime_repair_execution`、`not_auto_script_promotion`、`not_raw_repair_attempt_store`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`not_storage_skip_decision`、`not_payload_delete_decision` 和 `raw_text_not_returned`；它不新增 raw validation store、不复制 raw prompt / raw completion / raw URL / raw field value / raw text，也不自动执行 runtime repair、storage-skip、payload deletion 或晋升脚本。

`GET /api/generated-scripts/promotion-readiness-profile` 的响应是 Great Expectations / whylogs-inspired compact profile，不是新表。`promotion_readiness_profile.profile=great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1` 会从最近 generated run summaries 中合并 `validation_outcome_summary` 和 `saved_information_summary`，按 script 输出 `promotion_status_counts`、`candidate_profiles`、failed expectation count、saved-information hit rate、low-noise readable rate、`near_duplicate_storage_skip_candidate_count`、`near_duplicate_storage_skip_cluster_count`、record identity evidence coverage 和 blockers。`thresholds.max_near_duplicate_storage_skip_candidate_count=0`；如果其它 gate 已满足但 candidate count 大于 0，blockers 会包含 `near_duplicate_storage_skip_pressure_present`，promotion status 变为 `needs_repair`。limitations 包含 `compact_profile_only`、`recent_runs_only`、`not_raw_validation_store`、`not_raw_text_store`、`not_prompt_retry`、`not_auto_script_promotion`、`raw_urls_not_returned` 和 `raw_field_values_not_returned`；它只支持人工 review 排序，不自动晋升生成脚本，也不执行 storage-skip 或 payload deletion。

`GET /api/generated-scripts/deployment-profile` 的响应是 Dagster-inspired compact profile，不是新表。`generated_crawler_deployment_profile.profile=dagster-inspired-generated-crawler-deployment-profile-v1` 会把 `crawler_scripts` registry state 与最近 generated run 的 promotion readiness 合并为 deployment view，输出 `registry_status_counts`、`promotion_status_counts`、`deployment_status_counts`、active script count 和 bounded `script_profiles`。每个 profile 只包含 script id、registry status、`is_active`、latest run id、promotion status、deployment status、accepted run count、failed expectation count、saved-information hit rate、low-noise readable rate 和 blockers；不返回 script path、raw script source、raw URL、raw field value 或 raw validation payload。limitations 包含 `compact_deployment_profile_only`、`recent_runs_only`、`bounded_scripts_only`、`not_dagster_asset_graph`、`not_schedule_runtime`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned`、`raw_field_values_not_returned` 和 `raw_script_source_not_returned`；因此它是 generated crawler 部署/复审摘要，不是 Dagster asset graph、定时运行 runtime、sensor cursor store 或自动 promotion executor。

`GET /api/generated-scripts/automation-plan?limit=20` 的响应是 Dagster-inspired compact automation plan，不是新表。`generated_crawler_automation_plan.profile=dagster-inspired-generated-crawler-automation-plan-v1` 只从 `GET /api/generated-scripts/deployment-profile` 的 bounded deployment view 派生建议，不读取 raw crawler script source 或 raw validation payloads。default `limit=20`，route 使用 `limit + 1` probe，只返回前 `limit` 个候选并暴露 `candidate_limit`、`candidate_count`、`candidate_total_count` 和 `candidate_truncated`；该边界同时适用于 `schedule_candidates`、`sensor_candidates` 和 `repair_candidates`。`schedule_candidates` 只包含 active scripts，`sensor_candidates` 只包含 `ready_for_review` trial scripts，`repair_candidates` 只包含 `needs_repair` scripts；Disabled/insufficient scripts are skipped except via counts/statuses，并通过 `automation_status_counts` 和 candidate counts 表达。响应还包含 `run_key_policy`、`cursor_plan`、bounded input metadata `deployment_profile`，用于说明未来 schedule/sensor 去重和 cursor progress 形状。limitations 固定包含 `compact_automation_plan_only`、`derived_from_deployment_profile`、`not_schedule_runtime`、`not_sensor_daemon`、`not_persistent_cursor_store`、`not_run_launcher`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`；因此它只是 advisory plan，不创建 cron、sensor daemon、persistent cursor、run launcher 或自动 promotion。

`POST /api/generated-scripts/automation-requests?limit=20` 会把当前 automation plan 中的 actionable candidates 写入 `generated_crawler_automation_requests` request ledger。响应 profile 为 `temporal-inspired-generated-crawler-automation-request-ledger-v1`，source 为 `generated_crawler_automation_plan`，返回 `request_limit`、`input_candidate_count`、`input_candidate_total_count`、`input_candidate_truncated`、`request_count`、`inserted_request_count`、`already_recorded_request_count`、`request_status_counts` 和 bounded `requests`。表 `generated_crawler_automation_requests` 只保存 compact request metadata：`run_key`、`script_id`、`latest_run_id`、`automation_kind`、`automation_status`、`deployment_status`、`trigger`、`request_status`、`requested_at` 和 `request_json`；唯一约束 `uq_generated_crawler_automation_requests_run_key` 让 repeated run key 变成 `already_recorded_request_count`，不会产生第二个 runnable request。索引 `ix_generated_crawler_automation_requests_kind_status` 和 `ix_generated_crawler_automation_requests_status_requested` 支持后续 worker 按 kind/status/时间扫描 pending requests。limitations 包含 `request_ledger_only`、`derived_from_automation_plan`、`not_workflow_runtime`、`not_schedule_daemon`、`not_crawler_execution`、`not_persistent_cursor_store`、`not_atomic_database_upsert`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`；因此它只是 Temporal-inspired run-key dedupe ledger，不是 Temporal workflow history、schedule daemon、crawler execution runtime、atomic concurrent enqueue protocol 或自动 promotion。

`GET /api/generated-scripts/automation-requests?limit=20&status=pending` 是同一 ledger 的只读 bounded listing。响应 profile 为 `temporal-inspired-generated-crawler-automation-request-list-v1`，source 为 `generated_crawler_automation_requests`，按 `requested_at` / `id` 顺序读取最多 `limit + 1` 行并返回前 `limit` 个 compact request summaries；`request_truncated=true` 表示还有后续 rows 未返回。可选 `status` 会过滤 `request_status`；可选 `automation_kind=schedule|sensor|repair` 会在 bounded preview 前过滤 worker queue kind，并在响应返回 `automation_kind_filter`。`request_status_counts` 和 `automation_kind_counts` 只统计当前 bounded response 中返回的 rows，不是全表聚合。summary 包含 request id、run key、script/run id、automation kind/status、deployment status、trigger、request status 和 `requested_at`，不返回 `request_json`、raw URL、脚本源码或 raw validation payload。limitations 包含 `read_only_ledger_view`、`bounded_preview`、`not_workflow_runtime`、`not_schedule_daemon`、`not_crawler_execution`、`not_request_claim`、`not_worker_lease`、`not_persistent_cursor_store`、`not_auto_script_promotion`、`not_raw_validation_store`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`；因此它只是 operator visibility 和 kind-routed queue preview，不会 claim request、创建 lease、执行 crawler 或推进 cursor。

`GET /api/generated-scripts/automation-requests/queue-profile?limit=20` 是同一 ledger 的只读 pending pressure profile。响应 profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-queue-profile-v1`，只按 `request_status=pending`、可选 `automation_kind=schedule|sensor|repair`、`requested_at` / `id` 读取 bounded pending sample，并返回 `pending_request_count`、`pending_sample_truncated`、`pending_kind_counts`、`oldest_pending_age_seconds`、`pending_age_buckets` 和 `kind_profiles`。`pending_age_buckets` 固定包含 `lt_5m`、`5m_to_1h`、`1h_to_6h` 和 `gte_6h`，每个 kind profile 只包含 pending count、oldest pending time / age、同一组 pending age buckets 和 `next_request_id`，不返回 `request_json`、raw URL 或脚本源码。limitations 包含 `read_only_queue_profile`、`bounded_pending_sample`、`not_full_ledger_scan`、`not_request_claim`、`not_worker_lease`、`not_claim_token_creation`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat_loop`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`；因此它只是 SQS/BullMQ/Temporal-style kind-routed pending backlog observability，不会 claim、创建 token、启动 schedule daemon、执行 crawler 或推进 cursor。

`GET /api/generated-scripts/automation-requests/completion-outcome-profile?limit=20` 是同一 ledger 的只读 terminal outcome profile。响应 profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-outcome-profile-v1`，只按 `request_status in (completed, failed)`、可选 `automation_kind=schedule|sensor|repair`、`completed_at` / `id` 读取 bounded terminal sample，并返回 `terminal_request_count`、`terminal_sample_truncated`、`completion_status_counts`、`automation_kind_counts`、`failure_reason_counts`、`dead_lettered_request_count` 和 `kind_outcome_profiles`。每个 kind outcome profile 只包含 terminal count、completion status counts、failure reason counts 和 dead-lettered count，用于后续 generated-crawler improvement review；不返回 `request_json`、raw URL、raw worker identity、脚本源码、claim token hash 或 hash prefix。可选 kind filter 会在响应和 execution policy 中返回 `automation_kind_filter`。limitations 包含 `read_only_completion_outcome_profile`、`bounded_terminal_sample`、`not_full_ledger_scan`、`not_retry_operation`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_auto_script_promotion`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`；因此它只是 Temporal/SQS/BullMQ-style terminal outcome observability，不会 retry、requeue、claim、续约 worker lease、执行 crawler、启动 schedule daemon 或晋升脚本。

`GET /api/generated-scripts/automation-requests/improvement-priority-profile?limit=20` 是同一 ledger 的只读 failed-outcome improvement priority profile。响应 profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-improvement-priority-profile-v1`，只按 `request_status=failed`、可选 `automation_kind=schedule|sensor|repair`、`completed_at` / `id` 读取 bounded failed sample，并返回 `failure_reason_counts`、`automation_kind_counts`、`repair_action_counts` 和 bounded `improvement_priority_profiles`。repair action 只使用低基数分类：`manual_review_before_requeue`、`prioritize_generated_spec_or_schema_repair`、`inspect_worker_runtime` 或 `inspect_failed_request_summary`；每个 profile 只包含 action、priority rank、failed count、kind/reason counts、dead-letter count 和 bounded `sample_request_ids`，不返回 `request_json`、raw URL、raw worker identity、脚本源码、claim token hash 或 hash prefix。limitations 包含 `read_only_improvement_priority_profile`、`bounded_failed_sample`、`not_full_ledger_scan`、`not_retry_operation`、`not_requeue_operation`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_auto_script_promotion`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`；因此它只是 generated-crawler learning / repair prioritization observability，不会 retry、requeue、claim、执行 crawler、启动 schedule daemon 或自动晋升脚本。

`GET /api/generated-scripts/automation-requests/repair-advisory-preview?limit=20` 是同一 ledger 的只读 failed-request repair advisory queue preview。响应 profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-repair-advisory-preview-v1`，只按 `request_status=failed`、可选 `automation_kind=schedule|sensor|repair`、可选 `repair_action=manual_review_before_requeue|prioritize_generated_spec_or_schema_repair|inspect_worker_runtime|inspect_failed_request_summary`、可选 compact `failure_reason`、`completed_at` / `id` 读取 bounded failed sample，并返回 `repair_action_counts` 和 bounded `advisory_repair_items`；带 repair action 或 failure reason 时响应和 execution policy 会返回 `repair_action_filter` / `failure_reason_filter`。`failure_reason` 只接受低基数 token，不接受 URL、空白、换行或 raw error text。每个 advisory item 是 compact request card，只包含 request/run/script ids、automation/deployment metadata、requested/completed time、completion profile、failure reason、低基数 `repair_action`、`advisory_priority_rank` 和 `dead_lettered`；不返回 `request_json`、raw URL、raw worker identity、脚本源码、claim token hash 或 hash prefix。limitations 包含 `read_only_repair_advisory_preview`、`bounded_failed_sample`、`not_full_ledger_scan`、`not_retry_operation`、`not_requeue_operation`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_auto_script_promotion`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`；因此它只是 generated-crawler repair work queue preview，不会创建 repair job、retry、requeue、claim、执行 crawler 或自动晋升脚本。

`GET /api/generated-scripts/automation-requests/retry-backoff-profile?limit=20&max_retry_count=3&initial_backoff_seconds=300&max_backoff_seconds=3600` 是同一 ledger 的只读 retry/backoff readiness profile。响应 profile 为 `airflow-argo-inspired-generated-crawler-automation-request-retry-backoff-profile-v1`，source 为 `generated_crawler_automation_requests`，只按 `request_status=failed`、可选 `automation_kind=schedule|sensor|repair`、`completed_at` / `id` 读取 bounded failed sample，并由 `GeneratedScriptRunService.generated_crawler_automation_request_retry_backoff_profile()` 输出 `failed_request_count`、`failed_sample_truncated`、`retry_policy.reference_model=airflow_retry_exponential_backoff_and_argo_retry_strategy`、`max_retry_count`、`initial_backoff_seconds`、`max_backoff_seconds`、`retry_status_counts`、`automation_kind_counts`、`failure_reason_counts`、`retry_ready_count`、`retry_waiting_count`、`retry_exhausted_count`、`manual_review_required_count`、`backoff_bucket_counts` 和 bounded `retry_candidate_profiles`。每个 candidate 只包含 request/run/script ids、automation metadata、completion status、failure reason、claim count、backoff seconds、retry ready time、`retry_after_seconds`、`retry_status` 和 `retry_action`；不返回 `request_json`、raw URL、raw worker identity、脚本源码、claim token hash 或 hash prefix。limitations 包含 `read_only_retry_backoff_profile`、`bounded_failed_sample`、`not_full_ledger_scan`、`not_retry_operation`、`not_requeue_operation`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_airflow_dag`、`not_argo_workflow`、`not_auto_script_promotion`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`；因此它只是 Airflow / Argo-inspired retry policy observability，不会 retry、requeue、claim、创建 worker lease、启动 schedule daemon、创建 workflow 或执行 crawler。

`POST /api/generated-scripts/automation-requests/{request_id}/retry-requeue` 是同一 ledger 的 policy-checked failed request retry mutation。请求体必须包含 reviewer，可选 `max_retry_count`、`initial_backoff_seconds` 和 `max_backoff_seconds`；响应 profile 为 `celery-airflow-argo-inspired-generated-crawler-automation-request-retry-requeue-v1`，由 `GeneratedScriptRunService.retry_requeue_failed_generated_crawler_automation_request()` 用 `retry_policy.reference_model=celery_airflow_argo_retry_backoff_policy` 重新计算 retry status。service 对目标 row 使用 row lock，只允许 `request_status=failed` 且 retry status 为 `retry_ready` 的 request 改回 `pending`；`retry_waiting`、`retry_exhausted` 和 `manual_review_required` 返回 `retry_requeue_result=not_retry_ready` 且不 commit。成功时清空 worker ownership、claim expiry、claim token hash、completion metadata，但保留 `claim_count`，返回 `preserved_claim_count`、`retry_candidate_profile`、`policy_checked_retry=true` 和 `reset_claim_count=false`。limitations 包含 `policy_checked_retry_requeue_only`、`failed_request_only`、`retry_ready_only`、`claim_count_preserved`、`not_background_retry_worker`、`not_bulk_redrive`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`；因此它是 Celery/Airflow/Argo-inspired manual retry gate，不是 background retry worker、bulk redrive、claim endpoint、worker lease、workflow runtime、schedule daemon 或 crawler executor。

`POST /api/generated-scripts/automation-requests/retry-requeue-ready` 是同一 ledger 的 bounded failed-registry retry mutation。请求体必须包含 reviewer，可选 `limit`、`automation_kind`、`max_retry_count`、`initial_backoff_seconds` 和 `max_backoff_seconds`；响应 profile 为 `rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-v1`，由 `GeneratedScriptRunService.retry_requeue_ready_generated_crawler_automation_requests()` 用 `retry_policy.reference_model=celery_airflow_argo_retry_backoff_policy` 分类 failed rows。service 按 `request_status=failed`、可选 `automation_kind=schedule|sensor|repair`、`completed_at` / `id` 做 bounded failed scan，并使用 row lock / `SKIP LOCKED`；只有 `retry_status=retry_ready` 的 rows 改回 `pending`，`retry_waiting`、`retry_exhausted` 和 `manual_review_required` rows 进入 compact `refused_request_profiles` 且不 mutation。成功 rows 写入 `rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-metadata-v1`，清空 worker ownership、claim expiry、claim token hash 和 completion metadata，但保留 `claim_count`，响应返回 `sampled_failed_request_count`、`retry_requeue_ready_truncated`、`retry_requeued_count`、`skipped_request_count`、`retry_status_counts`、`requeued_requests` 和 `refused_request_profiles`。limitations 包含 `bounded_retry_requeue_ready`、`skip_locked_failed_scan`、`failed_request_only`、`retry_ready_only`、`claim_count_preserved`、`not_background_retry_worker`、`not_bulk_redrive`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`；因此它是 RQ/Sidekiq/Celery-inspired bounded retry-ready requeue，不是 retry all、background retry worker、bulk redrive、claim endpoint 或 crawler executor。

`GET /api/generated-scripts/automation-requests/health-profile?limit=20&max_stalled_count=3` 是同一 ledger 的只读 claim pressure profile；可选 `automation_kind=schedule|sensor|repair` 会在 bounded sample 前过滤队列 kind，并在响应返回 `automation_kind_filter`。响应 profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-health-profile-v1`，source 为 `generated_crawler_automation_requests`，按 `requested_at` / `id` 读取 bounded recent sample，并返回 `sampled_request_count`、`request_sample_truncated`、`request_status_counts`、`automation_kind_counts`、`claim_pressure` 和 `heartbeat_pressure`。`claim_pressure` 包含 `claimed_request_count`、`renewable_claim_count`、`stale_claim_count`、`max_stalled_risk_count` 和 `dead_lettered_request_count`；`heartbeat_pressure` 从 compact `claim_json` heartbeat evidence 派生 `heartbeat_reported_claim_count`、`heartbeat_missing_claim_count`、`latest_heartbeat_age_seconds` 和 `worker_stage_counts`，用于区分 active reporting worker 与 silent claimed request。stale / dead-letter previews 使用 compact request summaries，不返回 `request_json`、raw URL、raw script source 或 full claim token hash。limitations 包含 `read_only_health_profile`、`bounded_recent_sample`、`not_full_ledger_scan`、`not_reclaim_operation`、`not_request_claim`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat_loop`、`not_worker_liveness_probe`、`not_background_reclaim_scheduler`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`；因此它只是 SQS/BullMQ/Temporal-style stalled pressure、kind-routed queue pressure 和 heartbeat coverage 观测面，不会 claim、renew、reclaim、complete、探测 worker liveness 或执行 crawler。

`GET /api/generated-scripts/automation-requests/dead-letter-review?limit=20` 是同一 ledger 的只读 failed/dead-letter review 面；可选 `automation_kind=schedule|sensor|repair` 会只查看对应 kind 的 failed rows，并在响应返回 `automation_kind_filter`。响应 profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-review-v1`，source 为 `generated_crawler_automation_requests`，只读取 `request_status=failed` 的 bounded recent sample，并返回 `request_limit`、`request_status_filter`、`failed_request_count`、`review_truncated`、`automation_kind_counts`、`completion_profile_counts`、`failure_reason_counts`、`dead_lettered_request_count` 和 compact `review_cards`。每张 review card 只包含 request id、run key、script/run id、automation kind/status、deployment status、trigger、requested/completed time、completion status、claim count、completion profile、failure reason/error type、`max_stalled_count` 和 `review_action`；不返回 `request_json`、raw URL、raw worker identity、脚本源码、claim token hash 或 hash prefix。limitations 包含 `read_only_dead_letter_review`、`bounded_recent_sample`、`not_full_ledger_scan`、`not_reclaim_operation`、`not_retry_operation`、`not_request_claim`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat_loop`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`；因此它只是 SQS redrive / BullMQ failed-set / Temporal async-completion error 的 operator review surface，不会重新入队、redrive、claim 或执行 crawler。

`POST /api/generated-scripts/automation-requests/{request_id}/requeue` 是同一 ledger 的手动 failed request requeue primitive。请求体必须包含非空 `reviewer`；service 对目标 row 使用 row lock，只有 `request_status=failed` 的 request 会从 failed 重置为 `pending`，并清空 `claimed_by_worker`、`claimed_at`、`claim_expires_at`、`claim_token_hash`、`claim_token_hash_prefix`、`completed_at`、`completion_status` 和 `completion_json`，同时把 `claim_count` 归零以便下一次 claim 从 fresh redrive 开始。响应 profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-requeue-v1`，返回 `requeue_result`、`reviewer`、`previous_status`、`previous_claim_count`、`reset_claim_count` 和 compact request summary；持久 `claim_json` 写入 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-requeue-metadata-v1`、compact previous completion metadata、`requeue_action=failed_to_pending` 和 `launch_crawler=false`，不复制 raw completion payload。limitations 包含 `manual_requeue_only`、`failed_request_only`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_request_claim`、`not_worker_heartbeat_loop`、`not_background_redrive_task`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`；因此它只是 SQS DLQ redrive / BullMQ failed job retry 的最小人工入口，不是 bulk redrive、后台 retry worker、cursor advancement 或 crawler executor。

`POST /api/generated-scripts/automation-requests/{request_id}/claim` 是同一 ledger 的最小 claim / visibility primitive。请求体必须包含非空 `worker_id`，可选 `visibility_timeout_seconds` 限制在 1 到 3600 秒；service 对目标 row 使用 row lock，只有 `request_status=pending` 的 request 会变成 `claimed`。迁移 `0042_add_generated_crawler_automation_request_claim_lease` 为 `generated_crawler_automation_requests` 增加 `claimed_by_worker`、`claimed_at`、`claim_expires_at`、`claim_token_hash`、`claim_token_hash_prefix`、`claim_count` 和 `claim_json`，并增加 `ix_generated_crawler_automation_requests_status_claim_expires` 与 `ix_generated_crawler_automation_requests_worker_status_expires` 支持后续按状态/过期时间或 worker 扫描 claimed rows。响应 profile 为 `temporal-sqs-inspired-generated-crawler-automation-request-claim-v1`，只在本次响应返回 `claim_token`；持久 row 只保存 SHA-256 token hash 和 16 字符 prefix，compact request summary 不返回 `request_json`。limitations 包含 `claim_only`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat`、`not_claim_renewal`、`not_completion_protocol`、`not_auto_script_promotion`、`claim_token_returned_once`、`claim_token_hash_only_persisted`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`；因此该 POST 只是 future generated crawler worker 的一次性可见性 claim，不是 crawler executor、heartbeat loop、renewal endpoint、completion protocol 或 schedule cursor advancement。

`POST /api/generated-scripts/automation-requests/claim-next` 是同一 ledger 的 worker polling primitive。请求体必须包含非空 `worker_id`，可选 `visibility_timeout_seconds` 限制在 1 到 3600 秒；可选 `automation_kind` 只允许 `schedule`、`sensor` 或 `repair`，用于 queue_style_kind_routing，让专用 worker 只 claim 自己支持的 request kind。service 按 `request_status=pending`、可选 `automation_kind_filter`、`requested_at`、`id` 做 bounded pending scan，并使用 row lock / skip locked claim 最早的 pending request。响应 profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1`，返回 `claim_next_result`、`automation_kind_filter`、compact request summary 和一次性 `claim_token`；持久 row 只保存 SHA-256 token hash / prefix、worker、claim expiry 和 compact claim evidence，不返回 `request_json`。limitations 包含 `claim_next_only`、`bounded_pending_scan`、`queue_style_kind_routing`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat_loop`、`not_claim_renewal`、`not_completion_protocol`、`not_auto_script_promotion`、`not_cursor_advancement`、`claim_token_returned_once`、`claim_token_hash_only_persisted`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`；因此它只是 SQS ReceiveMessage / BullMQ getNextJob / Temporal task queue polling 的最小 claim-next analogue，不执行 crawler、不启动 schedule daemon、不推进 cursor。

`GET /api/generated-scripts/automation-requests/claim-next-preview` 是 claim-next 的只读预览面。可选 `automation_kind=schedule|sensor|repair` 会过滤 worker queue kind，并返回 `automation_kind_filter`。service 按 `request_status=pending`、可选 kind、`requested_at`、`id` 做 bounded pending scan，但不使用 row lock、不写 worker ownership、不创建 claim token、不 commit。响应 profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-preview-v1`，返回 `preview_result`、`request_id`、compact pending request summary 和 `execution_policy.read_only=true`。limitations 包含 `read_only_claim_next_preview`、`bounded_pending_scan`、`not_request_claim`、`not_worker_lease`、`not_claim_token_creation`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat_loop`、`not_claim_renewal`、`not_completion_protocol`、`not_auto_script_promotion`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`；因此它只是 operator / rollout preview，不会 claim、renew、complete、执行 crawler 或推进 cursor。

`POST /api/generated-scripts/automation-requests/{request_id}/heartbeat` 是同一 claim lease 的 token-checked worker progress primitive。请求体必须包含非空 `worker_id`、非空 `claim_token` 和 `worker_stage`（`claimed`、`fetching`、`executing`、`saving` 或 `completing`），可选 `progress_summary` 只保留 compact low-cardinality counters / reason。service 对目标 row 使用 row lock，只允许 `request_status=claimed`、`claimed_by_worker` 匹配、`claim_expires_at` 未过期且 `claim_token` SHA-256 hash 匹配 `claim_token_hash` 的 worker 写入 heartbeat evidence。响应 profile 为 `temporal-prefect-celery-inspired-generated-crawler-automation-request-heartbeat-v1`，返回 `heartbeat_result`、`worker_stage`、`heartbeat_at`、hash prefix、compact progress summary 和 compact request summary；持久 `claim_json` 写入 `temporal-prefect-celery-inspired-generated-crawler-automation-request-heartbeat-metadata-v1`、previous claim metadata 和 `launch_crawler=false`。limitations 包含 `heartbeat_only`、`claim_token_required`、`claim_token_hash_only_verified`、`compact_progress_only`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_background_heartbeat_loop`、`not_claim_renewal`、`not_completion_protocol`、`not_auto_script_promotion`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`；因此它只是 worker progress checkpoint，不续约 claim、不完成 request、不执行 crawler、不推进 cursor。

`POST /api/generated-scripts/automation-requests/{request_id}/renew` 是同一 claim lease 的 token-checked visibility extension primitive。请求体必须包含非空 `worker_id`、非空 `claim_token` 和可选 `visibility_timeout_seconds`（1 到 3600 秒）；service 对目标 row 使用 row lock，只允许 `request_status=claimed`、`claimed_by_worker` 匹配、`claim_expires_at` 未过期且 `claim_token` SHA-256 hash 匹配 `claim_token_hash` 的 request 延长 `claim_expires_at`。响应 profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-renewal-v1`，返回 `renewal_result`、`renewed_at`、新 `claim_expires_at`、`visibility_timeout_seconds` 和 compact request summary；持久 `claim_json` 会写入 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-renewal-metadata-v1`、compact previous claim metadata、`claim_token_hash_prefix` 和 `launch_crawler=false`，但不保存 raw `claim_token`。limitations 包含 `renewal_only`、`claim_token_required`、`claim_token_hash_only_verified`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat_loop`、`not_background_claim_renewal`、`not_completion_protocol`、`not_auto_script_promotion`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`；因此它只是显式 visibility timeout renewal，不是后台 heartbeat loop、crawler executor、completion protocol、dead-letter policy 或 cursor advancement。

`POST /api/generated-scripts/automation-requests/{request_id}/complete` 是同一 ledger 的 token-checked completion primitive。请求体必须包含非空 `worker_id`、非空 `claim_token` 和 `completion_status`（只允许 `completed` 或 `failed`），可选 `completion_summary` 只会保留 compact low-cardinality counters / reason。service 对目标 row 使用 row lock，只允许 `request_status=claimed`、`claimed_by_worker` 匹配、`claim_expires_at` 未过期且 `claim_token` SHA-256 hash 匹配 `claim_token_hash` 的 request 进入 terminal status。迁移 `0043_add_generated_crawler_automation_request_completion` 为 `generated_crawler_automation_requests` 增加 `completed_at`、`completion_status` 和 `completion_json`，并增加 `ix_generated_crawler_automation_requests_status_completed` 支持后续按 terminal status / completed time 做 bounded review。响应 profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1`，不返回 raw `claim_token`，只回显 hash prefix；持久 completion evidence 只保存 compact summary，不返回 `request_json`。limitations 包含 `completion_only`、`claim_token_required`、`claim_token_hash_only_verified`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat`、`not_claim_renewal`、`not_auto_script_promotion`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`；因此该 POST 是 claim lifecycle 的 ack/fail boundary，不执行 crawler、不续约 claim、不推进 schedule cursor、不晋升脚本。

`POST /api/generated-scripts/automation-requests/reclaim-stale` 是同一 ledger 的 bounded stale claim reclaim primitive。请求 query 接受 `limit`（默认 20、最大 100）和 `max_stalled_count`（默认 3、范围 1 到 100）；service 按 `ix_generated_crawler_automation_requests_status_claim_expires` 扫描 `request_status=claimed` 且 `claim_expires_at` 已过期的 rows，使用 row lock / skip locked 做 bounded reclaim。`claim_count < max_stalled_count` 的 expired rows 会从 `request_status=claimed` 改回 `request_status=pending`，并清空 `claimed_by_worker`、`claimed_at`、`claim_expires_at`、`claim_token_hash` 和 `claim_token_hash_prefix`；`claim_count >= max_stalled_count` 的 rows 会变成 `request_status=failed` / `completion_status=failed`，并写入 compact `completion_json` dead-letter evidence。`claim_json` 会写入 compact previous claim metadata、`max_stalled_count` 和 reclaim action，不返回 `request_json`、raw URL 或脚本源码。响应 profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-v1`，返回 `reclaim_limit`、`max_stalled_count`、`reclaimed_request_count`、`dead_lettered_request_count`、`expired_claim_count`、`reclaim_truncated` 和 compact requests。limitations 包含 `bounded_reclaim`、`stale_claim_reclaim_only`、`max_stalled_policy`、`not_background_reclaim_scheduler`、`not_claim_renewal`、`not_worker_heartbeat`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`；因此它只是手动 visibility timeout reclaim + in-ledger max-stalled failure policy，不是后台 reclaimer、renewal loop、独立 dead-letter queue、crawler executor 或 cursor advancement。

`GET /api/captures/{capture_kind}/{capture_id}/wacz-integrity-profile` 不新增表；它会临时生成单 capture WACZ 并返回 `py-wacz-inspired-wacz-integrity-profile-v1` compact profile。字段包含 required component presence、`datapackage_resource_hash_checked_count`、resource hash failure count、`datapackage_digest_checked` / passed、CDXJ record count、pages record count、WARC record locator count、WARC payload digest count 和 failure codes。limitations 包含 `compact_profile_only`、`not_full_wacz_schema_validation`、`not_replay_runtime_validation`、`not_access_control_decision` 和 `payload_bytes_not_returned`。

`GET /api/captures/wacz-multi-capture-build-manifest-plan` 不新增表；它从最近 GET / POST response capture metadata 生成 `bagit-wacz-inspired-multi-capture-build-manifest-plan-v1`，用于在多 capture WACZ builder 读取 payload 前审计 bounded capture window、`archive/*.warc.gz` part assignment、`indexes/index.cdxj`、`pages/pages.jsonl`、`datapackage.json`、`datapackage-digest.json`、`manifest-sha256.txt` 和 `tagmanifest-sha256.txt` 的组件边界。默认按 `captures_per_warc_file` 给每条 `capture_items[*].archive_part_id` 分区；传入 `max_warc_file_payload_bytes` 时，planner 只用 artifact `size_bytes` 做 byte-aware 分区，响应会增加 `archive_files.max_warc_file_payload_bytes`、`archive_files.partition_policy=capture_count_or_estimated_payload_bytes` 和 `archive_part_profiles`，其中每个 part profile 只包含 `archive_part_id`、`capture_count` 和 `estimated_payload_bytes`。limitations 包含 `metadata_only`、`payload_bytes_not_read`、`estimated_payload_bytes_only`、`not_multi_capture_wacz_builder`、`not_zip64_validation`、`not_replay_runtime_validation`、`not_access_control_decision`、`raw_urls_not_returned` 和 `artifact_paths_not_returned`；因此它是 build manifest plan，不读取 payload bytes、不生成 WARC/WACZ、不返回 raw URL 或 artifact path。

`GET /api/captures/wacz-cdxj-shard-index-plan` 不新增表；它返回 `pywb-outbackcdx-inspired-wacz-cdxj-shard-index-plan-v1`，用于把 multi-capture WACZ `indexes/index.cdxj` 规划成 replay lookup shard。profile 按 `expected_capture_count`、`average_cdxj_record_bytes`、`average_urlkey_bytes`、`shard_count` 和 `latest_pointer_rate` 估算 `estimated_cdxj_bytes`、`estimated_latest_pointer_count`、`estimated_latest_pointer_bytes`、`estimated_records_per_shard` 和 `estimated_cdxj_bytes_per_shard`。sharding 的 partition key 是 `surt_urlkey_hash_prefix`，sort key 是 `urlkey_plus_capture_timestamp_desc`。`lookup_boundaries` 区分 TimeGate nearest timestamp、TimeMap urlkey range scan、optional latest pointer、WACZ build 后写入的 CDXJ record offset 和 query fanout policy；`row_shape` 只保存 urlkey hash prefix、urlkey、capture timestamp、capture kind/id、status、mime、payload digest 和 WARC filename/offset/length metadata，并声明 `raw_url_persisted=false`、`payload_persisted=false`、`artifact_path_persisted=false`。limitations 包含 `capacity_plan_only`、`not_runtime_cdx_server`、`not_outbackcdx_cluster`、`not_wacz_builder`、`not_warc_record_locator_source_of_truth`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_read` 和 `artifact_paths_not_returned`；因此它只是 CDXJ lookup index sizing，不是 runtime CDX server、OutbackCDX cluster、WACZ builder、WARC locator 真相源或访问控制。

`capture_payload_digest_index` 是运行期 payload digest 证据索引。成功 capture 通过 `ArchiveService` 或 frontier 成功 attempt 后会 best-effort upsert compact row：`payload_digest`（规范化 `sha256:<hex>`）、16 hex `digest_prefix`、`shard_id`、`content_length`、power-of-two `content_length_bucket_bytes`、`content_type_code`、capture kind/id、response `artifact_id` 和 `captured_at`。唯一约束是 `capture_kind + capture_id`；主查询索引是 `digest_prefix + payload_digest + content_length + captured_at + capture_kind + capture_id`，另有 `shard_id + digest_prefix + captured_at` 分片扫描索引。该表不保存 raw URL、artifact storage path 或 payload bytes，服务于 revisit/dedupe evidence lookup；`revisit-candidate-profile` 和实际 `/export.warc` revisit reference selection 都优先读取该索引，索引不可用或无可验证引用时才回退 bounded artifact scan。它不做 payload byte compare、access-control decision 或 replay selection。

`GET /api/captures/{capture_kind}/{capture_id}/revisit-candidate-profile?limit=5` 优先读取 `capture_payload_digest_index`，索引不可用或无命中时回退旧的 artifact 表 bounded scan。它从当前 capture 的 response artifact digest 与更早 capture 的 digest index / response artifact digest 派生 `warc-revisit-candidate-profile-v1`。HTTP route 会把 `limit` query 参数传给 application 层；非法 `limit` 由 API 返回 400，合法值仍在 application 层夹到最多 25 个 reference captures。响应包含 `status`（`revisit_candidate` / `unique_payload` / `insufficient_evidence`）、capture payload digest、content length、content type code、bounded `reference_captures`、`matching_payload_count` 和 `warc_revisit_record` mapping。持久索引命中时 `source=capture_payload_digest_index` 且 limitations 包含 `persisted_payload_digest_index_metadata_only`；fallback 时 limitations 可包含 `payload_digest_index_unavailable` 和 `artifact_table_scan_fallback`。profile 仍只提供 evidence，不返回 raw URL、artifact storage path 或 payload bytes；它不是运行时 dedupe decision。实际 `/export.warc` 只在导出时读取到的 payload sha256 与 artifact digest 匹配、且 digest index 或 fallback artifact scan 能解析出更早的同 digest/length reference capture 时，才把该 response 写成 export-layer `WARC-Type: revisit`。

`GET /api/captures/warc-revisit-savings-plan` 不新增表；它由 `application.capture_manifest.capture_warc_revisit_savings_plan()` 输出 `warcio-warc-revisit-storage-savings-plan-v1`，用于估算 WARC revisit records 替换 duplicate payload bytes 后的净存储节省。profile 按 `expected_capture_count`、`average_payload_bytes`、`duplicate_payload_rate`、`average_revisit_record_bytes` 和 `shard_count` 估算 `estimated_revisit_record_count`、`estimated_unique_payload_record_count`、raw payload PiB、gross saved payload PiB、revisit record TiB、`net_payload_pebibytes_saved` 和 per-shard revisit record sizing。`revisit_record_shape` 只保存 digest prefix/digest、capture timestamp/kind/id、refers-to metadata 和 content length bucket，并声明 `payload_persisted=false`、`raw_url_persisted=false`。`export_boundaries` 声明 selection source 是 digest index 或 bounded revisit candidate profile，payload validation 是 `export_recomputes_WARC-Payload-Digest_before_revisit_record`，reference evidence 缺失或无效时回退写普通 response record。limitations 包含 `capacity_plan_only`、`not_runtime_deduplication_store`、`not_payload_byte_compare`、`not_warc_writer`、`not_wacz_builder`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_returned` 和 `artifact_paths_not_returned`；因此它只是 WARC revisit storage savings diagnostic，不生成 WARC/WACZ、不读取 payload、不返回 raw URL 或 artifact path。

`GET /api/captures/warc-segment-index-plan` 不新增表；它由 `application.capture_manifest.capture_warc_segment_index_plan()` 输出 `warcio-outbackcdx-inspired-warc-segment-index-plan-v1`，用于估算多 capture WARC segment 文件与 record locator metadata 的容量。profile 按 `expected_capture_count`、`average_records_per_capture`、`captures_per_warc_segment`、`average_segment_locator_row_bytes` 和 `shard_count` 估算 `estimated_warc_record_count`、`estimated_warc_segment_count`、`estimated_locator_index_bytes`、locator index TiB 和 per-shard locator sizing。`index_model=warc_segment_file_plus_record_locator_index`；sharding 使用 `warc_segment_id_hash_prefix`；`segment_row_shape` 只保存 `warc_segment_id`、`record_ordinal`、capture kind/id、WARC type、record id、WARC filename、record offset/length 和 payload digest prefix，并声明 raw URL、payload 和 artifact path 均不持久化。`lookup_boundaries` 声明 record locator 来自 WARC writer 写完后的 offset，replay lookup 是 `cdxj_urlkey_timestamp_points_to_warc_segment_locator`，TimeGate 先由 replay urlkey index 或 CDXJ 选择 capture，再查 segment locator。limitations 包含 `capacity_plan_only`、`not_warc_writer`、`not_wacz_builder`、`not_runtime_cdx_server`、`not_warc_record_locator_source_of_truth`、`not_payload_byte_reader`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_returned` 和 `artifact_paths_not_returned`；因此它只是 segment locator sizing，不生成 WARC/WACZ、不读取 payload、不提供 CDX runtime 或访问控制。

`GET /api/captures/payload-fixity-sample-plan` 不新增表；它由 `application.capture_manifest.capture_payload_fixity_sample_plan()` 输出 `bagit-warcio-inspired-payload-fixity-sample-plan-v1`，用于规划 content-addressed artifact / WARC payload 的 bounded fixity sampling，而不是执行校验。profile 按 `expected_payload_object_count`、`daily_sample_rate`、`rolling_rescan_interval_days`、`average_payload_bytes`、`average_manifest_row_bytes` 和 `shard_count` 估算 `estimated_daily_sample_object_count`、`estimated_daily_sample_payload_bytes`、`estimated_daily_rolling_rescan_object_count`、`estimated_daily_fixity_object_count`、`estimated_daily_manifest_bytes` 和 per-shard manifest sizing。`manifest_row_shape` 只保存 capture day、payload digest prefix/digest、artifact kind/id、content length/type bucket、storage backend 和 fixity status，并声明 `raw_url_persisted=false`、`payload_persisted=false`、`artifact_path_persisted=false`。`fixity_boundaries` 声明 digest algorithm 为 sha256，payload read policy 为 `bounded_daily_sample_plus_even_rolling_rescan`，failure sink 是 operator review 或 storage audit，WARC export 仍会在导出时重新计算 `WARC-Payload-Digest`。limitations 包含 `capacity_plan_only`、`not_runtime_fixity_verifier`、`not_storage_inventory_reader`、`not_warc_writer`、`not_wacz_builder`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_returned` 和 `artifact_paths_not_returned`；因此它只是 payload fixity sampling capacity diagnostic，不读取 payload、不扫描库存、不生成 WARC/WACZ、不返回 raw URL 或 artifact path。

`GET /api/captures/preservation-replica-quorum-plan` 不新增表；它由 `application.capture_manifest.capture_preservation_replica_quorum_plan()` 输出 `lockss-inspired-payload-preservation-replica-quorum-plan-v1`，用于规划多副本 payload preservation quorum audit 和 bounded repair queue。profile 按 `expected_payload_object_count`、`average_payload_bytes`、`replica_count`、`tolerated_unavailable_replicas`、`quorum_audit_interval_days`、`average_audit_row_bytes`、`expected_repair_candidate_rate`、`average_repair_queue_row_bytes` 和 `shard_count` 估算 single-replica / replicated payload bytes、`quorum_replica_count`、`quorum_margin_replicas`、`daily_quorum_digest_reads`、daily quorum payload read bytes、compact audit manifest bytes、`estimated_daily_repair_candidate_count` 和 repair queue bytes。`quorum_audit.manifest_row_shape` 只保存 audit day、payload digest prefix、replica set id、object digest、replica digest counts、quorum status 和 repair candidate，并声明 `raw_url_persisted=false`、`payload_persisted=false`、`artifact_path_persisted=false`。limitations 包含 `capacity_plan_only`、`not_runtime_replicator`、`not_runtime_quorum_protocol`、`not_lockss_poll_daemon`、`not_repair_execution`、`not_storage_inventory_reader`、`not_warc_writer`、`not_wacz_builder`、`raw_urls_not_returned`、`payload_bytes_not_returned` 和 `artifact_paths_not_returned`；因此它只是 LOCKSS-inspired capacity plan，不是 runtime replicator、poll daemon、repair executor、inventory reader 或 WARC/WACZ writer。

`GET /api/captures/preservation-event-log-capacity-plan` 不新增表；它由 `application.capture_manifest.capture_preservation_event_log_capacity_plan()` 输出 `premis-archivematica-inspired-preservation-event-log-capacity-plan-v1`，用于规划 append-only compact preservation event ledger，`event_log_model=append_only_compact_preservation_event_ledger`。profile 按 `expected_preserved_object_count`、`average_events_per_object_per_year`、`retention_years`、`average_event_row_bytes`、`agent_registry`、`event_type_registry`、`hot_partition_days` 和 `shard_count` 估算 `estimated_annual_event_count`、`estimated_retained_event_count`、retained event log TiB、`daily_event_window`、hot partition bytes 和 per-shard retained events。`premis_entity_mapping` 映射 `premis_object_event_agent_rights`；`event_row_shape` 只保存 preservation event id、event day、object digest prefix、object identifier digest、event type/datetime/outcome/detail bucket、linking agent/object identifier、capture/artifact id、payload digest prefix 和 object size bucket，并声明 `raw_url_persisted=false`、`payload_persisted=false`、`artifact_path_persisted=false` 和 `raw_event_detail_persisted=false`。`preservation_event_boundaries.implementation_reference=archivematica_premis_event_agent_metadata`，append policy 是 `append_only_after_capture_or_preservation_action_commit`，sharding partition key 是 `event_day_plus_object_digest_prefix`。limitations 包含 `capacity_plan_only`、`contract_plan_only`、`not_runtime_event_writer`、`not_full_premis_store`、`not_mets_writer`、`not_format_registry`、`not_rights_management_system`、`not_payload_fixity_verifier`、`not_repair_execution`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_returned`、`artifact_paths_not_returned`、`raw_event_detail_not_returned` 和 `operator_identity_not_returned`；因此它是 preservation event ledger sizing，不写 PREMIS/METS、不验证 payload、不执行 repair、不管理 rights 或访问控制。

`GET /api/captures/pending-response-body-storage-plan` 返回 `pending-network-response-compressed-body-storage-plan-v1`，用于规划 `PendingNetworkResponse.body_bytes` 迁出 Postgres 前的压缩对象存储形状。profile 按 `expected_pending_response_count`、`average_body_bytes`、`text_body_rate`、文本/二进制压缩比例和 `shard_count` 估算 raw body bytes、estimated compressed body bytes、body storage bytes saved、Postgres WAL bytes avoided、metadata row shape 和对象 key shape。`compression_policy.text_algorithm_candidates` 包含 `brotli` / `zstd` / `gzip`，`metadata_row.body_bytes_in_postgres=false` 表示目标状态不是当前状态。迁移 `0040_add_pending_response_external_body_metadata` 已为 `pending_network_responses` 增加 nullable 的 `body_storage_backend`、`body_storage_path`、`body_digest`、`body_compression_codec`、`body_uncompressed_size`、`body_compressed_size` 和 `body_storage_json`，并增加 `body_digest` 与 `body_storage_backend + body_storage_path` 索引。当前运行时会把大且压缩收益为正的 body 写成 `pending-network-response-external-body-object-v1` object：文本类 content type 优先 brotli，再 zstd，再 gzip；二进制优先 zstd，再 gzip；可选 brotli/zstd 依赖缺失或压缩收益不足时会降级 gzip。DB row 只保留外置 object metadata 且 `body_bytes=b""`；小 body 或压缩不划算的 body 仍保存在 `pending_network_responses.body_bytes LargeBinary`。旧 `pending-network-response-compressed-body-envelope-v1` inline gzip envelope 继续可读；`pending_network_response_body()`、`consume_pending_network_response()` 的返回 view 和 replay pending fallback 会优先读取外置 object 并按 codec 解码、校验 size/digest，旧 raw/envelope row 保持兼容。limitations 包含 `capacity_plan_only`、`external_brotli_zstd_gzip_body_object_runtime`、`gzip_fallback_when_optional_codecs_unavailable`、`inline_gzip_envelope_backward_compatible`、`external_body_metadata_columns_prepared` 和 `not_payload_integrity_verification`；因此该 endpoint 仍只是外置对象存储容量与迁移边界诊断，不是完整 payload integrity verification。

`GET /api/captures/zstd-dictionary-training-plan` 不新增表；它由 `application.capture_manifest.capture_zstd_dictionary_training_plan()` 输出 `zstd-dictionary-training-capacity-plan-v1`，用于规划 zstd dictionary training / selection registry，而不是训练或使用字典。profile 按 `expected_compressed_object_count`、`average_compressed_body_bytes`、`dictionary_segment_count`、`samples_per_dictionary`、`average_sample_bytes`、`target_dictionary_bytes`、`dictionary_rotation_days`、`mapping_row_bytes`、`expected_dictionary_compression_savings_rate` 和 `shard_count` 估算 baseline compressed body bytes、dictionary-compressed body bytes、incremental saved bytes、dictionary artifact bytes、mapping index bytes、net storage saved bytes、per-dictionary object count 和 per-shard mapping index sizing。`dictionary_training.segment_key_fields` 只使用 content-type bucket、site/host hash prefix、topic/crawl profile 和 capture month；`dictionary_artifacts.artifact_key_shape=zstd-dictionaries/{segment_id}/{rotation_epoch}/{dictionary_digest}.dict`；`dictionary_mapping_index.row_shape` 只保存 body digest prefix、content type bucket、segment id、dictionary digest/version、rotation epoch 和 codec level，并声明 `raw_url_persisted=false`、`payload_persisted=false`、`artifact_path_persisted=false`。limitations 包含 `capacity_plan_only`、`not_dictionary_trainer`、`not_runtime_compressor`、`not_warc_writer`、`not_wacz_builder`、`not_payload_recompression_job`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_read` 和 `artifact_paths_not_returned`；因此它是 dictionary artifact / mapping row / rotation policy sizing，不改变现有 pending response body 外置对象运行时。

`GET /api/captures/payload-reuse-observation-profile` 仍从 bounded `get_artifacts` / `post_artifacts` content hash sample 派生 `warc-revisit-payload-reuse-observation-profile-v1`，输出 input artifact count、distinct payload digest count、duplicate payload digest count、duplicate artifact count、observed payload bytes、dedupe candidate bytes、observed duplicate artifact/byte rates 和 bounded `top_duplicate_payloads`。每个 duplicate payload 只返回 `sha256:` digest prefix、artifact count、content length、content type code 和 dedupe candidate bytes，不返回 raw URL、artifact storage path、完整 digest 或 payload bytes。`top_duplicate_payload_limit`、`top_duplicate_payload_count` 和 `top_duplicate_payload_truncated` 会说明 bounded top list 的上限、返回数量和是否截断。limitations 包含 `compact_profile_only`、`bounded_artifact_sample_only`、`digest_match_only`、`not_payload_byte_compare`、`not_runtime_deduplication_decision`、`not_runtime_deduplication_store`、`artifact_paths_not_returned` 和 `payload_bytes_not_returned`；它是 WARC revisit / payload dedupe 的观察面，不是 runtime dedupe decision。

`GET /api/captures/artifact-storage-reference-profile` 不新增表；它复用 `application/storage_lifecycle.py` 的 `artifact_storage_reference_profile()`，返回 `content-addressed-artifact-reference-profile-v1`。profile 从未删除的 `get_artifacts` / `post_artifacts` row 以及 `PendingNetworkResponse.body_storage_path` 聚合同一 storage key 的 active reference count、GET/POST reference count、`pending_response_reference_count`、`active_reference_bytes`、`distinct_referenced_storage_bytes`、`unknown_size_reference_count`、distinct storage key count、multi-reference key count 和 bounded top referenced keys；`top_referenced_key_limit`、`top_referenced_key_count` 和 `top_referenced_key_truncated` 说明 top key list 的边界，limitations 包含 `top_referenced_keys_bounded`。soft-deleted artifact rows 不计入 active references。该 HTTP route 是只读 operator evidence，不返回 raw URL、artifact payload bytes，也不执行 object deletion；删除仍由显式 `storage-audit --delete` 控制。

`GET /api/captures/artifact-storage-missing-reference-profile` 不新增表；它复用 `application/storage_lifecycle.py` 的 `artifact_storage_missing_reference_profile()`，返回 `s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1`。profile 把 active DB artifact references 作为左侧，把 storage backend listing / future inventory manifest 作为右侧，输出 active reference count、distinct referenced storage key count、stored key count、`missing_reference_count`、`missing_storage_key_count`、`missing_reference_kind_counts` 和 bounded `missing_references`。每个 missing reference 只包含 storage key、GET/POST/pending response reference counts、referenced bytes 和 unknown-size reference count，不读取 payload bytes、不返回 raw URL，也不执行 repair/delete。limitations 包含 `live_listing_required`、`not_inventory_manifest_reader`、`not_cross_page_consistent_snapshot`、`not_payload_fixity_verification` 和 `not_repair_execution`；因此它是 S3 Inventory / Ozone Recon-inspired missing-object audit surface，不是 payload fixity verifier 或 object repair runtime。

`GET /api/captures/artifact-storage-object-lock-readiness-profile` 不新增表；它复用 `application/storage_lifecycle.py` 的 `artifact_storage_object_lock_readiness_profile()`，返回 `s3-object-lock-inspired-artifact-retention-readiness-profile-v1`。profile 借用 S3 Object Lock / MinIO object retention 的 `s3_object_lock_retention_legal_hold` vocabulary，汇总 `backend_retention_capabilities`、`object_lock_supported`、`retention_modes=[governance, compliance]`、`legal_hold` contract、`application_delete_gate_source=artifact_storage_deletion_plan_and_approval_status`、`minimum_age_seconds` 和 `blocked_retention_keys` 应用侧 gate。`reference_coverage` 只复制 active reference count、pending response count、bytes、distinct key count、multi-reference key count 和 top-list boundary count，不返回 `top_referenced_keys`、artifact storage path 或 raw URL。limitations 包含 `read_only_profile`、`metadata_only`、`not_object_lock_configuration`、`not_object_lock_verification`、`not_legal_hold_writer`、`not_retention_policy_enforcement`、`not_delete_execution`、`not_storage_inventory_reader`、`not_payload_fixity_verification`、`payload_bytes_not_read`、`raw_urls_not_returned` 和 `artifact_paths_not_returned`；因此它只是 object-lock readiness evidence，不配置 bucket、不写 legal hold、不验证 WORM retention、不执行删除。

`GET /api/captures/artifact-storage-wacz-fixity-inventory-plan` 不新增表；它复用 `application/storage_lifecycle.py` 的 `artifact_storage_wacz_fixity_inventory_plan()`，返回 `bagit-wacz-inspired-fixity-inventory-plan-v1`。profile 按 `expected_capture_count`、`captures_per_archive_part`、`average_archive_part_payload_bytes`、`average_manifest_path_bytes` 和 `shard_count` 估算 multi-capture WACZ 的 archive part count、archive payload TiB、`manifest-sha256.txt` payload manifest rows/bytes、`tagmanifest-sha256.txt` tag manifest rows/bytes 和 per-shard manifest sizing。`component_inventory` 只列 `archive/part-*.warc.gz`、`indexes/index.cdxj`、`pages/pages.jsonl`、`datapackage.json` 和 `datapackage-digest.json` 这类包组件形状，并声明 `payload_bytes_read=false`、`artifact_paths_returned=false`。limitations 包含 `capacity_plan_only`、`metadata_only`、`payload_bytes_not_read`、`not_multi_capture_wacz_builder`、`not_fixity_verification_runtime`、`not_storage_inventory_reader`、`not_zip64_validation`、`artifact_paths_not_returned` 和 `raw_urls_not_returned`；因此它只是 BagIt/WACZ fixity manifest sizing diagnostic，不生成 WACZ、不读取 payload、不扫描对象库存、不返回 artifact path 或 raw URL。

`GET /api/captures/artifact-storage-ocfl-lifecycle-plan` 不新增表；它复用 `application/storage_lifecycle.py` 的 `artifact_storage_ocfl_lifecycle_plan()`，返回 `ocfl-inspired-content-addressed-artifact-lifecycle-plan-v1`。profile 以 `content_addressed_payload_objects_plus_sharded_ocfl_inventory_sidecars` 作为 lifecycle model，按 `expected_payload_object_count`、`average_payload_bytes`、`inventory_segment_object_count`、`average_inventory_entry_bytes` 和 `shard_count` 估算 payload bytes/TiB、`estimated_inventory_segment_count`、`estimated_inventory_manifest_bytes`、`estimated_inventory_digest_sidecar_bytes`、`estimated_inventory_total_bytes` 和 per-shard sizing。`storage_root_layout` 借用 OCFL storage root / object inventory vocabulary，记录 `root_conformance_declaration=0=ocfl_1.1`、payload key shape、`inventory_segment_key_shape=artifact-inventory/{shard_id}/{segment_id}/inventory.json` 和 `inventory_digest_sidecar=inventory.json.sha256`。`ocfl_inspired_inventory_policy.object_inventory=sharded_inventory_segments_not_one_ocfl_object_per_payload`，per-payload OCFL object baseline 只用于说明 `avoid_per_payload_ocfl_object_at_billion_scale`。limitations 包含 `capacity_plan_only`、`metadata_only`、`not_ocfl_runtime_writer`、`not_ocfl_validator`、`not_per_payload_ocfl_object_layout`、`not_storage_inventory_reader`、`not_delete_execution`、`payload_bytes_not_read`、`raw_urls_not_returned` 和 `artifact_paths_not_returned`；因此它是 OCFL-inspired capacity/control-plane diagnostic，不是 OCFL writer、OCFL validator、payload byte reader、storage inventory reader 或删除执行器。

普通 `audit_artifact_storage()` / `storage-audit` 审计响应不会新增表。它从 storage backend key listing 与 active references 派生 `orphan_count` 和 bounded `orphan_keys` preview，并返回 `orphan_key_limit`、`orphan_key_count`、`orphan_key_truncated`。这些字段只说明审计预览列表的边界；完整对象生命周期仍由 deletion plan、审批 ledger 和显式 delete 路径控制。

`storage-audit --deletion-plan` 和 `GET /api/captures/artifact-storage-deletion-plan` 复用 `application/storage_lifecycle.py` 的 `artifact_storage_deletion_plan()`，返回 `content-addressed-artifact-deletion-plan-v1` dry-run。profile 从当前 storage key 列表、未删除 artifact rows 和 pending response body metadata 派生 `candidate_delete_keys`、`blocked_referenced_keys`、orphan count、stored count 和 referenced count；仍被 `PendingNetworkResponse.body_storage_path` 引用的 pending body object 会进入 `blocked_referenced_keys`，不会进入删除候选。profile 会生成 deterministic `plan_id`、`plan_digest` 和 `plan_fingerprint` 作为候选集合摘要；可选 `min_age_seconds` 会使用 artifact `created_at` 派生 `blocked_retention_keys`，缺少 `created_at` evidence 的 key 不进入删除候选。十亿级对象桶可使用 `storage-audit --deletion-plan --page` 或 HTTP `paged=true&cursor=...`，调用 `artifact_storage_deletion_plan_page()` 返回 `content-addressed-artifact-deletion-plan-page-v1`；该 profile 只扫描当前 storage page，返回 `next_cursor` / `has_more`，并只对 page keys 做 DB reference lookup，page cursor 和 page limit 会进入 `plan_fingerprint`。`cleanup_orphan_artifacts_for_deletion_plan_page()` 和 CLI `storage-audit --delete --approved-plan-page page.json` 会读取已批准的 paged plan，重新计算同一页 plan id/digest，匹配 latest approved ledger 后只删除该页当前 candidate keys，并返回 `content-addressed-artifact-deletion-plan-page-delete-v1`。这些 profile 不读取 payload bytes，不验证 object lock，也不是完整 retention policy、跨页一致快照或自动 GC。普通 `storage-audit --delete` 仍是旧全量路径；超大桶应按 approved paged plan 删除。

普通 deletion plan 中 `candidate_delete_keys`、`blocked_referenced_keys` 和可选 `blocked_retention_keys` 是 bounded previews。响应会分别记录 `candidate_delete_key_limit`、`candidate_delete_key_count`、`candidate_delete_key_truncated`、`blocked_referenced_key_limit`、`blocked_referenced_key_count`、`blocked_referenced_key_truncated`，以及 retention path 的 `blocked_retention_key_limit`、`blocked_retention_key_count`、`blocked_retention_key_truncated`。paged deletion plan 的 `candidate_delete_keys`、`blocked_referenced_keys` 和可选 `blocked_retention_keys` 也记录这些字段；limit 等于 `page_limit`，各 `*_key_truncated=false` 只说明当前 page 内列表未隐藏截断，后续 page 是否存在由 `has_more` / 顶层 `truncated` 表达。普通 `cleanup_orphan_artifacts()` 删除响应中的 `deleted_keys` 也是 bounded batch preview，会记录 `deleted_key_limit`、`deleted_key_count`、`deleted_key_truncated`；启用 retention 时的 `blocked_retention_keys` 也记录同一组 retention key preview 边界字段。`cleanup_orphan_artifacts_for_deletion_plan_page()` 的 page delete 响应同样记录 `deleted_key_limit`、`deleted_key_count`、`deleted_key_truncated`，其中 limit 等于 `page_limit`，`has_more` 只表示后续 page 是否存在。这些字段说明 key list preview 的边界；完整候选集合仍由 `plan_digest` / `plan_fingerprint` 代表。

`artifact_storage_deletion_approvals` 是最小 deletion-plan approval metadata ledger。字段包含 `plan_id`、`plan_digest`、`decision`、`approved_by`、`approval_note`、candidate / blocked count、`minimum_age_seconds`、`plan_fingerprint_json` 和 `created_at`；索引为 `plan_id + created_at` 与 `decision + created_at`。`storage-audit --approve-plan deletion-plan.json --approved-by ...` 和 `POST /api/captures/artifact-storage-deletion-approval` 都会读取 deletion-plan JSON 并调用 `approve_artifact_storage_deletion_plan()` 写入该表，返回 `content-addressed-artifact-deletion-approval-v1`。`GET /api/captures/artifact-storage-deletion-approval-status?plan_id=...` 复用 `artifact_storage_deletion_approval_status()` 返回 `content-addressed-artifact-deletion-approval-status-v1`，只读暴露 decision count、latest decision、latest plan digest、审批人、审批时间、候选/阻断计数和 `deletion_gate_open`，不返回 candidate key list；CLI 的 `storage-audit --approval-status ... --approval-status-plan deletion-plan.json` 可额外比较当前 plan JSON 的 `current_plan_id_matches_requested`、`current_plan_digest_matches_latest` 和 `current_plan_ready_for_delete_gate`，但仍只复制 plan id / digest。HTTP status endpoint 也支持 compact current-plan precheck：调用方可成对传入 `current_plan_id` 和 `current_plan_digest` query 参数，route 只构造包含 plan id / digest 的 `current_plan`，不接收、不保存、不返回 `candidate_delete_keys`；缺少任一参数会返回 400。`storage-audit --delete --require-approved-plan-id ...` 会把该表作为可选删除门禁，要求同 plan id 的 latest decision 为 `approved`，并在删除前用当前 storage/DB 状态重算 deletion plan id/digest；如果同 plan 后续被写入 `rejected`，旧 approved 不再放行删除；只有当前 digest 与 latest approved ledger 中的 `plan_digest` 一致才继续删除。该表不保存完整 candidate key list，不读取或复制 payload bytes，也不执行删除；HTTP approval endpoint 和 status endpoint 同样只处理 metadata，不执行删除。`current_plan_ready_for_delete_gate=true` 只是 latest decision + current plan digest precheck，不替代删除执行时的当前 storage/DB digest 重算；digest match 证明当前候选集合、阻断集合、prefix、limit 和年龄门槛摘要与审批材料一致，但不是 payload byte compare 或对象锁验证。

### `generated_script_run_benchmarks`

AI 生成脚本 run 的逐 URL benchmark evidence。`GeneratedScriptWorkflow` 评估 trial URLs 后，平台会把 `evaluation.trial_results` 拆成独立行，便于后续统计、筛选和 acceptance scoring。

该表记录：

- `run_id`
- `trial_index`
- `url`
- `success`
- `capture_kind`
- `capture_id`
- `error_kind`
- `error`
- `result_json`

`error_kind` 列只保存归一化后的短低基数值；raw-like / URL-like / stack-like trial error kind 会归并为 `runtime_error`，便于索引和聚合。完整 trial evidence 仍保存在 `result_json`，不把该列当作 raw error store。

### `generated_script_run_prompts`

AI 生成脚本 run 使用的 prompt/schema 版本证据。provider 返回 page-summary/profile/generate 阶段的 prompt metadata 后，平台会把它拆成独立行，避免只靠代码里的硬编码 prompt 推断历史 run 的行为。

provider 返回的 profile、generate、Generated Spec 和 page-summary JSON 还会带 `ai_call.profile=openai-responses-ai-call-usage-v1`，记录 model、prompt key/version/schema、attempt count、duration ms 和 Responses `usage` token 计数。该 evidence 进入既有 JSON 字段，不新增表；它不保存 raw prompt、raw completion、sample URL、HTML 或 API key，也不做价格表估算或预算拦截。

`GET /api/generated-scripts/ai-call-usage-scorecard` 的响应是 OpenAI Responses usage-inspired compact profile，不是新表。`ai_call_usage_scorecard.profile=openai-responses-generated-ai-call-usage-scorecard-v1` 会从最近 generated runs 的既有 `profile_json`、`generation_json` 和 `sample_summaries_json` 中读取 `ai_call` evidence，输出 input/profiled/unprofiled run counts、`ai_call_count`、token totals、attempt/duration totals、`average_total_tokens_per_profiled_run`、prompt key profiles、stage profiles、model profiles 和 bounded `top_token_call_profiles`。top token call profile 只包含 run id、stage、prompt key、model、input/output/total tokens、attempt count 和 duration ms，用于定位高成本 prompt/stage 热点；`top_token_call_limit`、`top_token_call_count` 和 `top_token_call_truncated` 说明热点列表的实际返回上限、返回数量和是否截断。limitations 包含 `compact_profile_only`、`recent_runs_only`、`token_usage_only`、`top_token_calls_bounded`、`not_price_estimate`、`not_budget_enforcement`、`not_prompt_cache`、`raw_prompts_not_returned`、`raw_completions_not_returned` 和 `raw_urls_not_returned`；它不新增 usage table，不返回 raw prompt、raw completion、raw URL、HTML 或 API key，也不是价格估算、预算执行或 prompt cache。

该表记录：

- `run_id`
- `stage`
- `prompt_key`
- `prompt_version`
- `schema_name`
- `instructions`
- `response_schema_json`

### `generated_script_benchmark_datasets`

可复用的 generated-script benchmark URL 集。操作员或后续自动采样流程可以把一组代表性 URL 保存为 dataset，然后在 `POST /api/generated-scripts` 中通过 `benchmark_dataset_id` 复用它们作为 trial URLs。每个 dataset 必须包含至少一个非空 URL。带 `expected_capture_kind` 的 URL 会参与 benchmark scoring；URL metadata 也可以包含 `expected_fields`，用于比较 generated capture result 中的 structured fields；metadata 还可以包含 `extraction_schema`，使用 `ExtractionSchema` 的 key fields 或 required fields 检查 structured fields 是否填充；metadata 也可以包含 `site_structure_expectations`，用于检查 trial result 返回的 `site_structure` / `site_structure_summary` 是否满足 DOM 深度、链接数、重复块、分页、auth-wall 和内容线索阈值。对照 Great Expectations 后，metadata 还可以包含 `quality_expectations`，当前支持 `min_non_empty_structured_fields`、`min_saved_record_count`、`require_probably_readable`、`min_readability_score`、`max_template_noise_ratio` 和 `expected_useful_text_digest`：字段规则要求 trial result 的 `fields` / `structured_fields` 至少有指定数量的非空值，记录规则要求 `saved_records` / `records` 或 `saved_information_summary.saved_record_count` 达到阈值，readability 类规则读取 `readability_signal` 或 `readable_text_extraction.readability_signal`，要求页面像正文页、可读性分数达到阈值且可见模板噪声比例不超过上限；`expected_useful_text_digest` 则比较同一 signal 下 `useful_text_signature.digest`，用 compact normalized readable text digest 验证保存的是预期正文而不是模板或无关内容。评分结果会把 `benchmark_score`、逐 URL `benchmark_expectation` 和更新后的 `acceptance` 保存在 generated run evaluation JSON 中。

该表记录：

- `name`
- `description`
- `apex_domain`
- `source`
- `metadata_json`

### `generated_script_benchmark_urls`

benchmark dataset 的逐 URL 记录。

该表记录：

- `dataset_id`
- `url`
- `expected_capture_kind`
- `metadata_json`（可包含 `expected_fields`、`extraction_schema`、`site_structure_expectations` 或 `quality_expectations`）

### `domain_route_packages`

受治理 route package 的注册与版本状态。

### `route_package_trial_runs`

route package 的 trial run 生命周期记录，包括：

- `schema_name`
- `artifact_namespace`
- `max_trial_urls`
- `executed_url_count`
- `successful_url_count`
- `failed_url_count`
- `acceptance_status`
- `acceptance_reason`
- `promotion_policy`
- promotion / rejection 时间

### `route_package_blocked_urls`

配额耗尽或延后释放的 URL 列表。

## 历史或过渡路由表

### `script_routes`

这张表和 `src/webarchiver/routes/` 目录来自更早的 DB-backed routing 方向。

当前对它的判定是：

- 表已由迁移 `0010_drop_script_routes` 删除
- ORM 映射已删除
- `src/webarchiver/routes/` runtime 已删除
- 它不再代表主文档的未来默认路由真相

后续实现不应继续使用它；新的路由能力应落在 governed route package selection 或未来显式 route package manifest 上。

## Artifact

### `get_artifacts`

保存响应 artifact，以 `(size_bytes, content_hash)` 为复用索引。`store_get_artifact()` 通过共享 `content_addressed_artifact_key()` 使用 sha256 content hash 生成对象 key：`get-artifacts/{digest_prefix}/{digest}.html`（HTML content type）或 `.bin`（其他 content type），写入前先查未删除同 digest/size artifact row，因此同一 payload 不重复写对象。storage backend 也执行最小 immutable write policy：local backend 遇到已存在 key 会复用既有 bytes 元数据而不覆盖，S3 backend 使用 `IfNoneMatch="*"` 条件写，`PreconditionFailed` 视为并发已有同 content-addressed key。该表的 `storage_path` 是 content-addressed object reference，不保存 raw URL；后续 payload digest index、WARC revisit writer 和 search indexing 都以 artifact `content_hash` / `size_bytes` 为 payload identity evidence。

### `post_artifacts`

保存 POST 请求体 artifact，也以 `(size_bytes, content_hash)` 为复用索引。`store_post_artifact()` 复用同一个共享 content-addressed helper，key 形状为 `post-artifacts/{digest_prefix}/{digest}.bin`，并在已有未删除同 digest/size row 时直接返回既有 row，不再写对象存储；若 DB row 缺失但对象 key 已存在，backend immutable write policy 也会避免覆盖同 key 对象。GET/POST 只区别 namespace 与响应 HTML suffix；这让请求体与响应体的基础 payload blob 保存都按内容地址去重。

## Capture

### `get_captures`

GET 抓取记录，指向：

- `url_id`
- `script_id`
- `artifact_id`
- `content_type_code`
- headers / final URL
- session reuse 上下文

### `post_captures`

POST 抓取记录，指向：

- `url_id`
- `script_id`
- `request_artifact_id`
- `response_artifact_id`
- `content_type_code`
- headers / final URL
- session reuse 上下文

### `capture_search_documents`

持久搜索文档表。`python3 -m webarchiver.main search-reindex` 会从最近的 GET / POST capture、关联 URL 和响应 artifact 预览生成或更新该表。HTML preview 会先经过 readable-text fallback 降噪，并在 `indexed_fields_json.readable_text_extraction` 记录 extractor 版本和 `readability_signal`，其中包含 `is_probably_readable`、文本长度、段落数、内容块数、启发式分数、`template_noise_text_length`、`template_noise_ratio`、`useful_text_signature.profile=dragnet-inspired-readable-content-signature-v1` / `digest`、`near_duplicate_signature.profile=simhash-inspired-readable-near-duplicate-signature-v1`、`near_duplicate_signature.fingerprint_hex`、`near_duplicate_evidence_only` / `not_deduplication_decision` limitations，以及可选 `derived_metadata.document_title` / `derived_metadata.leading_heading` / `derived_metadata.language`。`useful_text_signature` 是 normalized readable text 的派生 sha256 指纹，用来识别模板变化但正文相同的结果；它不替代原始 artifact `content_hash`。`near_duplicate_signature` 是 readable text token-frequency SimHash-like evidence，用于解释轻微改写正文的近似重复关系；它不是 exact content hash，也不参与当前自动 deduplication decision。对照 Tantivy 的 indexed / stored field 分离后，`build_capture_search_document()` 会先构造完整 `_search_vector_document` 供 `search_vector` 写入使用，再把过长文本字段压缩为 bounded stored preview；`indexed_fields_json.search_document_storage.profile=tantivy-inspired-indexed-vs-stored-text-v1` 会记录 `max_stored_text_chars`、`stored_text_truncated` 和 `indexed_but_not_fully_stored_fields`，避免 `capture_search_documents.document` 在十亿级 URL / 千亿次 crawl 下变成第二份全文仓库。

该表记录：

- `capture_kind`
- `capture_id`
- `url_id`
- `final_url`
- `original_url`
- `http_status`
- `captured_at`
- `document`
- `indexed_fields_json`
- `content_hash`

`GET /api/search` 有索引命中时使用该表返回 `search_source: "index"`、`matched_fields`、`rank` 和 `snippet`；没有索引命中时保留运行时扫描 fallback。`rank` 基于命中字段权重，URL 和错误字段高于响应体预览，排序再按 capture 时间回退。

## 迭代抓取状态

当前不使用旧式完整持久化 frontier 队列表。调度真相拆成多个事实层：

- `urls`：URL 身份与最新抓取摘要
- `apex_domains`：域名健康、冷却和预算状态
- `topic_frontier_states`：单 topic frontier 的持久调度状态表
- `crawl_jobs`：一次 frontier 运行、主题任务或策略批次的生命周期
- `frontier_attempts`：一次 URL 被选择、执行和反馈的事实
- `frontier_leases`：同步 run-next 的 lease 生命周期证据
- `host_budget_states`：host/domain 预算、并发、冷却和操作员策略状态
- `frontier_learning_events`：自动学习、人工复审和参数生效的 append-only 事件账本
- `topic_link_observations`：链接发现时的可审计 topic evidence
- `topic_link_edges`：基于 URL integer id 的紧凑 source -> target 链接聚合

### `urls` 表保留的最新抓取摘要字段

- `last_attempted_at`
- `last_success_at`
- `last_capture_id`
- `last_http_status`
- `last_error_kind`
- `consecutive_failures`

这些字段描述 URL 的最近正式抓取结果，不表达“为什么当前被压制”“下一次 retry/revisit 何时释放”或 topic-specific score。

### `topic_frontier_states`

单 topic frontier 的持久调度状态表。它不是持久化队列表，而是每个 URL 的 current frontier-state surface；运行时仍根据它、`urls` 和 `apex_domains` 计算投影。

该表记录：

- `url_id`
- `discovered_at`
- `discovery_depth`
- `discovery_source_url_id`
- `discovery_source_capture_kind`
- `discovery_source_capture_id`
- `crawl_status`
- `priority_score`
- `topic_score`
- `uncertainty_score`
- `score_breakdown_json`
- `suppression_reason`
- `retry_after`
- `revisit_after`
- `next_eligible_at`：由当前 `crawl_status` 派生的紧凑可执行时间键；`retry` 状态同步为 `retry_after`，`revisit` 状态同步为 `revisit_after`，queued / suppressed / retired 等不等待的控制状态保持 `NULL`。`ix_topic_frontier_states_status_next_eligible_priority` 支持 execution projection 用单个 timestamp prefilter ready rows，而不是在十亿级 frontier scan 时反复组合 retry / revisit 条件。
- `last_selected_at`
- `selected_count`
- `success_count`
- `failure_count`
- `last_render_mode`
- `last_content_signature`
- `duplicate_cluster_key`：canonical URL key 的 SHA-256 hex digest，用于 topic frontier 内的紧凑 duplicate cluster / lookup；sitemap frontier ingest 会在创建或更新 state 时写入，runtime projection 也会为旧数据 backfill；可读 canonical URL 继续保留在 decision audit 的 `canonical_key` 中。
- `metadata_json`

`FrontierRunner` 查询 `urls`、`full_domains`、`apex_domains` 和 `topic_frontier_states`，结合域名 cooldown/quota、路径启发式与持久 topic frontier state 计算每个 URL 的 eligibility 状态。执行型 projection 会先过滤 deleted URL、banned / paused domain、future `ApexDomain.cooldown_until`、持久 `suppression_reason`、非 `queued` / `retry` / `revisit` 状态，以及尚未释放的 `next_eligible_at`；诊断型 projection 仍保留 suppressed / terminal / waiting rows 作为 operator evidence。`next_eligible_at` 由 `ix_topic_frontier_states_status_next_eligible_priority` 支持 compact ready-row scan。`scheduler.url_identity.frontier_host_partition()`、`frontier_worker_assignment()` 和 `mercator_host_locality_key()` 分别生成 `ubicrawler-inspired-frontier-host-partition-v1`、`ubicrawler-inspired-frontier-worker-assignment-v1` 和 `mercator-inspired-host-locality-url-key-v1` evidence；`GET /api/frontier/page` 可返回 `partition_count`、`ring_version`、`worker_set_hash`、`highest-random-weight`、`frontier_locality_key` 等 compact 字段，但 limitations 仍包含 `not_worker_lease`、`not_frontier_claim`、`not_url_seen_store` 和 diagnostic-only 边界。`GET /api/frontier/worker-rebalance-plan` 返回 `rendezvous-ubicrawler-inspired-frontier-worker-rebalance-plan-v1`，会基于前 `limit` 个 projection item 计算 moved host / URL count、movement rate 和 bounded moved-host hash samples；sample list 带 `moved_host_sample_limit`、`moved_host_sample_count` 和 `moved_host_samples_truncated`，`sample_coverage.truncated` 由 `limit + 1` projection probe 派生，刚好等于 limit 时不标记截断。`frontier_worker_leases` 支持 `worker_lease_generation`；ready queue claim / claim-next / run-next 可写入 `worker_claim_evidence.profile=kubernetes-inspired-ready-queue-worker-claim-v1`，claim-next 会先按 worker active lease 拥有的 shard 缩小 ready row scan，并返回 `worker_shard_filter_evidence.profile=kubernetes-inspired-ready-queue-worker-shard-filter-v1`。`POST /api/frontier/worker-tick` / `FrontierRunner.frontier_worker_tick()` 返回 `kubernetes-inspired-frontier-worker-tick-v1`；后台配置包含 `WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS`、`WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS`、`WEBARCHIVER_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS`、`background_maintenance.branch_yield_recompute`、`BackgroundMaintenanceService.tick_branch_yield_recompute()`、`background-maintenance:branch-yield-recompute`、`WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED`、`pg_try_advisory_xact_lock`、`advisory_lock.skipped_count`、`advisory_lock.last_acquired`、`worker_id:shard_id:worker_lease_generation[:crawl_job_id]` 和 `BackgroundMaintenanceService.tick_frontier_worker()`；没有 assignment 时 `background_maintenance.frontier_worker_tick.status=disabled`，不会自动 acquire worker lease、rebalance shard 或执行 leader election，limitations 包含 `not_background_worker_daemon` 和 `not_leader_election`。`ix_frontier_worker_leases_worker_generation_status_expires` 支持按 worker/generation/status/expires 查询。`GET /api/frontier/ready-queue/claim-preview` 使用 `limit + 1` 判断 `preview_truncated`，limitations 包含 `bounded_preview`，并返回 `claim_order_policy.profile=cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1`；显式 shard 或 worker owned 单 shard 使用 `single_shard_hot_key_order`，顺序为 `shard_id + ready_bucket + topic_score_bucket DESC + branch_yield_score DESC + ready_at + priority_desc + url_id`，由 `ix_frontier_ready_queue_topic_claim_ordering` 支撑；全局 preview / claim-next 使用 `global_ready_bucket_topic_order`，顺序为 `ready_bucket + topic_score_bucket DESC + branch_yield_score DESC + ready_at + priority_desc + shard_id + url_id`，由 `ix_frontier_ready_queue_global_topic_claim_ordering` 支撑，`fairness_policy=shard_id_tie_breaker_only_to_avoid_low_shard_bias` 表示 shard id 只作 tie-breaker，避免低 shard bias。`GET /api/frontier/ready-queue/claim-pressure-profile` 返回 `solid-queue-pgmq-inspired-frontier-ready-queue-claim-pressure-profile-v1`，用同一 claim order 做 read-only bounded sample，重新读取当前 URL/domain/frontier state 并检查 worker lease、host budget policy/capacity，将 candidate 分类为 `claimable`、`blocked` 或 `stale`；响应包含 `claimability_counts`、`reason_counts`、`candidate_profiles` 和 `single_row_dequeue_readiness.profile=solid-queue-pgmq-inspired-ready-queue-single-row-dequeue-readiness-v1`，其中 `would_single_row_dequeue_stall_on_top_candidate` 和 `bounded_scan_required_to_find_first_claimable` 判断单行 dequeue 是否会被 top stale / blocked candidate 卡住；limitations 包含 `read_only_pressure_profile`、`not_row_lock`、`not_queue_mutation`、`not_single_sql_dequeue_update` 和 `raw_urls_not_returned`。`POST /api/frontier/ready-queue/reconcile` / `reconcile_frontier_ready_queue()` 返回 `kafka-inspired-frontier-ready-queue-reconciliation-v1`，对已 ready、未 suppressed、仍处于 queued / retry / revisit 的 hot rows 执行 `limit + 1` bounded locked scan，重新读取当前 URL/domain/frontier state，只把 URL 删除、domain policy、future `next_eligible_at`、suppression 或 terminal status 造成的 stale rows 标记为 blocked / suppressed / stale_projection，并写入 `row_key_json.reconciliation`；响应包含 `mutated_row_count`、`stale_reason_counts`、`mutated_status_counts`，limitations 包含 `not_full_queue_reconciliation`、`not_queue_delete`、`not_worker_lease` 和 `raw_urls_not_returned`。claim-next 候选扫描也会使用 `SKIP LOCKED`，响应 limitations 包含 `locked_candidate_claim` 和 `not_single_sql_dequeue_update`，`claim_locking_evidence.profile=postgres-skip-locked-ready-queue-claim-locking-v1` 记录 row lock。worker-bound run-next 不会回退到 runtime projection fallback；`require_ready_queue_worker_lease` 可启用 ready queue worker lease policy，默认运行时仍兼容未提交 worker evidence 的 claim。

`frontier_result_commits` 是 terminal result commit ledger；`uq_frontier_result_commits_commit_key` 防重复 commit key，`ix_frontier_result_commits_lease_attempt_url_status` 支持查询，ledger row 使用 `frontier-result-commit-ledger-entry-v1`，重复 key 返回 `ledger_status=already_recorded`。PostgreSQL path 使用 `INSERT ... ON CONFLICT DO NOTHING RETURNING id`；非 PostgreSQL / mock fallback 会标出 `not_atomic_database_upsert`、`not_frontier_result_commit_ledger_write`，仍不是完整 exactly-once worker side-effect commit。`frontier_leases` 记录 `lease_token`、`expires_at`、`finished_at`、`lease_expired` 等字段；生产可通过 in-process background maintenance 做 reclaim。

`GET /api/frontier/ready-queue/worker-commit-profile` / `frontier_ready_queue_worker_commit_profile()` 是 Sidekiq / Temporal 启发的只读 worker claim 与 terminal result commit coverage profile，响应 `sidekiq-temporal-inspired-frontier-worker-commit-profile-v1`，`source=frontier_ready_queue_and_frontier_attempts`。它采样当前 claimed `frontier_ready_queue` rows 和最近 terminal `frontier_attempts`，返回 `worker_claim_coverage`、`result_commit_coverage` 和 `idempotency_contract`；contract 把 `sidekiq_at_least_once_idempotent_jobs` 映射到当前 `frontier_result_commit` evidence、`frontier_result_commits` ledger、`uq_frontier_result_commits_commit_key` unique constraint、`frontier_lease_attempt_url` commit key scope、`worker_claim_source=frontier_worker_leases` 和 `late_or_duplicate_worker_results_must_reuse_commit_key` retry policy。terminal attempt profile 只返回 `commit_key_digest_prefix`，不返回 raw commit key；整体 limitations 包含 `bounded_claimed_ready_rows_only`、`bounded_recent_terminal_attempts_only`、`not_live_claim`、`not_worker_tick`、`not_lease_renewal`、`not_result_commit_writer`、`not_exactly_once_commit`、`raw_urls_not_returned`、`raw_worker_identity_not_returned` 和 `payload_bytes_not_read`。它不创建新表、不 claim ready row、不续约 worker lease、不写 result commit，只把现有 hot row claim evidence 与 terminal result ledger 覆盖暴露给 operator。

`scheduler.url_identity.frontier_url_seen_filter_plan()` 和 `GET /api/frontier/seen-filter-plan` 返回 `redisbloom-rocksdb-inspired-url-seen-filter-plan-v1`，按 `expected_url_count`、`false_positive_rate`、`shard_count` 估算 `bits_per_key`、hash count 和 per-shard sizing；limitations 包含 `not_runtime_membership_check`、`false_positive_possible` 和 `not_url_seen_store`。`scheduler.url_identity.frontier_tiered_seen_filter_plan()` 和 `GET /api/frontier/tiered-seen-filter-plan` 返回 `ribbon-xor-inspired-frontier-tiered-seen-filter-plan-v1`，按 hot mutable Bloom + cold sealed static filter 建模 URL-seen tiers，输出 all-mutable Bloom baseline、hot mutable Bloom shard sizing、sealed Ribbon / Xor / Binary fuse filter candidate segment sizing、recommended tier 的 `bytes_saved_vs_all_mutable_bloom` / `relative_byte_saving`、`false_positive_budget` 和 `dedupe_boundaries.authoritative_store_required=true`；limitations 包含 `not_runtime_membership_check`、`not_filter_builder`、`not_sealed_segment_writer`、`static_filters_require_rebuild_for_new_keys`、`false_positive_possible`、`not_url_seen_store` 和 `raw_urls_not_returned`。`scheduler.url_identity.frontier_cardinality_sketch_plan()` 和 `GET /api/frontier/cardinality-sketch-plan` 返回 `datasketches-redis-inspired-frontier-cardinality-sketch-plan-v1`，包含 `relative_standard_error`、`recommended_lg_k`、`not_runtime_counter` 和 `not_deduplication_decision`。`GET /api/frontier/cardinality-observation-profile` 返回 `datasketches-inspired-frontier-cardinality-observation-profile-v1`，从 bounded runtime projection 聚合 projected URL count、domain/host queue counts、status counts、topic score buckets 和 sketch candidate dimensions；`sample_coverage.truncated` 由 `limit + 1` projection probe 派生，只聚合前 `limit` 条。`frontier_attempt_retention_plan()` / `GET /api/frontier/attempt-retention-plan` 返回 `parquet-iceberg-inspired-frontier-attempt-retention-plan-v1`，模型是 `hot_attempt_rows_plus_columnar_cold_exports`；其中 `hot_attempt_compaction.profile=scylladb-cassandra-inspired-hot-attempt-compaction-policy-v1`、`time_window_compaction_with_ttl` 和 `compaction_goal=drop_expired_time_windows_without_row_by_row_delete` 记录 hot attempt rows 的 day/shard time-window + TTL policy hint，limitations 包含 `not_runtime_export_job`、`not_runtime_compaction_policy` 和 `not_lossless_raw_audit_store`。`frontier_state_log_compaction_plan()` / `GET /api/frontier/state-log-compaction-plan` 返回 `kafka-inspired-frontier-state-log-compaction-plan-v1`，模型是 keyed compacted latest frontier state + `uncompacted_update_head`，limitations 包含 `not_runtime_log`。`frontier_ready_bucket_scan_plan()` / `GET /api/frontier/ready-bucket-scan-plan` 返回 `bigtable-cassandra-inspired-frontier-ready-bucket-scan-plan-v1`，字段包含 `ready_bucket_seconds`、`expected_rows_per_ready_bucket_per_shard` 和 `not_runtime_queue_scan`。`frontier_host_priority_bucket_plan()` / `GET /api/frontier/host-priority-bucket-plan` 返回 `ubicrawler-cassandra-inspired-host-priority-bucket-plan-v1`，模型是 `compact_host_topic_priority_bucket_index`，按 host、topic bucket、priority bucket 和 active fraction 估算 `estimated_active_bucket_count`、per-shard bucket rows/bytes，并声明 primary scan 为 `host_topic_priority_bucket_then_ready_row_lookup`；limitations 包含 `not_runtime_priority_queue`、`not_runtime_queue_scan`、`not_host_budget_update`、`raw_page_text_not_returned` 和 raw URL 不返回边界。

`scheduler.url_identity.frontier_refetch_due_window_plan()` 和 `GET /api/frontier/refetch-due-window-plan` 不新增表；它返回 `nutch-stormcrawler-inspired-frontier-refetch-due-window-plan-v1`，按 Nutch `FetchSchedule` / `AdaptiveFetchSchedule` 和 StormCrawler status stream / next fetch date vocabulary 估算 revisit due window。模型是 `crawldb_fetch_time_plus_ready_bucket_due_window`：当前字段映射到 `topic_frontier_states.next_eligible_at`、`topic_frontier_states.revisit_after`、`frontier_ready_queue` 和 `frontier_attempts`，输出 due URL count、refetches/sec、changed / unchanged count、due index bytes、per-shard sizing 和 `ready_bucket_scan` pressure。limitations 包含 `capacity_plan_only`、`not_adaptive_fetchschedule_runtime`、`not_status_stream_runtime`、`not_runtime_due_window_scanner`、`not_ready_queue_mutation`、`not_http_validator`、`not_content_change_detector`、`not_frontier_claim`、`not_worker_lease`、`raw_urls_not_returned` 和 `payload_bytes_not_read`，因此它只是 refetch capacity diagnostic，不是 AdaptiveFetchSchedule runtime、StormCrawler topology/status stream、HTTP validator、content-change detector 或 ready queue mutator。

`GET /api/frontier/adaptive-refetch-status-profile` / `frontier_adaptive_refetch_status_profile()` 不新增表；它返回 `nutch-stormcrawler-inspired-frontier-adaptive-refetch-status-profile-v1`，source 为 `topic_frontier_states_refetch_metadata`，只读采样最近 `topic_frontier_states`。`adaptive_refetch_policy.reference_model=nutch_adaptive_fetchschedule_and_stormcrawler_next_fetch_date`，当前 due 字段是 `topic_frontier_states.next_eligible_at`，fallback due 字段是 `topic_frontier_states.retry_after` 和 `topic_frontier_states.revisit_after`，content-change signal 是 `topic_frontier_states.last_content_signature`，interval policy source 是 `FrontierStrategyDescriptor.refetch_policy`。响应聚合 `due_now_count`、`waiting_count`、`stale_due_count`、`overdue_bucket_counts`、`future_wait_bucket_counts`、`revisit_hint_counts` 和 `adaptive_refetch_evidence`，但不返回 raw URL 或 payload。limitations 包含 `read_only_profile`、`bounded_recent_frontier_states_only`、`not_full_due_window_scan`、`not_adaptive_fetchschedule_runtime`、`not_status_stream_runtime`、`not_ready_queue_mutation`、`not_http_validator`、`not_content_change_detector`、`not_frontier_claim`、`not_worker_lease`、`raw_urls_not_returned` 和 `payload_bytes_not_read`；因此它是当前 refetch/revisit metadata observation，不是 capacity plan、runtime scanner、HTTP validator、content-change detector、ready queue mutator 或 worker claim。

`scheduler.url_identity.frontier_opic_cash_capacity_plan()` 和 `GET /api/frontier/opic-cash-capacity-plan` 不新增表；它返回 `opic-nutch-inspired-frontier-cash-capacity-plan-v1`，按 OPIC（Online Page Importance Computation）和 Apache Nutch `OPICScoringFilter` / `CrawlDatum.getScore()` scoring boundary 估算 future frontier online page-importance cash state。模型是 `online_page_importance_cash_state_without_link_matrix`：按 URL count、daily fetch count、average outlinks、cash state row bytes、propagation event row bytes、retention days、cash priority bucket count 和 shard count 估算 `estimated_daily_propagation_event_count`、`estimated_retained_propagation_event_count`、OPIC cash state rows、outlink cash propagation events、priority bucket rows、总 GiB、per-shard rows 和 update pressure。`cash_state_row_shape` 只保留 URL id、OPIC shard、fixed-point cash、cash bucket、last update/distributed fetch id、incoming update count bucket、topic score bucket 和 priority score bucket；`propagation_event_shape` 只保留 source fetch day、target URL id、source URL id hash prefix、cash delta、outlink count bucket、source topic score bucket 和 source capture status bucket。`scheduling_contract` 明确 future importance signal 是 `opic_cash_bucket_as_additive_priority_feature`，且 `topic_score_boundary=opic_cash_never_overrides_topic_suppression_or_host_budget`；runtime mapping 仅指向现有 `topic_link_edges`、`topic_link_observations`、`frontier_attempts`、`topic_frontier_states` 和 `frontier_ready_queue`；current gaps 是 `opic_cash_not_persisted`、`outlink_cash_delta_not_materialized`、`priority_formula_does_not_include_opic_cash` 和 `no_adaptive_opic_window_runtime`。limitations 包含 `capacity_plan_only`、`contract_plan_only`、`not_runtime_opic_scoring_filter`、`not_cash_propagation_job`、`not_priority_mutation`、`not_full_link_matrix_store`、`not_pagerank_batch_job`、`not_frontier_claim`、`not_crawler_execution`、`not_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `outlink_lists_not_returned`；因此它只是 OPIC-style online importance state sizing，不创建 cash propagation job、不更新 priority、不执行 PageRank batch、不 claim URL 或执行 crawler。

`scheduler.url_identity.frontier_service_contract_plan()` 和 `GET /api/frontier/service-contract-plan` 不新增表；它返回 `urlfrontier-inspired-frontier-service-contract-plan-v1`，按 `frontier_service_pull_geturls_push_seturls` 合约估算 URLFrontier-style `GetURLs` / `SetURLs` envelope 的 request/event/bytes pressure，并把 `external_reference` 固定为 `crawler_commons_url_frontier_grpc_geturls_seturls`。该 helper 只读取请求参数并返回 capacity diagnostic，不写入 `frontier_ready_queue`、`frontier_attempts`、`topic_frontier_states` 或 worker lease 表。limitations 包含 `not_grpc_service`、`not_urlfrontier_implementation`、`not_batch_geturls_runtime`、`not_seturls_ingest_runtime`、`not_frontier_backend_replacement`、`not_worker_auth_protocol` 和 `raw_urls_not_returned`。


`GET /api/frontier/seen-filter-observation-profile` 同样不新增表；它返回 `redisbloom-rocksdb-inspired-url-seen-observation-profile-v1`，从 bounded runtime projection 聚合 observed canonical key count、canonical duplicate URL count、duplicate rate、status counts、false-positive sample budget 和 hashed duplicate clusters。`top_duplicate_clusters` 是最多 10 个 cluster 的 bounded top list，响应同时记录 `top_duplicate_cluster_limit`、`top_duplicate_cluster_count` 和 `top_duplicate_cluster_truncated`。`sample_coverage.truncated` 由内部 `limit + 1` projection probe 计算，实际聚合只使用前 `limit` 条，刚好等于 limit 时不标记截断。limitations 包含 `compact_profile_only`、`bounded_projection_only`、`not_full_frontier_queue`、`not_runtime_membership_check`、`not_url_seen_store`、`false_positive_possible` 和 `raw_urls_not_returned`，避免返回 raw URL 或 canonical key。

`GET /api/frontier/next-decision` 和 `frontier_decision_audits.decision_json.frontier_queue_summary` 不新增表；它们返回/保存 `heritrix-inspired-frontier-queue-summary-v1`。该摘要按 apex host 聚合 bounded runtime projection 的 total / eligible / blocked / suppressed / terminal / unknown、`next_eligible_at` 和 `max_priority`，并同时暴露 `queue_count`、`queue_limit`、`returned_queue_count` 和 `queue_truncated`。`queues` 只包含前 `queue_limit` 个 host queue summary；`queue_truncated=true` 表示还有未返回 host queue。该摘要是 operator evidence，不是 Heritrix BDB frontier、完整 request queue dump 或 worker ownership truth。

`GET /api/frontier/scope-profile` 不新增表；它返回 `heritrix-inspired-frontier-scope-profile-v1`，从 bounded runtime projection 聚合 `scope_decision_counts`、`scope_rule_profiles`、`suppression_hint_profiles` 和 `reason_tag_profiles`。该 profile 对照 Heritrix decide rules / sheets，把当前 status、domain eligibility、suppression 和 time 规则压缩成 `in_scope_ready`、`in_scope_waiting`、`out_of_scope`、`terminal` 和 `unknown` 这类低基数 scope decision。limitations 包含 `compact_profile_only`、`bounded_projection_only`、`not_heritrix_bdb_frontier`、`not_scope_enforcement`、`not_site_specific_sheet_runtime` 和 `raw_urls_not_returned`；因此它是 scope review evidence，不是新的 scope enforcement runtime、BDB frontier 或 site-specific sheet engine。

`GET /api/frontier/crawl-trap-pressure-profile` 不新增表；它返回 `bubing-heritrix-inspired-frontier-crawl-trap-pressure-profile-v1`，从 bounded runtime projection 聚合 `trap_candidate_count`、`trap_candidate_rate`、`trap_signal_profiles`、`trap_reason_tag_profiles`、`trap_suppression_hint_profiles`、`trap_path_class_profiles` 和整体 `path_class_profiles`。该 profile 对照 BUbiNG crawl trap resistance 与 Heritrix scope review，把 `query_trap`、`search`、`calendar-trap`、`query-trap`、`search-results` 等低基数 evidence 视为 crawl trap pressure，而不是 topic negative label；`trap_policy.classification_boundary=crawl_trap_evidence_not_topic_negative_label`。`sample_truncated` 由内部 `limit + 1` projection probe 计算，实际聚合只使用前 `limit` 条。limitations 包含 `compact_profile_only`、`bounded_projection_only`、`not_full_frontier_queue`、`not_trap_classifier_training`、`not_topic_relevance_label`、`not_auto_suppression_update` 和 `raw_urls_not_returned`；因此它是 trap pressure review evidence，不会训练 trap classifier、自动改 suppression，也不会把 raw URL 或 query 参数返回。

`GET /api/frontier/generate-readiness-profile` 不新增表；它返回 `nutch-inspired-frontier-generate-readiness-profile-v1`，从 bounded runtime projection 按 Nutch generate / fetchlist 思路聚合当前 due-for-fetch 候选。请求可设置 `limit`、`top_n` 和可选 `min_topic_score`；响应输出 `eligible_candidate_count`、`fetchlist_candidate_count`、`fetchlist_truncated`、`skip_reason_counts`、`status_counts`、`candidate_score_summary` 和 bounded `fetchlist_candidates`。候选只包含 URL id、canonical / host hash prefix、status、priority/topic/uncertainty/branch-yield score、render flag 和 next eligible time，不返回 raw URL。limitations 包含 `compact_profile_only`、`bounded_projection_only`、`not_nutch_crawldb_segment_generator`、`not_full_frontier_queue`、`not_live_claim`、`not_fetch_segment_writer` 和 `raw_urls_not_returned`；因此它是 generate readiness audit surface，不是 Nutch segment writer、live claim 或完整 frontier queue。

`GET /api/frontier/seen-filter-key` 不新增表；它调用 `scheduler.url_identity.frontier_url_seen_filter_key()`，把单个 URL canonicalize 后映射为 `redisbloom-rocksdb-inspired-url-seen-filter-key-v1` diagnostic key，返回 `canonical_hash_prefix`、`shard_id`、`filter_key` 和 `raw_url_persisted=false`。该 endpoint 只记录 future RedisBloom / RocksDB URL-seen store 的 key evidence，limitations 包含 `diagnostic_key_only`、`not_url_seen_store`、`not_runtime_membership_check`、`false_positive_possible` 和 `not_content_seen_fingerprint`，不会创建 runtime membership row、Bloom filter 或 content fingerprint table。

Worker tick 的续约边界和 ready queue worker claim 一致：只接受 active 且未过期的 `frontier_worker_leases` generation；过期 generation 会返回 `worker_lease_not_active`，不能被 `POST /api/frontier/worker-tick` 续活后再 claim。`worker_id` 会在 API 和 service 边界去除首尾空白，空白 worker id 会被拒绝，避免同一 worker 在 lease / claim evidence 中分裂为多个身份。

后台维护服务可选驱动同一 worker tick primitive：`WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS` 控制 tick 间隔，`WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS` 使用 `worker_id:shard_id:worker_lease_generation[:crawl_job_id]` 格式声明静态 assignment，`BackgroundMaintenanceService.tick_frontier_worker()` 会为每个 assignment 周期性创建独立 session 并调用 `FrontierRunner.frontier_worker_tick()`。该 loop 只执行已经 acquire 的 active/unexpired generation；不会自动 acquire worker lease、rebalance shard 或执行 leader election。没有 assignment 时 `background_maintenance.frontier_worker_tick.status=disabled`，即使全局 background maintenance 已开启，也不会启动 worker tick 子循环。后台维护也会按 `WEBARCHIVER_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS` 调用 `BackgroundMaintenanceService.tick_branch_yield_recompute()`，以独立 session 执行 `TopicLearningService.recompute_branch_yield_metrics()` 并在 `/health` 暴露 `background_maintenance.branch_yield_recompute` 状态；这只刷新 `branch_yield_metrics` 聚合，不创建新 scorer version，也不自动激活模型。`/health.operations_profile.profile=opentelemetry-prometheus-inspired-api-health-operations-profile-v1` 是 compact health schema：聚合 `task_status_counts`、`current_error_task_count`、`error_type_counts`、`advisory_lock_skipped_total` 和 `advisory_lock_last_acquired_counts`，并用 `low_cardinality_fields_only`、`not_raw_error_text`、`not_raw_advisory_lock_keys`、`not_worker_identity` 和 `not_raw_urls` 固定声明不把 raw error、lock key、worker identity 或 URL 放进监控 profile。多实例部署可选设置 `WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED=true`：每个后台子任务先用 PostgreSQL `pg_try_advisory_xact_lock` 抢 transaction-level advisory lock，branch yield recompute 使用 key `background-maintenance:branch-yield-recompute`，抢不到就跳过本 tick，并在 `/health` 的 `advisory_lock.skipped_count`、`advisory_lock.last_acquired` 和 `advisory_lock.last_key` 暴露状态；该协调只是减少重复 tick，不是 leader election，也不是 exactly-once worker runtime。

### `frontier_decision_audits`

`POST /api/frontier/run-next` 的持久决策审计表。它不是新的 frontier 队列表，也不是完整 lease/job 表；它保存每次 run-next 的投影摘要、选中 URL、`decision_json.candidate_snapshot` 有界候选快照和执行结果，为后续持久 job lease / recovery 设计提供证据接口。`candidate_snapshot` 只保存当前投影前 25 个候选的重放字段和 `truncated` 标记，不是完整队列真相。`decision_json.strategy` 保存最终生效的 strategy descriptor；如果 active strategy row 存在但 `descriptor_json` 已损坏或不再通过当前 runner 校验，审计会在 `strategy.runtime_resolution` 中记录 `status=fallback_to_default`、`reason=invalid_active_descriptor`、被忽略的 strategy version、fallback version 和 `validation_error`。

该表记录：

- `decision_kind`
- `status`
- `reason`
- `selected_url_id`
- `selected_url`
- `selected_status`
- `decision_json`：包含 `selected`、`candidate_snapshot`、`next_eligible_at` 和 `strategy`，必要时包含 `strategy.runtime_resolution`
- `counts_json`
- `result_json`
- `created_at`

### `frontier_leases`

迁移 0019 新增。`POST /api/frontier/run-next` 选中 URL 后写入该表，记录本次同步 lease claim、过期时间、完成状态和结果 payload。run-next terminal 路径的 `result_json.frontier_claim_update` 会记录 `frontier-claim-update-contract-v1`，把 `scheduler_claim`、`capture_execute` 和 `frontier_state_update` 三个阶段，以及 attempt terminal status 到 lease terminal status 的映射落到同步 lease evidence 中。`POST /api/frontier/leases/expire-stale` 会把过期但仍处于 `claimed` 的记录标为 `expired`，并在 `result_json` 写入 `lease_expired` 证据、同一 `frontier_claim_update` contract 和 `frontier_reclaim_evidence.profile=sqs-bullmq-inspired-stalled-claim-reclaim-v1`，使 manual reclaim path 也能被后续 worker claim / status update 设计复用；生产可通过 in-process background maintenance 周期性调用同一 reclaim primitive。它是当前 run-next synchronous lease lifecycle 的持久证据，不是完整异步 job queue、分布式 worker recovery、dead-letter queue 或 lock renewal protocol。

该表记录：

- `url_id`
- `url`
- `lease_token`
- `status`
- `expires_at`
- `finished_at`
- `result_json`
- `created_at`

`POST /api/frontier/leases/{lease_id}/renew` 只会在 `lease_token` 匹配且 lease 仍为 `claimed` 时延长 `expires_at`。续期结果会写入 `result_json.frontier_lease_renewal.profile=bullmq-temporal-inspired-lease-renewal-v1`，记录 visibility timeout、renewed/expires 时间、token requirement 和当前不是后台 heartbeat loop / worker liveness probe / exactly-once commit 的限制。

`GET /api/frontier/lease-health-profile` 会读取 bounded recent lease sample，返回 status counts、stale / renewable claimed counts、renewal / reclaim evidence coverage 和 claimed age buckets。响应包含 `sample_coverage`，记录 `lease_limit`、`sampled_lease_count` 和 `lease_sample_truncated`；截断判断来自 `limit + 1` probe，只聚合前 `limit` 条。该 profile 用于 operator 判断 lease pressure，不是全量 queue scan、worker liveness probe 或 dead-letter queue。

### `crawl_jobs`

迁移 0025 以新的语义重新引入 `crawl_jobs`。它不是旧 `crawl_frontier` 队列表的一部分，而是一次 frontier 运行、主题任务、策略批次或持续 crawl 会话的控制记录。

该表记录：

- `name`
- `status`
- `topic`
- `objective`
- `frontier_strategy`
- `scorer_version`
- `policy_snapshot_json`
- `seed_urls_json`
- `started_at`
- `paused_at`
- `finished_at`
- `stop_reason`

`FrontierRunner.create_crawl_job()`、`pause_crawl_job()`、`resume_crawl_job()`、`finish_crawl_job()` 和 `/api/frontier/jobs` 控制面使用该表。`run_next()` 在没有显式 job 时会使用或创建 `default-frontier` active job。

### `frontier_attempts`

迁移 0025 新增。该表保存一次 URL 被调度、执行和反馈的核心事实。

该表记录：

- `crawl_job_id`
- `url_id`
- `topic_frontier_state_id`
- `frontier_lease_id`
- `status`
- `selected_priority`
- `selected_topic_score`
- `selected_uncertainty_score`
- `selected_frontier_status`
- `decision_reason`
- `host_budget_snapshot_json`
- `result_json`
- `error_kind`
- `error_message`
- `started_at`
- `finished_at`

成功、失败、trial terminal outcome 和 stale lease reclaim 都会更新 attempt 结果，使 run-next 不只留下最终 capture 指针，也能解释当时为什么选择该 URL、使用了什么 host budget 状态、最后发生了什么。`error_kind` 和 `result_json.error_kind` 只保存短低基数错误类型；来自 trial worker / generated crawler runtime 的 raw-like / URL-like / stack-like error kind 会归并为 `runtime_error`，避免十亿级 URL / 千亿次 attempt 下把错误列变成 raw URL 或高基数文本载体。run-next terminal attempt 和 stale lease reclaim 的 `result_json.frontier_claim_update.profile=frontier-claim-update-contract-v1` 会记录稳定 stage names（`scheduler_claim`、`capture_execute`、`frontier_state_update`）和 attempt/lease terminal status 映射，作为后续拆分异步 worker claim / fetch / status update 前的同步 contract evidence。run-next terminal attempt 和 stale-reclaimed selected attempt 还会记录 `frontier_result_commit.profile=temporal-inspired-frontier-result-commit-v1`，用 lease id、attempt id 和 URL id 形成 compact commit key，作为 at-least-once / late worker result 的审计 evidence。0035 已新增 `frontier_result_commits` unique `commit_key` ledger 和 `uq_frontier_result_commits_commit_key`；稳定主键的 PostgreSQL terminal attempt 会通过 `INSERT ... ON CONFLICT DO NOTHING RETURNING id` 写入 `frontier-result-commit-ledger-entry-v1` compact row，重复 key 会标记 `ledger_status=already_recorded`。这避免了重复 key 下应用层 check-then-insert 的并发竞争，但仍只是 terminal result commit ledger，不是完整 worker side-effect exactly-once protocol；非 PostgreSQL / mock fallback 仍会用应用层 check-then-insert，并用 `not_atomic_database_upsert` 标明该兼容路径不是原子 upsert。缺少稳定 lease / attempt / URL id 的兼容 evidence-only 路径仍会保留 `not_frontier_result_commit_ledger_write`。stale lease reclaim 还会记录 `frontier_reclaim_evidence.profile=sqs-bullmq-inspired-stalled-claim-reclaim-v1`，暴露 visibility timeout、reclaim limit、是否立即 requeue 和 at-least-once 风险；如果该 lease 对应 claimed `frontier_ready_queue` row，row 会被改回 `retry` 并写入 `row_key_json.reclaim.profile=sqs-bullmq-inspired-ready-queue-visibility-reclaim-v1`，用于说明 hot queue row 因 visibility timeout 重新可 claim。成功路径的 `result_json` 会保留 `execution_latency_ms`；当脚本返回 discovery / 保存证据时，还会记录 `discovered_count` 和 `saved_information_summary`，摘要包含 capture result status、discovered preview 数量、structured field 数量、saved record 数量和 saved tables。若脚本结果带有 declarative `record_identity`，或能从 `saved_records` / `records` / `structured_fields` / `fields` 推导 compact record payload，`saved_information_summary.record_identity_evidence.profile=airbyte-singer-inspired-saved-record-identity-v1` 会保存 bounded identity digest、digest count、truncation flag 和 hashed cursor value evidence；它不保存 raw record value，不是 entity store，也不是 deduplication decision。对照 IRLbot 后，成功路径也会记录 `discovery_fanout_summary.profile=irlbot-inspired-discovery-fanout-v1`，包含 `discovered_count`、`preview_count`、`preview_truncated`、`fanout_bucket` 和 `raw_url_list_persisted=false`；该摘要是 count-only fanout pressure evidence，不是 spam classifier、durable request queue 或 raw discovered URL list store。

### `host_budget_states`

迁移 0026 新增。该表是调度层拥有的 host/domain 预算状态，不替代 `apex_domains` 的兼容摘要，但用于 run-next 的 host capacity 判断和操作员控制。

该表记录：

- `apex_domain_id`
- `host_key`
- `status`
- `cooldown_until`
- `recent_success_count`
- `recent_failure_count`
- `crawl_count`
- `in_flight_count`
- `allowed_concurrency`
- `rolling_latency_ms`
- `rolling_yield_score`
- `last_success_at`
- `last_failure_at`
- `last_policy_update_source`
- `metadata_json`

`FrontierRunner.run_next()` 会检查 `status`、`cooldown_until`、`in_flight_count` 和 `allowed_concurrency`；`/api/frontier/host-budgets/{budget_id}/policy` 可由操作员调整 status、cooldown 和 concurrency。`GET /api/frontier/host-pacing-profile` 不新增表；它返回 `scrapy-autothrottle-inspired-host-pacing-profile-v1`，从 bounded runtime frontier projection 和 `host_budget_states` 汇总 selectable / waiting / suppressed counts、`wait_reason_counts`、host budget status counts、saturated/cooldown host counts 和 latency/adaptive-delay 覆盖度。响应包含 `sample_coverage`，分别记录 `projection_limit` / `projected_url_count` / `projection_truncated` 与 `host_budget_limit` / `host_budget_count` / `host_budget_truncated`，避免把 bounded projection 或 host budget sample 误读为完整调度全集。limitations 包含 `compact_profile_only`、`bounded_projection_only`、`not_full_frontier_queue`、`not_runtime_autothrottle_controller`、`raw_urls_not_returned` 和 `not_worker_lease`。

`scheduler.url_identity.frontier_host_politeness_token_bucket_plan()` 和 `GET /api/frontier/host-politeness-token-bucket-plan` 不新增表；它返回 `scrapy-heritrix-bubing-inspired-host-politeness-token-bucket-plan-v1`，按 `host_slot_token_bucket_with_lazy_refill` 估算 future host politeness state，而不是写入 runtime token bucket。该 plan 对照 Scrapy AutoThrottle download slots、Heritrix politeness delay、crawler4j `setPolitenessDelay()`、BUbiNG per-host politeness 和 Mercator front/back queues，输出 host state bytes、effective per-host fetch rate、required concurrently fetchable hosts、token debits、lazy refill evaluations、periodic refill anti-pattern、claim state bytes/day 和 per-shard pressure。`state_row_shape` 只保存 compact host hash / scheme / policy scope / token / refill / cooldown / latency / yield / robots / status 字段，不保存 raw host 或 raw URL。limitations 包含 `capacity_plan_only`、`not_runtime_token_bucket`、`not_autothrottle_controller`、`not_host_budget_mutation`、`not_ready_queue_claim_gate`、`not_robots_fetcher`、`not_worker_lease`、`raw_hosts_not_returned` 和 `raw_urls_not_returned`。

### `topic_scorer_versions` / `topic_learning_runs`

迁移 0028 新增。`topic_learning_runs.evaluation_report_json` 和 `topic_scorer_versions.evaluation_report_json` 保存 learning run 的 candidate evaluation evidence，包括 `parameter_drift`、feature-log coverage、`training_validation_split.profile=topic-learning-deterministic-holdout-v1`、validation label counts、validation metrics 和 `not_time_based_backtest` / `not_online_ab_test` 限制说明。`GET /api/topic-review/scorer-versions` 会从该 report 派生 compact `model_ops_summary`；当 `training_validation_split` 存在时，summary 会包含 `validation_holdout`。

`GET /api/topic-review/scorer-deployment-profile` 不新增表；它由 `TopicLearningService.scorer_deployment_profile()` 从最近 `topic_scorer_versions` 派生 `mlflow-vespa-inspired-topic-scorer-deployment-profile-v1`。响应包含 active scorer version、status counts、deployment status counts 和 bounded `deployment_profiles`，每个 version 只暴露 scorer version id/version、status、deployment status、base version、example count、feature-log coverage status、activation reason、validation holdout status 和 activation time。limitations 包含 `compact_deployment_profile_only`、`bounded_scorer_versions_only`、`not_model_artifact_registry`、`not_online_ab_test`、`not_automatic_scorer_activation`、`raw_training_examples_not_returned` 和 `raw_urls_not_returned`；因此它是 registry-style 只读部署摘要，不返回 raw training examples、raw URL、feature rows 或 model artifact。

`GET /api/topic-review/feature-log-capacity-plan` 不新增表；它由 `TopicLearningService.topic_feature_log_capacity_plan()` 输出 `vespa-river-inspired-topic-feature-log-capacity-plan-v1`，用于按 `expected_frontier_url_count`、`labeled_sample_rate`、`average_feature_log_bytes`、`retained_scorer_version_count` 和 `shard_count` 估算 topic scorer compact feature-log rows 的数量、总 GiB、per-shard row/byte sizing 和 row shape。row shape 只包含 `url_id`、scorer/version keys、低基数 feature、label bucket 与 `raw_url_persisted=false`；training boundaries 标明 snapshot 来源是 bounded feature rows + labels，holdout 是 deterministic URL-id bucket，online update 仍需要 manual learning run 或 review gate。limitations 包含 `capacity_plan_only`、`not_runtime_feature_store`、`not_online_training_job`、`not_model_artifact_registry`、`not_automatic_scorer_activation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`；因此它是训练证据容量诊断，不创建 feature store、训练任务、模型 registry 或自动 scorer activation。

`GET /api/topic-review/frontier-logged-bandit-feedback-capacity-plan` 不新增表；它由 `TopicLearningService.frontier_logged_bandit_feedback_capacity_plan()` 输出 `open-bandit-vowpal-inspired-frontier-logged-bandit-feedback-capacity-plan-v1`，用于按 Open Bandit Pipeline logged bandit feedback / OPE 和 Vowpal Wabbit `action:cost:probability | compact_context_features` 形状估算 future frontier decision feedback export。selected runtime decision audit 会在现有 JSONB `decision_json.logged_bandit_feedback.profile=open-bandit-vowpal-metarank-inspired-frontier-logged-feedback-metadata-v1` 写入 compact `frontier_runtime_deterministic_policy` metadata，包含 `behavior_policy_id`、`behavior_policy_kind=deterministic_best_first`、`action_probability=1.0`、`selection_probability=1.0`、`propensity_model=deterministic_selected_action_probability`、selected URL integer id、candidate action count/rank 和 candidate set hash prefix；该 block 不保存 raw URL 或 raw branch scope key。模型是 `compact_context_action_reward_propensity_rows`：按 `expected_decision_count`、`logged_feedback_sample_rate`、candidate action sample、row bytes、retained policy count 和 shard count 估算 logged feedback rows、candidate action rows、policy evaluation rows、reward join rows、总 GiB/TiB 和 per-shard sizing。row shape 只保留 decision day/shard/id、低基数 context buckets、selected URL id、candidate set digest、behavior policy id、`action_probability` 和 delayed reward buckets；`raw_url_persisted=false`、`raw_page_text_persisted=false`、`raw_branch_scope_key_persisted=false`。`ope_contract` 明确 `behavior_policy_required=true`、`action_probability_required=true`、Open Bandit Pipeline feedback keys 和 delayed reward join；`runtime_mapping.current_sources` 是 `frontier_decision_audits`、`frontier_attempts`、`topic_page_labels` 和 `branch_yield_metrics`，current gaps 是 `selected_runtime_action_probability_logged_as_deterministic_propensity_only`、`historical_decisions_may_lack_action_probability`、`candidate_action_set_compact_profile_only`、`candidate_action_set_not_materialized` 和 `reward_join_compact_profile_only`。limitations 包含 `capacity_plan_only`、`contract_plan_only`、`not_runtime_bandit_policy`、`not_logged_bandit_export_job`、`not_counterfactual_policy_evaluation`、`not_exploration_probability_logger`、`not_full_candidate_action_export_job`、`not_materialized_candidate_action_table`、`not_point_in_time_correct_reward_export_job`、`not_online_training_job`、`not_automatic_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `raw_branch_scope_keys_not_returned`；因此它是 OPE-ready log contract 和容量诊断，不新增 export job、stochastic exploration logger、materialized candidate-action table、reward export、OPE estimator、online trainer 或 strategy activation。

`GET /api/topic-review/frontier-ranking-feedback-readiness-profile` 不新增表；它由 `TopicLearningService.frontier_ranking_feedback_readiness_profile()` 输出 `metarank-inspired-frontier-ranking-feedback-readiness-profile-v1`，source 为 `frontier_decision_audits_frontier_attempts_topic_labels_branch_yield_metrics`，用于按 Metarank ranking event / interaction event / click-through join 边界检查当前 frontier feedback 是否可进入后续 offline join。profile 只读取 bounded recent `frontier_decision_audits`、`frontier_attempts`、`topic_page_labels` 和 `branch_yield_metrics`；`sample` 返回 `ranking_event_count`、`ranking_event_with_action_probability_count`、`ranking_event_with_strategy_version_count`、`selected_url_id_count`、`terminal_attempt_count`、`attempt_result_event_count`、`topic_label_event_count` 和 `branch_yield_metric_count`。`join_readiness` 返回 `decision_to_attempt_join_ready_count`、`decision_to_label_join_ready_count`、`reward_signal_event_count`、`readiness_status`、`blockers`、`selected_url_id_missing`、`action_probability_coverage_rate` 和 join coverage rates；status 为 `ready_for_offline_feedback_join` 或 `needs_more_feedback_evidence`，blockers 包含 `action_probability_missing`、`selected_url_id_missing` 和 `reward_signal_missing`。`event_stream_contract` 明确 `ranking_event=frontier_decision_audits`、`interaction_event=frontier_attempts + topic_page_labels`、`item_event=topic_frontier_states/url_id metadata (not read here)`、`reward_join_key=selected_url_id/url_id` 和 `action_probability_required=true`；`metarank_boundaries` 明确 `feature_events=compact_topic_feature_log`、`feedback_join=bounded_readiness_profile_only` 和 `ranker_training=not_runtime_ranker_training`。limitations 包含 `compact_profile_only`、`bounded_recent_decisions_only`、`bounded_recent_attempts_only`、`bounded_recent_labels_only`、`bounded_branch_yield_metrics_only`、`not_runtime_ranker`、`not_feedback_join_job`、`not_model_training`、`not_counterfactual_policy_evaluation`、`not_automatic_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `raw_branch_scope_keys_not_returned`；因此它只是只读 readiness profile，不新增 runtime ranker、feedback join job、model training 或 automatic activation。

`GET /api/topic-review/frontier-reward-join-profile` 不新增表；它由 `TopicLearningService.frontier_reward_join_profile()` 输出 `feast-inspired-frontier-reward-join-profile-v1`，用于按 Feast point-in-time join 边界把 bounded recent selected decision 与 delayed reward evidence 做 compact preview。profile 只读取现有 `frontier_decision_audits`、`frontier_attempts`、`topic_page_labels` 和 `branch_yield_metrics`；`reward_rows` 只保存 `decision_id`、`selected_url_id`、`attempt_id`、`topic_label_id`、`behavior_policy_id`、`action_probability_present`、topic label bucket、capture success bucket、saved-information bucket 和 final reward bucket，不保存 raw URL、raw page text 或 raw branch scope key。`reward_join` 返回 `join_status`、blockers、decision-to-attempt / decision-to-label join rates、logged-feedback coverage、reward bucket counts、capture bucket counts、saved-information bucket counts 和 branch reward summary；`point_in_time_contract` 声明 `entity_key=selected_url_id`、`event_time=frontier_decision_audits.created_at` 和 `reward_observed_after_decision=true`。limitations 包含 `compact_profile_only`、`bounded_recent_decisions_only`、`not_materialized_training_table`、`not_point_in_time_correct_export_job`、`not_counterfactual_policy_evaluation`、`not_online_training_job` 和 `not_automatic_strategy_activation`；因此它不新增 materialized training table、point-in-time correct export job 或 OPE runtime。

`GET /api/topic-review/frontier-candidate-action-profile` 不新增表；它由 `TopicLearningService.frontier_candidate_action_profile()` 输出 `open-bandit-metarank-inspired-frontier-candidate-action-profile-v1`，source 为 `frontier_decision_audits_candidate_snapshots_logged_feedback_metadata`。profile 只读取 bounded recent `frontier_decision_audits` 中的 `decision_json.candidate_snapshot.items` 和 `decision_json.logged_bandit_feedback.candidate_set_hash_prefix`，输出 compact `candidate_action_rows`：每行只保存 `decision_id`、`selected_url_id`、`candidate_url_id`、`candidate_frontier_id`、`candidate_rank`、`candidate_status`、selected flag、`candidate_set_hash_prefix`、behavior policy id、action probability presence、topic / uncertainty / priority buckets 和 suppression bucket，不保存 raw URL、raw page text 或 raw branch scope key。`candidate_action_profile` 返回 `candidate_action_profile_ready` 或 `needs_more_candidate_action_evidence`，blockers 包含 `candidate_action_snapshot_missing`、`logged_feedback_metadata_missing` 和 `candidate_set_hash_missing`；contract 声明 `join_key=decision_id_plus_candidate_url_id`、`position_field=candidate_rank` 和 `selected_action_field=selected`。limitations 包含 `compact_profile_only`、`bounded_recent_decisions_only`、`bounded_candidate_snapshot_only`、`not_materialized_candidate_action_table`、`not_full_candidate_action_export_job`、`not_counterfactual_policy_evaluation`、`not_online_training_job`、`not_automatic_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `raw_branch_scope_keys_not_returned`；因此它只是 bounded candidate action profile，不创建完整 candidate-action export 或 OPE training table。

`GET /api/topic-review/frontier-ltr-feature-store-profile` 不新增表；它由 `TopicLearningService.frontier_ltr_feature_store_profile()` 输出 `solr-ltr-inspired-frontier-feature-store-profile-v1`，用于按 Apache Solr Learning To Rank 的 feature store / model store 边界检查当前 `TopicFrontierState.metadata_json.topic_feature_log` 和 `TopicPageLabelRecord` judgment 覆盖。profile 返回 feature store name、feature schema version、sparse compact JSON format、feature log coverage、judgment count、label counts、topic / uncertainty score buckets、feature name counts、`raw_like_feature_name_count`、graph feature coverage 和 training readiness；raw-like feature names 只计数，不作为可消费 feature 输出。limitations 包含 `bounded_recent_state_sample_only`、`bounded_recent_judgment_sample_only`、`not_runtime_feature_store`、`not_ltr_model_training`、`not_runtime_frontier_rerank`、`not_automatic_scorer_activation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`；因此它只是只读 readiness profile，不上传 feature store、不训练模型、不启用 runtime rerank。

`GET /api/topic-review/scorer-feature-cache-plan` 不新增表；它由 `TopicLearningService.topic_scorer_feature_cache_plan()` 输出 `vespa-rocksdb-inspired-topic-scorer-feature-cache-plan-v1`，用于按 `expected_frontier_url_count`、`scored_url_fraction_per_day`、`average_feature_cache_row_bytes`、`cache_hit_rate`、`retained_scorer_version_count` 和 `shard_count` 估算 online topic scoring 前的 compact feature-cache lookup pressure。plan 暴露 `estimated_scored_url_count_per_day`、`estimated_feature_cache_row_count`、总 GiB、`estimated_cache_hit_count_per_day`、`estimated_cache_miss_count_per_day` 和 per-shard row/byte sizing；row shape 只包含 `url_id`、scorer/schema version、digest、apex domain、path/context buckets、graph feature digest 和 refresh bucket，并声明 `raw_url_persisted=false`、`raw_page_text_persisted=false`。`lookup_boundaries` 标明 online lookup 是 `bounded_feature_cache_read_before_topic_scoring`，miss policy 是从 frontier evidence 重算 compact features，activation 仍需 manual scorer review。limitations 包含 `capacity_plan_only`、`not_runtime_feature_store`、`not_online_training_job`、`not_model_registry`、`not_automatic_scorer_activation`、`not_frontier_claim`、`not_crawler_execution`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`；因此它只是 scorer lookup sizing diagnostic，不创建 runtime feature store、不 claim URL、不执行 crawler、不训练或激活 scorer。

`GET /api/topic-review/scorer-refresh-backlog-plan` 不新增表；它由 `TopicLearningService.topic_scorer_refresh_backlog_plan()` 输出 `vespa-river-inspired-topic-scorer-refresh-backlog-plan-v1`，用于按 `expected_frontier_url_count`、`stale_score_fraction`、`refresh_capacity_per_day`、`target_refresh_days`、`average_refresh_marker_bytes` 和 `shard_count` 估算 scorer 或 feature schema 变更后需要重算 topic score / feature-cache generation marker 的 stale backlog。plan 暴露 `estimated_stale_score_row_count`、`target_refresh_capacity_count`、`estimated_refresh_days_required`、`estimated_backlog_over_target_count`、`refresh_pressure` 和 per-shard stale marker sizing；marker shape 只保留 refresh generation、`url_id`、scorer/schema version、priority bucket、stale reason、last scored day bucket 和 retry count bucket，并声明 `raw_url_persisted=false`、`raw_page_text_persisted=false`。`refresh_boundaries` 标明 enqueue policy 是 manual scorer activation 后的 deterministic URL-id bucket，work source 是 `frontier_score_metadata_without_raw_url_scan`，未来 worker claim boundary 必须是 `future_refresh_worker_must_use_frontier_lease_or_queue_claim`。limitations 包含 `capacity_plan_only`、`not_runtime_refresh_queue`、`not_refresh_worker`、`not_frontier_claim`、`not_crawler_execution`、`not_online_training_job`、`not_automatic_scorer_activation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`；因此它只是 refresh backlog sizing diagnostic，不创建 refresh queue、不 claim URL、不执行 crawler、不训练或激活 scorer。

`GET /api/topic-review/active-learning-sample-plan` 不新增表；它由 `TopicLearningService.topic_active_learning_sample_plan()` 输出 `river-vowpal-inspired-topic-active-learning-sample-plan-v1`，用于按 `expected_frontier_url_count`、`uncertain_candidate_rate`、`novelty_candidate_rate`、`target_review_sample_rate`、`average_candidate_row_bytes` 和 `shard_count` 估算主动学习 review candidates 的 compact queue / sample 容量。candidate row shape 只保留 `url_id`、`topic_bucket`、`scorer_version`、`sample_reason`、topic/uncertainty/novelty/priority score 和低基数 routing fields，并声明 `raw_url_persisted=false`、`raw_page_text_persisted=false`。sampling policy 是 `deterministic_url_id_bucket_plus_score_priority`，dedupe key 是 `url_id_plus_scorer_version_plus_sample_reason`，label sink 仍是 `topic_page_labels`。limitations 包含 `capacity_plan_only`、`not_runtime_sampler`、`not_review_queue_table`、`not_labeling_job`、`not_online_training_job`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`；因此它是 active-learning sample sizing diagnostic，不创建 review queue、不发标注任务、不训练模型或激活 scorer。

`GET /api/topic-review/active-learning-retention-plan` 不新增表；它由 `TopicLearningService.topic_active_learning_retention_plan()` 输出 `river-label-studio-inspired-topic-active-learning-retention-plan-v1`，用于按 `expected_candidate_count_per_day`、`hot_retention_days`、`cold_retention_days`、`average_candidate_row_bytes`、`review_completion_rate` 和 `shard_count` 估算主动学习候选的 hot review window 与 cold compact evidence retention。plan 暴露 `estimated_hot_candidate_row_count`、`estimated_reviewed_candidate_row_count`、`estimated_expired_candidate_row_count`、`estimated_hot_candidate_bytes`、`estimated_cold_evidence_row_count`、`estimated_cold_evidence_bytes` 和 per-shard hot row sizing。`retention_boundaries` 声明 hot window 只保存 reviewable candidates，cold window 只保存 compact label evidence / sampling statistics，过期策略为 `candidate_day_bucket_ttl_after_hot_retention`，dedupe key 为 `url_id_plus_scorer_version_plus_sample_reason_plus_candidate_day`，label sink 仍是 `topic_page_labels`。limitations 包含 `capacity_plan_only`、`not_runtime_review_queue`、`not_labeling_job`、`not_candidate_delete_job`、`not_online_training_job`、`not_automatic_scorer_activation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`；因此它只约束 review queue retention 形状，不创建 runtime queue、删除 job、标注任务、训练或 scorer activation。

`GET /api/topic-review/active-learning-aging-pressure-plan` 不新增表；它由 `TopicLearningService.topic_active_learning_aging_pressure_plan()` 输出 `river-label-studio-inspired-topic-active-learning-aging-pressure-plan-v1`，用于按 `expected_candidate_count_per_day`、`review_capacity_per_day`、`hot_retention_days`、`target_backlog_days`、`average_candidate_row_bytes` 和 `shard_count` 估算主动学习候选从 inflow 到人工 review capacity 的 aging pressure。plan 暴露 `estimated_hot_candidate_inflow_count`、`estimated_review_capacity_count`、`estimated_unreviewed_aging_count`、`target_hot_backlog_count`、`estimated_backlog_over_target_count`、`recommended_candidate_acceptance_rate`、`pressure_status` 和 per-shard aging sizing。`control_boundaries` 声明 inflow gate 是 `deterministic_candidate_acceptance_rate_before_label_task_creation`，aging metric 是 `unreviewed_candidates_reaching_hot_retention_boundary`，target backlog 是 `review_capacity_per_day_times_target_backlog_days`，dedupe key 与 label sink 仍复用 active-learning candidate / `topic_page_labels` 边界。limitations 包含 `capacity_plan_only`、`not_runtime_sampler`、`not_runtime_review_queue`、`not_labeling_job`、`not_candidate_delete_job`、`not_online_training_job`、`not_automatic_scorer_activation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`；因此它只是 review pressure / throttling sizing 诊断，不创建 sampler、runtime queue、标注任务、删除 job、训练或 scorer activation。

`GET /api/topic-review/frontier-shard-capacity-plan` 不新增表；它由 `TopicLearningService.frontier_shard_capacity_plan()` 输出 `ubicrawler-rendezvous-cassandra-inspired-frontier-shard-capacity-plan-v1`，用于按 `expected_frontier_url_count`、`ready_queue_fraction`、`average_ready_row_bytes`、`shard_count`、`worker_count` 和 `target_rows_per_worker` 估算 topic frontier ready queue 的 compact shard sizing 与 worker pressure。plan 暴露 `estimated_ready_queue_row_count`、总 GiB、`sharding.estimated_rows_per_shard`、`sharding.estimated_mibibytes_per_shard`、`worker_assignment.estimated_ready_rows_per_worker`、`worker_assignment.worker_pressure` 和 `ready_row_shape`。ready row shape 只保留 `shard_id`、priority bucket、next-eligible bucket、`url_id`、`url_digest64`、`apex_domain_id`、topic score bucket、crawl status 和 lease generation，并声明 `raw_url_persisted=false`、`raw_page_text_persisted=false`。limitations 包含 `capacity_plan_only`、`not_runtime_queue_scan`、`not_worker_rebalance_operation`、`not_frontier_claim`、`not_crawler_execution`、`not_queue_table_creation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`；因此它是 shard / worker sizing diagnostic，不创建新 queue table、不扫描 live queue、不 claim 或执行 crawler。

`GET /api/frontier/topic-calibration-drift-profile` 不新增表；它从最近 `topic_page_labels` join `topic_frontier_states` 派生 compact monitoring profile。响应 `profile=evidently-river-inspired-topic-calibration-drift-profile-v1`，包含 input/profiled/unprofiled label counts、positive/negative counts、label counts、scorer version counts、score bucket label distribution、50 分 topic threshold 下的 confusion/precision/recall/false-positive-rate、recent-half vs older-half drift delta 和 `drift_flags`。limitations 包含 `compact_profile_only`、`recent_labels_only`、`not_full_feature_store`、`not_time_based_backtest` 和 `raw_urls_not_returned`；它不是 raw label export，也不自动激活 scorer。

`GET /api/topic-review/scorer-maintenance-profile` 同样不新增表；它由 `TopicLearningService.topic_scorer_maintenance_profile()` 从最近 `topic_page_labels` + `topic_frontier_states` 与当前 active `topic_scorer_versions` 派生 `evidently-river-inspired-topic-scorer-maintenance-profile-v1`。响应包含 active scorer age、profiled labels since active scorer、scorer version counts、50 分阈值 calibration、recent-half drift flags 和 `recommended_action`；漂移信号足够且 active scorer 后已有足够可 profile 新 label 时建议 `create_learning_run_manual_review`，且 `auto_activate=false`。limitations 包含 `compact_profile_only`、`recent_labels_only`、`not_full_feature_store`、`not_time_based_backtest`、`not_online_ab_test`、`raw_urls_not_returned`、`does_not_create_learning_run` 和 `does_not_auto_activate_scorer`；因此它是只读维护建议，不写入 `topic_learning_runs`、`topic_scorer_versions` 或 `frontier_learning_events`。

### `frontier_learning_events`

迁移 0027 新增。该表保存自动学习、人工审查、再次审查、参数变更和评分版本变化的追加式证据。

该表记录：

- `event_type`
- `source`
- `reviewed`
- `reviewed_at`
- `reviewer`
- `review_status`
- `review_note`
- `url_id`
- `topic_frontier_state_id`
- `frontier_attempt_id`
- `crawl_job_id`
- `host_budget_state_id`
- `scorer_version`
- `policy_version`
- `effective_at`
- `supersedes_event_id`
- `relates_to_event_id`
- `before_json`
- `after_json`
- `evidence_json`

自动 frontier attempt success/failure、topic training snapshot、scorer candidate/activation、branch yield recompute、人工 scorer activation、frontier strategy candidate creation 和人工 frontier strategy activation 都通过该事件账本保留可复审证据。frontier strategy candidate creation 的事件类型为 `frontier_strategy_candidate_created`，默认 `reviewed=false` 和 `review_status=pending`；人工 frontier strategy activation 的事件类型为 `frontier_strategy_manually_activated`，并写入 `reviewed=true`、`reviewer` 和 `policy_version`。

### `topic_link_observations`

链接发现和 topic scorer 的逐次观察证据表。它保留原始可读 URL、anchor/context、DOM region 和 score breakdown，供人工复审、训练样本导出和模型解释使用，不作为大规模 graph lookup 的主路径。

该表记录：

- `source_url_id`
- `target_url_id`
- `source_url`
- `target_url`
- `anchor_text`
- `surrounding_text`
- `dom_region`
- `score_json`
- `created_at`

### `topic_link_edges`

迁移 0031 新增。该表是 `topic_link_observations` 的紧凑 graph-ready aggregate：当 observation 同时具备 `source_url_id` 和 `target_url_id` 时，`record_topic_link_observation()` 会按 `(source_url_id, target_url_id)` upsert 一条 `source_url_id -> target_url_id` edge summary，累加 `observation_count` 并保留最近/最高 topic score。它让后续 graph analytics、hub discovery 或重复链接统计可以先走 URL integer id，而不是扫描可读 URL 字符串或 JSON 审计字段。

该表记录：

- `source_url_id`
- `target_url_id`
- `observation_count`
- `first_observed_at`
- `last_observed_at`
- `last_topic_score`
- `max_topic_score`
- `last_scorer_version`

`topic_link_edges` 通过 `uq_topic_link_edges_source_target` 保证同一 source/target URL id 只有一个聚合行，并提供 `ix_topic_link_edges_source`、`ix_topic_link_edges_target` 和 `ix_topic_link_edges_target_score` 支持 source fan-out、target fan-in 与 target score lookup。`webarchiver.graph.topic_link_edges.build_topic_link_arc_stream()` 和 `GET /api/topic-review/topic-link-arc-stream` 可把该 aggregate 作为 bounded compact arc stream 导出，只包含 URL integer ids、计数、topic score 摘要、scorer version 和 cursor，不包含可读 URL、anchor 或 surrounding text；默认上限 1000，硬上限 10000，并用 `(source_url_id, target_url_id)` keyset cursor 翻页；API 请求如果提供 cursor，必须同时提供 `after_source_url_id` 和 `after_target_url_id`。它不是完整 WebGraph/BVGraph 式压缩 hyperlink graph store、random-access offset index，也不是 live frontier queue；原始 anchor/context 仍以 `topic_link_observations` 作为审计事实保存。

replay 现在新增迁移 0036 `replay_urlkey_capture_index`，把 pywb / OutbackCDX 风格的 URL-key + timestamp lookup 从临时 capture 表扫描推进为最小持久索引。该表记录 `urlkey_hash_prefix`、`urlkey`、`timestamp`、`capture_datetime`、`capture_kind`、`capture_id`、可选 `url_id`、`http_status`、`mime` 和 `digest`，通过 `uq_replay_urlkey_capture_index_capture` 保证同一 capture 只有一个索引行，并用 `ix_replay_urlkey_capture_index_lookup(urlkey_hash_prefix, urlkey, timestamp, capture_kind, capture_id)` 支持 URL+时间查询。`ArchiveService.capture_url()`、`ArchiveService.capture_url_with_script()` 和 frontier 成功 attempt 会调用同一 upsert helper；helper 在旧迁移环境中遇到数据库层错误会软失败，不让 replay 索引阻塞 capture 提交。`GET /api/replay/timemap`、`GET /api/replay/timegate`、`GET /api/replay/timegate-preview`、`GET /api/replay/lookup-profile` 和 `GET /api/replay/temporal-coverage-profile` 会优先使用该持久索引，索引无命中时回退当前 capture 表扫描，并用 `index_source` 标明 `persisted_urlkey_index` 或 `capture_table_scan`。

`GET /api/replay/timemap?url=...&limit=1000&cursor=...` 不新增表；它把 TimeMap 响应改为 bounded keyset page。`limit` 默认 1000、硬上限 5000，非法值返回 `limit must be between 1 and 5000`；`cursor` 必须是 `timestamp:capture_kind:capture_id`，例如 `20260511090000:get:7`，与 `ix_replay_urlkey_capture_index_lookup` 的 `timestamp, capture_kind, capture_id` 顺序一致。JSON `page` 包含 `limit`、`returned_count`、`has_more`、`next_cursor`、`index_source`、`cursor`、`raw_url_persisted=false`、`payload_bytes_returned=false` 和 limitations：`bounded_timemap_page`、`cursor_uses_urlkey_timestamp_capture_id`、`not_full_timemap_when_has_more`、`not_global_cdx_server`、`not_access_control_decision`、`raw_url_not_returned`、`payload_bytes_not_returned`。`index_source` 为 `replay_urlkey_capture_index` 或 `capture_table_scan_fallback`；fallback 只做 bounded current lookup，真正可扩展路径是持久 URL-key index。link-format、CDXJ 和 NDJSON 也复用 bounded page，但暂不返回 page metadata。

`GET /api/replay/cdxj-lookup-key` 仍只输出 URL-time lookup key 诊断，limitations 包含 `diagnostic_lookup_key_only` 和 `not_runtime_lookup`，不是查询执行或访问控制。`GET /api/replay/lookup-profile` 返回 `openwayback-outbackcdx-inspired-replay-lookup-profile-v1`，包含 urlkey、requested timestamp、capture counts、datetime range、nearest/latest memento 和 compact lookup key，但不返回 raw URL、artifact path、WARC byte locator 或 payload bytes；持久索引命中时 limitations 包含 `persisted_urlkey_index_metadata_only`，fallback 时包含 `capture_table_scan_fallback`。`GET /api/replay/timegate-preview` 返回 `memento-pywb-openwayback-inspired-replay-timegate-preview-v1`，只读展示 TimeGate nearest_datetime 选择结果，包含 `selected_memento`、`selection_policy`、`redirect_status_if_executed` 和 `execution_policy`；limitations 包含 `read_only_timegate_preview`、`not_redirect_response`、`raw_url_not_returned` 和 `payload_bytes_not_returned`，因此不会 redirect、不会执行 replay，也不会返回 payload bytes。`GET /api/replay/{capture_kind}/{capture_id}/readiness-profile` 不新增表；它从 `build_capture_export_package()` 和 URI-M headers 生成 `replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1`，汇总 capture id、original URL hash prefix、Memento header readiness、replay QA status/failure count、rewrite mode counts、dependency checked/archived/missing counts、WARC/WACZ status 和 WACZ component status counts。limitations 包含 `compact_profile_only`、`single_capture_only`、`not_full_browser_replay`、`not_full_wacz_schema_validation`、`not_access_control_decision`、`raw_url_not_returned`、`artifact_paths_not_returned` 和 `payload_bytes_not_returned`，因此该 profile 是单 capture replay readiness 证据，不是完整 browser replay runtime、WACZ schema validator、access-control decision 或 artifact locator API。`GET /api/replay/urlkey-index-plan` 会输出 `pywb-outbackcdx-inspired-replay-urlkey-index-plan-v1`，估算十亿 URL / 千亿 capture 下持久 urlkey/timestamp capture lookup index 和 future latest-pointer index 的容量、key shape 与 CDXJ-style record fields；key shape 的 canonicalization 来源是 `scheduler.url_identity.surt_canonical_key`，该 runtime SURT lookup key 会把 IDN host 转成 punycode、保留非默认端口、排序 query、移除常见 tracking/session 参数，并且不替换内部 `canonical_frontier_key()` frontier identity。limitations 包含 `minimal_persisted_index_exists`、`not_latest_pointer_index`、`not_global_cdx_server`、`not_warc_record_locator_source_of_truth` 和 `surt_lookup_key_runtime`，因此当前 schema 仍不是完整 CDX server、latest-pointer store 或 WARC locator 真相源。

search 目前的持久事实仍是可重建的 `capture_search_documents`，完整 payload 真相来自 capture artifacts 或 derived corpus。`GET /api/search/index-capacity-plan` 会输出 `lucene-tantivy-inspired-search-inverted-index-plan-v1`，估算 future inverted index 的 postings、term dictionary、bounded stored preview、doc values / fast fields 和 shard sizing；limitations 包含 `not_runtime_search_backend`、`not_lucene_index_writer`、`not_full_bm25_statistics`、`not_index_side_aggregation` 和 `not_raw_artifact_store`，因此当前 schema 还没有新增 Lucene/Tantivy/OpenSearch runtime index，也不把搜索表变成第二份 raw artifact store。`GET /api/search/segment-merge-plan` 同样不新增表；它输出 `lucene-tantivy-inspired-search-segment-merge-plan-v1`，用 `immutable_segments_with_background_merges` 估算 flush segment、target segment、merge levels、segment fanout 和 per-shard merge pressure，并保留 `not_tantivy_index_writer` 与 `not_merge_scheduler` limitations，避免把 schema diagnostic 误报成 runtime segment merge scheduler。`GET /api/search/query-fanout-plan` 也不新增表；它输出 `lucene-tantivy-inspired-search-query-fanout-plan-v1`，用 `scatter_gather_shard_top_k_merge` 估算 searched shard fraction、coordinator candidate count、top-k heap MiB 和 postings examined，并记录 `not_distributed_query_executor`、`not_payload_fetch_plan` 和 `topic_or_time_partition_can_reduce_fanout` 边界，避免把 capacity diagnostic 误报成 distributed search executor。`GET /api/search/routing-partition-plan` 也不新增表；它输出 `vespa-opensearch-inspired-search-routing-partition-plan-v1`，用 `metadata_partition_pruning_before_scatter_gather` 估算 topic/time/language partition filter 能把 baseline shards 降到多少 selected shards，并暴露 `partition_filters`、`routing_keys`、`estimated_shard_reduction_fraction` 和 limitations `not_cluster_routing_table`、`not_distributed_query_executor`、`not_payload_fetch_plan`、`raw_urls_not_returned`，避免把 routing capacity diagnostic 误报成 Vespa/OpenSearch cluster routing table 或 runtime query executor。

### `frontier_strategy_versions`

迁移 0029 新增。该表把 frontier strategy 从代码里的裸 descriptor 提升为数据库一等对象，用于记录可激活、可审计、可比较的调度策略版本。

该表记录：

- `name`
- `version`
- `status`
- `descriptor_json`
- `activated_at`
- `created_by_event_id`
- `metadata_json`

`descriptor_json` 当前承载 ranking factors、pacing policy、focused-crawl focus policy、refetch policy、robots policy、rendering policy 和 evaluation policy。`FrontierRunner.run_next()` 会优先读取 active `single-topic-best-first` strategy；没有 active row 或 active row 的 `descriptor_json` 未通过当前校验时，回退到代码内置 `single-topic-best-first-v1`。active row 无效时，`GET /api/frontier/next-decision` 和 `frontier_decision_audits.decision_json.strategy` 会附加 `strategy.runtime_resolution`，用 `invalid_active_descriptor`、被忽略的 version id/version、fallback version 和 `validation_error` 说明为什么 live ordering 使用默认策略；`crawl_jobs.policy_snapshot_json` 仍只保存最终生效策略。active strategy 的 `ranking_factors` 会被 `FrontierRunner.project_frontier()` 用于 live ordering：先按 domain eligibility / suppression 硬门槛分组，再按策略因子逐项降序排序，最后用 URL ID 稳定打平；因此人工 activation 会改变后续 `next-decision` / `run-next` 的候选顺序，不只是影响 audit 或 scorecard。`GET /api/frontier/strategy-versions` 返回可审查的 strategy version 列表，并为每行附加 `descriptor_validation`，用 `valid` / `invalid` 和 `validation_error` 标明存量 descriptor 是否仍符合当前 runner 校验；`POST /api/frontier/strategy-versions` 会创建 `candidate` strategy version，并追加未复审的 `frontier_strategy_candidate_created` learning event；`POST /api/frontier/strategy-versions/{strategy_version_id}/activate` 会在 mutation 前重新校验 descriptor，并且 activation 会先运行同一套 scorecard gate；如果 scorecard 输出 `activation_blockers` 或 `eligible_for_activation=false`，接口会返回 `400`，detail 包含 `frontier strategy activation blocked: ...`，且不会切换同名 active strategy；通过 gate 后才会切换同名 active strategy，并追加 reviewed `frontier_strategy_manually_activated` learning event；`POST /api/frontier/strategy-scorecard` 会按 `evaluation_policy` 汇总最近 `frontier_attempts`，输出 counts、metric values、从 attempt `result_json.discovered_count` 派生的 `discovery_hit_rate` 和 `mean_discovered_url_count`、从 attempt `result_json.saved_information_summary` 派生的 `saved_information_hit_rate`、`mean_saved_record_count`、`mean_structured_field_count`、`saved_identity_evidence_hit_rate` 和 `mean_saved_identity_digest_count`、从 `capture_search_documents` 派生的 `search_index_hit_rate` 和 `mean_search_index_document_count`、yield evidence coverage counts（`discovery_evidence_attempts`、`saved_information_summary_attempts`、`search_index_matchable_attempts`）、`shadow_replay`、`candidate_snapshot_replay`、`activation_blockers` 和 `eligible_for_activation`，用于在人工 activation 前先查看 historical outcome aggregation、discovery-yield metrics、saved-information yield metrics、search-index yield metrics、证据覆盖度和 bounded candidate snapshot comparison；`saved_information_summary.record_identity_evidence.profile=airbyte-singer-inspired-saved-record-identity-v1` 只提供 bounded hash evidence，不保存 raw record value，不建立 entity store，也不是 deduplication decision；`candidate_snapshot_replay.skipped_reasons` 统计缺失、空快照、`no_selectable_candidate_snapshot_items`、`missing_selected_url` 或 `non_fetchable_selected_url` 等跳过原因，`missing_selected_url` 表示 decision audit 没有非空白 live selected URL，`non_fetchable_selected_url` 表示 live selected URL 不是带 host 的绝对 HTTP(S) URL，或是非法端口这类 malformed HTTP(S) URL；这两类 audit 都不能证明 baseline replay 复现了真实 live decision；`no_selectable_candidate_snapshot_items` 表示 snapshot 没有带 URL、未 blocked 且未 suppressed 的候选，不能识别可比较的 top candidate；`candidate_snapshot_replay.truncated_snapshots` 统计有界快照被截断次数。如果 candidate strategy 调整了 `ranking_factors` 但 `candidate_snapshot_replay.status` 不是 `available`，`activation_blockers` 会包含 `candidate_snapshot_replay_evidence_missing`；如果 replay 可用但包含截断快照，`activation_blockers` 会包含 `candidate_snapshot_replay_truncated`，避免没有完整有界候选证据时直接激活会改变 live ordering 的策略。当前 creation 和 activation 只允许 runner 已支持的 `single-topic-best-first`，其他 strategy name 会返回 `unsupported frontier strategy name`，避免治理面出现 run-next 不会消费的策略行。creation 和 activation 同时校验 `descriptor_json`：`ranking_factors` 必须来自 runner 已知排序因子集合且不可重复，`pacing_policy` 只能包含内置 pacing key，非 threshold 的毫秒/秒值必须是非负整数；`focus_policy` 当前只接受 `soft-focus` + `score` 或 `hard-focus` + `discard`，用于先把 ACHE 式低相关页面外链处理策略记录到 policy snapshot / decision audit；`robots_policy` 当前接受非空 `source` 和布尔 politeness hint，允许关闭 crawl-delay / request-rate hint，但 `respect_allow_disallow` 必须为 true；`rendering_policy` 当前接受非空 `source`，`browser_capture_mode` 只能是 `conditional` / `always` / `never`，`browser_engine` 只能是 `playwright`，`archive_proxy` 只能是 `not_configured` / `warcprox`；`evaluation_policy` 当前接受非空 `source` / `baseline_strategy_version`、`shadow-replay` 或 `offline-scorecard` comparison mode、正整数 `lookback_attempts` / `minimum_labeled_outcomes`、已知 metric 列表和布尔 `auto_activation`，默认 `auto_activation=false`，用于先记录 historical frontier attempt replay / offline scorecard 边界；已知 metric 包含 `topic_hit_rate`、`capture_success_rate`、`mean_selected_priority`、`host_budget_block_rate`、`duplicate_suppression_rate`、`discovery_hit_rate`、`mean_discovered_url_count`、`saved_information_hit_rate`、`mean_saved_record_count`、`mean_structured_field_count`、`saved_identity_evidence_hit_rate`、`mean_saved_identity_digest_count`、`search_index_hit_rate` 和 `mean_search_index_document_count`；不合格的版本会返回 `invalid frontier strategy descriptor` 或 `frontier strategy activation blocked`，且不会创建 candidate 或切换 active row。

changed-ranking candidate 的 `candidate_snapshot_replay.status=available` 仍不代表 replay 证据完整或可信：只要 `skipped_decisions > 0`，activation gate 会把 `candidate_snapshot_replay_incomplete` 加入 `activation_blockers`，与 `candidate_snapshot_replay_truncated` 一样阻止切换 active row；如果 baseline bounded replay 无法复现原始 live selected URL，activation gate 会把 `candidate_snapshot_replay_baseline_mismatch` 加入 `activation_blockers`，避免用无法解释原始决策的 replay 证据激活会改变 live ordering 的 ranking factors。

当前 replay baseline 只支持内置 `single-topic-best-first-v1`。如果 `evaluation_policy.baseline_strategy_version` 不是该版本，`shadow_replay` 和 `candidate_snapshot_replay` 会返回 `status=not_applicable`、`reason=unsupported_baseline_strategy_version`，并带上 `supported_baseline_strategy_version=single-topic-best-first-v1`；changed-ranking activation gate 会返回 `candidate_snapshot_replay_unsupported_baseline`，避免把默认 baseline 排序的 replay 结果误报成其他 baseline version 的比较。

如果 `evaluation_policy.comparison_mode=offline-scorecard`，scorecard 仍输出 historical outcome metrics，但 `shadow_replay` 和 `candidate_snapshot_replay` 会返回 `status=not_applicable`、`reason=comparison_mode_not_shadow_replay`；changed-ranking activation gate 会返回 `candidate_snapshot_replay_comparison_mode_not_shadow_replay`，避免把 offline scorecard 指标误当成可激活 changed-ranking live ordering 的 replay evidence。

`candidate_snapshot_replay.total_decisions` 是本次 scorecard 查询到的 run-next decision audit 数量，`candidate_snapshot_replay.replay_coverage_rate` 是 `evaluated_decisions / total_decisions` 的四位小数比例，`candidate_snapshot_replay.skipped_decision_rate` 是 `skipped_decisions / total_decisions` 的四位小数比例，用于和 `skipped_reasons`、`truncated_snapshots` 一起判断 bounded snapshot replay 证据覆盖度。

`candidate_snapshot_replay` 判断 bounded snapshot item 是否可选时，会先要求 `candidate_snapshot.items` 列表中的 entry 都是对象；若列表混入非对象 entry，该 audit 会以 `malformed_candidate_snapshot_items` 进入 skipped replay，避免把部分损坏的 bounded snapshot 当成完整 activation evidence。随后 replay 会把 snapshot item status 去除首尾空白并小写化，且只有 `queued` / `retry` / `revisit` 会被当成可选状态；这避免持久化边缘大小写、空白或 retired / captured 等非 live-selectable 状态把不可选候选误当成可 replay evidence。snapshot item URL 还必须是带 host、可正常解析的绝对 HTTP(S) URL；`mailto:`、`javascript:`、`data:`、fragment-only、相对 URL 或带非法端口的 malformed HTTP(S) URL 不会参与 replay top candidate，避免不可抓取链接改变 activation evidence。布尔值 `eligible_by_domain=false`、历史字符串 `eligible_by_domain="false"`、数值 `eligible_by_domain=0` 或历史字符串 `eligible_by_domain="0"` 会作为 domain hard gate 排除候选，避免旧快照里 status 仍为 queued 的 domain-ineligible item 参与 replay top candidate。空白 `suppression_hint`、布尔值 `suppression_hint=false`、历史字符串 `suppression_hint="false"`、数值 `suppression_hint=0` 或历史字符串 `suppression_hint="0"` 会视为缺失，避免空字符串、空白字符串、false 或 0 把可选候选误判成 suppressed；非空 `next_eligible_at` 会视为暂未释放，布尔值 `next_eligible_at=false`、历史字符串 `next_eligible_at="false"`、数值 `next_eligible_at=0` 或历史字符串 `next_eligible_at="0"` 会视为缺失，避免等待中的候选被误当成可 replay top candidate，也避免 false / 0 把可选候选误判成等待中。bounded replay 选择 top candidate 时会按 `ranking_factors` 顺序逐项比较，与 live projection ordering 对齐，而不是把所有排序因子先求和再比较；`render_hint` 只把布尔值 `should_render=true` 计为 1，非布尔 `should_render` 都计为 0，避免历史字符串或其他边缘值改变 replay 排序；布尔值数值因子和非整数浮点数值因子都会视为无效数值，避免 JSON `true` / `false` 被当成 1 / 0 或 `1.9` 被截断成 1 后改变 replay 排序；同分时只接受正整数 `frontier_id` 作为稳定打平值，`frontier_id` 无效时回退到正整数 `url_id`，浮点 ID（包括 `1.0`）不会作为正整数 ID 参与打平。

`candidate_snapshot_replay.truncated_snapshots` 会统计任何 `candidate_snapshot.truncated=true` 或历史字符串 `candidate_snapshot.truncated="true"` 的 audit，`candidate_snapshot_replay.truncated_snapshot_rate` 是 `truncated_snapshots / total_decisions` 的四位小数比例；即使同一 audit 因其他原因 skipped，该计数仍会增加，便于 operator 同时看到截断和 replay coverage 两类证据缺口。

`candidate_snapshot_replay` 在比较 baseline / candidate top URL 与原 selected URL 前，会先对 URL 去除首尾空白，再使用 frontier canonical key 比较；大小写主机、fragment、常见 tracking query 和尾部 slash 这类已知等价 URL 不会被误判为 top URL 改变。

`candidate_snapshot_replay.baseline_selected_url_change_rate`、`candidate_snapshot_replay.candidate_selected_url_change_rate`、`candidate_snapshot_replay.changed_decision_rate`、`candidate_snapshot_replay.unchanged_decision_rate` 和 `candidate_snapshot_replay.mean_top_score_delta` 都是已成功 replay 的 bounded snapshots 上的派生指标，用于直接审计 candidate ranking 对 top candidate 和 top score 的影响。

`candidate_snapshot_replay.baseline_selected_url_change_rate`、`candidate_snapshot_replay.candidate_selected_url_change_rate`、`candidate_snapshot_replay.changed_decision_rate` 和 `candidate_snapshot_replay.unchanged_decision_rate` 分别派生自已成功 replay 的 bounded snapshots，用于直接审计 baseline top URL 是否复现原 selected URL、candidate top URL 是否偏离原 selected URL、以及 candidate ranking 是否改变 baseline top candidate。

### 历史说明

迁移 0001 曾创建 `crawl_frontier` 和 `crawl_jobs` 表，迁移 0003 有意删除了它们。当前重新引入的是更窄的 `topic_frontier_states`，只服务单 topic frontier，不恢复旧的通用队列/任务模型。`db/enums.py` 中的旧 `FrontierStatus`、`CrawlJobStatus` 枚举已经移除。

当前 `crawl_jobs` 是迁移 0025 重新设计后的 run control 表；旧 `GET /api/crawl-jobs` 空列表占位 API 仍然已删除，当前 HTTP 控制面是 `/api/frontier/jobs`。

## 浏览器会话与导入

### `browser_sessions`

浏览器扩展记录会话。

### `browser_session_events`

时间窗口采集事件与幂等 client event ID。

### `session_credentials`

加密的会话材料，附带允许域名、过期、撤销和最近使用信息。

## 迁移层完整表清单

### 初始迁移 (0001)

身份与授权：`users`、`workspaces`、`workspace_members`、`plan_limits`、`access_tokens`、`audit_logs`

代码表：`scheme_codes`、`request_method_codes`、`content_type_codes`

域名与 URL：`apex_domains`、`full_domains`、`urls`

脚本与 trial：`crawler_scripts`、`script_trials`

AI 生成审计：`generated_script_runs`（迁移 0011 新增）、`generated_script_run_benchmarks`（迁移 0012 新增）、`generated_script_run_prompts`（迁移 0013 新增）、`generated_script_benchmark_datasets` / `generated_script_benchmark_urls`（迁移 0014 新增）、`sample_summaries_json`（迁移 0016 新增）

Frontier 决策审计：`frontier_decision_audits`（迁移 0018 新增，`decision_json.candidate_snapshot` 保存前 25 个投影候选的有界快照）

Frontier lease 生命周期：`frontier_leases`（迁移 0019 新增）

单 topic frontier 状态：`topic_frontier_states`（迁移 0024 新增）

Topic link evidence：`topic_link_observations`、`topic_link_edges`（迁移 0031 新增紧凑 edge aggregate）

Artifact：`get_artifacts`、`post_artifacts`

Capture：`get_captures`、`post_captures`

会话与导入：`browser_sessions`、`browser_session_events`、`session_credentials`

调度占位：`crawl_jobs`、`crawl_frontier`（已被迁移 0003 删除）

### 后续迁移

0002：`script_routes`（历史 DB-backed route 方向）

0003：删除旧 `crawl_jobs`、`crawl_frontier`

0005：`domain_route_packages`

0006：`route_package_trial_runs`、`route_package_blocked_urls`

0007：将 `domain_route_packages.status='reviewed'` 数据迁移为 `validated`

0008：将 `script_status` 枚举值 `reviewed` 迁移为 `validated`

0009：删除身份/工作区表，清理核心运行表上的 `workspace_id` / `user_id` / reviewer 遗留列

0010：删除历史 `script_routes` 表

0011：新增 `generated_script_runs`，持久化 generated-script AI 流水线的 samples、模型输出、acceptance 和模型 lineage

0012：新增 `generated_script_run_benchmarks`，持久化 generated-script run 的逐 URL benchmark evidence

0013：新增 `generated_script_run_prompts`，持久化 generated-script run 使用的 prompt/schema version evidence

0014：新增 `generated_script_benchmark_datasets` 和 `generated_script_benchmark_urls`，持久化可复用 benchmark URL 集

0015：为 `route_package_trial_runs` 新增 successful / failed URL counts 与 acceptance 状态字段，支撑 route package trial promotion 门禁

0016：为 `generated_script_runs` 新增 `sample_summaries_json`，持久化可选 page-summary 前置阶段的逐 sample 审计证据

0017：新增 `capture_search_documents`，持久化 capture 搜索索引文档

0018：新增 `frontier_decision_audits`，持久化 run-next decision audit

0019：新增 `frontier_leases`，记录同步 run-next lease 生命周期

0024：新增 `topic_frontier_states`，记录当前单 topic frontier 的持久调度状态

0025：新增 `crawl_jobs` 和 `frontier_attempts`，记录 frontier 运行控制和 URL 选择/执行事实

0026：新增 `host_budget_states`，记录 host/domain 预算、并发和冷却状态

0027：新增 `frontier_learning_events`，记录 append-only 学习、自动生效和人工复审事件

0028：新增 `topic_scorer_versions`、`topic_learning_runs` 和 `branch_yield_metrics`，记录 topic scorer 版本、学习运行和 branch yield 聚合

0029：新增 `frontier_strategy_versions`，记录 frontier strategy 版本、descriptor 和激活状态

0030：为 `topic_frontier_states.duplicate_cluster_key` 新增紧凑 canonical duplicate cluster 索引

0031：新增 `topic_link_edges`，记录基于 URL integer id 的 source -> target topic link 聚合

0032：为 `topic_frontier_states` 新增 `next_eligible_at` 与 `ix_topic_frontier_states_status_next_eligible_priority`，支持紧凑 ready-row scan

0033：新增 `frontier_ready_queue`，把 projected frontier item materialize 为 `shard_id + ready_bucket + ready_at + priority_desc + url_id` 热队列行；`GET /api/frontier/ready-queue/claim-preview` 按同一 hot-key order 做 bounded preview，使用 `limit + 1` 判断是否还有后续行，只返回前 `limit` 行，并输出 `preview_limit`、`preview_count`、`preview_truncated` 和 limitation `bounded_preview`；`GET /api/frontier/ready-queue/claim-pressure-profile` 做同一 claim order 的 read-only pressure sample，返回 `solid-queue-pgmq-inspired-frontier-ready-queue-claim-pressure-profile-v1`、`claimability_counts`、`reason_counts`、`single_row_dequeue_readiness` 和 limitation `read_only_pressure_profile`，用于判断单行 dequeue 是否会被 top stale / blocked candidate 卡住；`POST /api/frontier/ready-queue/reconcile` / `reconcile_frontier_ready_queue()` 对 claimable hot rows 做 bounded stale-row reconciliation，返回 `kafka-inspired-frontier-ready-queue-reconciliation-v1`、`mutated_row_count` 和 `stale_reason_counts`，但保留 `not_full_queue_reconciliation` 与 `not_queue_delete` 边界；ready-queue claim response 返回 lease token / expiry 供 worker renewal 或 result commit 使用，但 token 仍只保存在 `frontier_leases`，不复制到 hot row；单行 claim 和 ready-queue run-next result 会写入 `claim_locking_evidence.profile=postgres-skip-locked-ready-queue-claim-locking-v1`，记录 claim row lock 使用 `FOR UPDATE SKIP LOCKED`；claim-next 会把 bounded scan 得到的 locked candidate row 交给共享 locked candidate helper，响应 limitations 包含 `locked_candidate_claim` 和 `not_single_sql_dequeue_update`，仍保留 `not_exactly_once_commit` 边界；claim helper 会在创建 lease / attempt 前重新读取当前 URL/domain/frontier state，若 hot row 已因 domain policy、suppression、terminal state、future `next_eligible_at` 或 URL 删除而陈旧，会拒绝 claim 并写入 `row_key_json.claim_rejected`，避免旧 ready row 在十亿级热队列中继续制造无效抓取；`POST /api/frontier/ready-queue/{ready_queue_id}/run-next` 已能从单个 ready row 执行非 trial 成功、异常失败、trial execution failure、trial quota blocked、`TrialCapturedResult` 与 `ScriptExecutionResult(is_trial=True)` 路径，其中 trial execution failure 会完成为 `trial_failed` 且不增加 public URL/domain failure；默认 `run_next()` 现在是 ready-queue-first，先 claim/execute `frontier_ready_queue`，后台维护开启时会周期性 bounded sync 补热 hot queue，空队列请求路径仍会 bounded sync 后重试，最后才进入 runtime projection fallback

0034：新增 `frontier_worker_leases`，按 Kubernetes Lease API 思路保存 shard-level worker holder generation、renewed/expires time、transition count 和 compact lease evidence；它用于 worker/shard liveness，不替代 per-attempt `frontier_leases`。ready queue claim / claim-next / ready-row run-next / 默认 run-next 可选提交 `worker_id` + `worker_lease_generation` 并写入 `worker_claim_evidence.profile=kubernetes-inspired-ready-queue-worker-claim-v1`；worker-bound claim-next 会先按 worker active lease 拥有的 shard 缩小 ready row scan，并返回 `worker_shard_filter_evidence.profile=kubernetes-inspired-ready-queue-worker-shard-filter-v1`；`FrontierRunner.frontier_worker_tick()` / `POST /api/frontier/worker-tick` 会先续约 active/unexpired worker lease，再执行一次同 shard worker-bound ready queue run-next；过期 generation 返回 `worker_lease_not_active`，不能被 tick 续活；worker-bound run-next 不会回退到 runtime projection fallback；`FrontierRunner(require_ready_queue_worker_lease=True)` 会启用 ready queue worker lease policy 并强制提交 worker lease 字段，默认运行时仍兼容未提交 worker evidence 的 claim

0035：新增 `frontier_result_commits`，作为 terminal result commit 的 unique `commit_key` ledger。`uq_frontier_result_commits_commit_key` 防重复 commit key，`ix_frontier_result_commits_lease_attempt_url_status` 支持按 lease / attempt / URL / commit status 查询；稳定主键的 PostgreSQL terminal attempt 和 stale-reclaimed selected attempt 会通过 `INSERT ... ON CONFLICT DO NOTHING RETURNING id` 写入 compact ledger row，重复 key 会复用已有 row。该原子 insert 避免 duplicate commit key 并发冲突回滚 terminal attempt，但仍不是完整 exactly-once worker side-effect commit。

0044：为 `frontier_ready_queue` 新增 `topic_score_bucket`、`branch_yield_score` 和 `ix_frontier_ready_queue_topic_claim_ordering`，让 shard-local ready queue claim order 在 `ready_bucket` 之后优先考虑 topic score 与 branch-yield evidence。

0045：新增 `ix_frontier_ready_queue_global_topic_claim_ordering`，支撑无 shard filter 的 `global_ready_bucket_topic_order`；`GET /api/frontier/ready-queue/claim-preview` 与 `POST /api/frontier/ready-queue/claim-next` 会返回 `claim_order_policy.profile=cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1`，区分 `single_shard_hot_key_order` 与 `global_ready_bucket_topic_order`，并用 `shard_id_tie_breaker_only_to_avoid_low_shard_bias` 表达全局 claim 不再把低 shard id 排在 topic / ready-time evidence 前。

### ORM 映射现状

| 迁移中的表 | ORM 映射 | 说明 |
|-----------|---------|------|
| `users` | 否 | 已删除 |
| `workspaces` | 否 | 已删除 |
| `workspace_members` | 否 | 已删除 |
| `plan_limits` | 否 | 已删除 |
| `access_tokens` | 否 | 已删除 |
| `audit_logs` | 否 | 已删除 |
| `scheme_codes` | 是 | |
| `request_method_codes` | 是 | |
| `content_type_codes` | 是 | |
| `apex_domains` | 是 | |
| `full_domains` | 是 | |
| `urls` | 是 | |
| `crawler_scripts` | 是 | |
| `script_trials` | 是 | |
| `generated_script_runs` | 是 | |
| `generated_script_run_benchmarks` | 是 | |
| `generated_script_run_prompts` | 是 | |
| `generated_script_benchmark_datasets` | 是 | |
| `generated_script_benchmark_urls` | 是 | |
| `capture_search_documents` | 是 | |
| `frontier_decision_audits` | 是 | |
| `frontier_leases` | 是 | |
| `topic_frontier_states` | 是 | 单 topic frontier 的持久调度状态表 |
| `crawl_jobs` | 是 | Frontier run control / crawl job 生命周期 |
| `frontier_attempts` | 是 | URL 选择、执行和反馈事实 |
| `frontier_result_commits` | 是 | unique `commit_key` result commit ledger；PostgreSQL terminal path 使用 `ON CONFLICT DO NOTHING`，仍不是完整 exactly-once worker side-effect commit |
| `host_budget_states` | 是 | host/domain 预算、并发和冷却状态 |
| `frontier_learning_events` | 是 | append-only 学习与复审事件账本 |
| `frontier_strategy_versions` | 是 | frontier strategy 版本状态 |
| `frontier_ready_queue` | 是 | compact hot queue ready rows；claim response 返回 lease token / expiry；claim-preview / claim-pressure-profile / claim-next 返回 `claim_order_policy`，并由 `ix_frontier_ready_queue_topic_claim_ordering` 与 `ix_frontier_ready_queue_global_topic_claim_ordering` 分别支持 shard-local 与 global topic-aware claim order；claim-pressure-profile 返回 `single_row_dequeue_readiness` 但不加 row lock、不 mutate queue；`POST /api/frontier/ready-queue/reconcile` 可 bounded 标记 stale hot rows但不做 full queue delete；默认 `run_next()` 已 ready-queue-first，后台维护可周期性 bounded sync 补热，并在无可 claim row时用请求路径 bounded sync + runtime projection fallback 保持兼容 |
| `frontier_worker_leases` | 是 | worker/shard runtime lease holder generation；`ix_frontier_worker_leases_worker_generation_status_expires` 支持 worker-bound claim-next owned shard lookup |
| `topic_scorer_versions` | 是 | topic scorer 版本状态 |
| `topic_learning_runs` | 是 | topic learning run 快照与评估 |
| `branch_yield_metrics` | 是 | branch/source/host/path yield 聚合 |
| `topic_link_observations` | 是 | topic link observation 审计证据 |
| `topic_link_edges` | 是 | URL id source -> target 的紧凑链接聚合 |
| `get_artifacts` | 是 | |
| `post_artifacts` | 是 | |
| `get_captures` | 是 | |
| `post_captures` | 是 | |
| `browser_sessions` | 是 | |
| `browser_session_events` | 是 | |
| `session_credentials` | 是 | |
| `crawl_frontier` | 否 | 已删除，当前不恢复旧通用 frontier 队列表 |
| `script_routes` | 否 | 历史方向，已删除 |
| `domain_route_packages` | 是 | |
| `route_package_trial_runs` | 是 | |
| `route_package_blocked_urls` | 是 | |

## 后续实现时的 schema 判断规则

1. 先确认这张表属于目标契约、迁移事实还是 ORM 事实。
2. 不要把“迁移里存在”误写成“业务层已经可用”。
3. 不要把历史 `script_routes` 方向重新包装成默认未来方向。
4. 新增表或改表时，必须同步更新迁移、ORM、主文档和相关 API/测试。
