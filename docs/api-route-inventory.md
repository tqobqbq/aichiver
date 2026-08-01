# Mounted API Route Inventory

> Generated from `app.routes`; do not edit route rows by hand.

| Method | Path | Tags | Readiness | Endpoint |
| --- | --- | --- | --- | --- |
| GET | / |  | stable | index |
| GET | /api/archive/history | archive | stable | url_capture_history |
| GET | /api/archive/urls | archive | stable | search_url_identities |
| GET | /api/captures | captures | stable | list_captures |
| POST | /api/captures/execute | captures | stable | execute_capture |
| GET | /api/captures/{capture_kind}/{capture_id} | captures | stable | get_capture |
| GET | /api/captures/{capture_kind}/{capture_id}/debug-package | captures | stable | capture_debug_package |
| GET | /api/captures/{capture_kind}/{capture_id}/dependency-index | captures | stable | capture_dependency_index |
| GET | /api/captures/{capture_kind}/{capture_id}/manifest | captures | stable | capture_manifest |
| GET | /api/captures/{capture_kind}/{capture_id}/revisit-candidate-profile | captures | stable | capture_revisit_candidate_profile_route |
| GET | /api/crawl-plans | crawl-plans | stable | list_crawl_plans |
| POST | /api/crawl-plans/{plan_id}/status | crawl-plans | stable | update_crawl_plan_status |
| GET | /api/domains | domains | stable | list_apex_domains |
| GET | /api/domains/public-suffix/identity-profile | domains | stable | domain_public_suffix_identity_profile |
| GET | /api/domains/{apex_domain_id}/captures | domains | stable | list_domain_captures |
| POST | /api/domains/{apex_domain_id}/status | domains | stable | update_domain_status |
| GET | /api/executions/frontier-trace | executions | stable | frontier_trace |
| GET | /api/executions/recent | executions | stable | recent_executions |
| GET | /api/executions/trace/{capture_kind}/{capture_id} | executions | stable | execution_trace |
| GET | /api/files | files | stable | list_files |
| GET | /api/files/content | files | stable | read_file |
| PUT | /api/files/content | files | stable | save_file |
| POST | /api/files/diff | files | stable | preview_diff |
| GET | /api/frontier | frontier | stable | list_frontier |
| GET | /api/frontier/fast-feedback-policy | frontier | stable | fast_feedback_policy |
| PATCH | /api/frontier/fast-feedback-policy | frontier | stable | update_fast_feedback_policy |
| GET | /api/frontier/page | frontier | stable | frontier_page |
| POST | /api/frontier/run-next | frontier | stable | run_next_frontier |
| GET | /api/frontier/runtime-queue | frontier | stable | runtime_frontier_queue |
| GET | /api/frontier/seen-filter-key | frontier | stable | frontier_url_seen_filter_key |
| GET | /api/frontier/summary | frontier | stable | frontier_summary |
| POST | /api/frontier/{frontier_id}/retry | frontier | stable | retry_frontier |
| POST | /api/frontier/{frontier_id}/suppress | frontier | stable | suppress_frontier |
| GET | /api/generated-scripts | generated-scripts | stable | list_generated_scripts |
| GET | /api/generated-scripts/{script_name}/diff/{other_script_name} | generated-scripts | stable | diff_generated_scripts |
| GET | /api/generated-scripts/{script_name}/preview | generated-scripts | stable | preview_generated_script |
| POST | /api/human-labels | human-labels | stable | append_label |
| GET | /api/human-labels/history | human-labels | stable | label_history |
| GET | /api/human-labels/queue | human-labels | stable | label_queue |
| GET | /api/human-labels/specs | human-labels | stable | label_specs |
| GET | /api/llm-jobs | llm-jobs | stable | list_jobs |
| POST | /api/llm-jobs | llm-jobs | stable | submit_job |
| GET | /api/llm-jobs/{job_id} | llm-jobs | stable | job_detail |
| POST | /api/llm-jobs/{job_id}/apply | llm-jobs | stable | apply_job |
| GET | /api/llm-jobs/{job_id}/artifacts/{name} | llm-jobs | stable | job_artifact |
| POST | /api/llm-jobs/{job_id}/cancel | llm-jobs | stable | cancel_job |
| POST | /api/llm-jobs/{job_id}/reject | llm-jobs | stable | reject_job |
| POST | /api/llm-jobs/{job_id}/retry | llm-jobs | stable | retry_job |
| GET | /api/overview | overview | stable | system_overview |
| GET | /api/overview/operator | overview | stable | operator_dashboard |
| GET | /api/plugin/status | plugin | experimental | plugin_status |
| GET | /api/readiness | readiness | operator | get_readiness |
| GET | /api/readiness/site-ai-agent | readiness | operator | get_site_ai_agent_preflight |
| GET | /api/readiness/storage | readiness | operator | get_storage_health |
| GET | /api/readiness/worker | readiness | operator | get_worker_preflight |
| GET | /api/replay/cdxj-lookup-key | replay | stable | replay_cdxj_lookup_key |
| GET | /api/replay/lookup-profile | replay | stable | replay_lookup_profile |
| GET | /api/replay/temporal-coverage-profile | replay | stable | replay_temporal_coverage_profile |
| GET | /api/replay/timegate | replay | stable | replay_timegate |
| GET | /api/replay/timegate-preview | replay | stable | replay_timegate_preview |
| GET | /api/replay/timemap | replay | stable | replay_timemap |
| GET | /api/replay/{capture_kind}/{capture_id}/readiness-profile | replay | stable | replay_readiness_profile |
| GET | /api/review-dashboard/{script_id} | review-dashboard | operator | review_dashboard |
| POST | /api/script-templates | script-templates | stable | create_script_template |
| GET | /api/scripts | scripts | stable | list_scripts |
| POST | /api/scripts/{script_id}/enable-ddl | scripts | stable | enable_script_ddl |
| POST | /api/scripts/{script_id}/review | scripts | stable | approve_script |
| GET | /api/scripts/{script_id}/summary | scripts | stable | script_summary |
| POST | /api/scripts/{script_id}/trial-batch | scripts | stable | run_script_trial_batch |
| GET | /api/scripts/{script_id}/trials | scripts | stable | script_trials |
| GET | /api/search | search | stable | search |
| GET | /api/settings | settings | stable | list_runtime_settings |
| DELETE | /api/settings/{key} | settings | stable | delete_runtime_setting |
| PUT | /api/settings/{key} | settings | stable | set_runtime_setting |
| POST | /api/site-ai/generate | site-ai | stable | request_site_ai_generation |
| GET | /api/site-ai/packages | site-ai | stable | list_site_ai_packages |
| GET | /api/site-ai/packages/{package_id} | site-ai | stable | site_ai_package_review |
| POST | /api/site-ai/packages/{package_id}/approve | site-ai | stable | approve_site_ai_package |
| GET | /api/site-ai/packages/{package_id}/files | site-ai | stable | list_site_ai_package_files |
| GET | /api/site-ai/packages/{package_id}/files/{relative_path:path} | site-ai | stable | read_site_ai_package_file |
| POST | /api/site-ai/packages/{package_id}/instructions | site-ai | stable | record_site_ai_instruction |
| POST | /api/site-ai/packages/{package_id}/production-review | site-ai | stable | record_site_ai_production_review |
| POST | /api/site-ai/packages/{package_id}/reject | site-ai | stable | reject_site_ai_package |
| POST | /api/site-ai/packages/{package_id}/rewrite | site-ai | stable | rewrite_site_ai_package |
| GET | /api/site-ai/render | site-ai | stable | render_site_ai_url |
| GET | /api/site-ai/render/html | site-ai | stable | render_site_ai_url_html |
| GET | /api/site-ai/render/resource | site-ai | stable | render_routed_resource |
| GET | /api/tables | tables | stable | list_tables |
| GET | /api/tables/stats | tables | stable | table_stats |
| GET | /api/tables/{table_name} | tables | stable | list_table_rows |
| GET | /api/tables/{table_name}/schema | tables | stable | table_schema |
| GET | /api/topic-review/active-learning-candidates | topic-review | stable | active_learning_candidates |
| POST | /api/topic-review/label-studio/annotations/import | topic-review | stable | import_label_studio_annotation |
| GET | /api/topic-review/label-studio/tasks | topic-review | stable | label_studio_tasks |
| POST | /api/topic-review/labels | topic-review | stable | record_label |
| GET | /api/topic-review/labels/{url_id}/history | topic-review | stable | page_label_history |
| GET | /api/topic-review/queue | topic-review | stable | review_queue |
| GET | /api/topic-review/term-candidates | topic-review | stable | term_candidates |
| POST | /api/topic-review/term-candidates/mine | topic-review | stable | mine_term_candidates |
| POST | /api/topic-review/term-candidates/{candidate_id}/decision | topic-review | stable | decide_term_candidate |
| POST | /api/topic-review/training-examples/export | topic-review | stable | export_training_examples |
| POST | /api/topic-review/training-examples/snapshot | topic-review | stable | snapshot_training_examples |
| GET | /docs |  | stable | swagger_ui_html |
| GET | /docs/oauth2-redirect |  | stable | swagger_ui_redirect |
| GET | /health |  | stable | health |
| GET | /openapi.json |  | stable | openapi |
| GET | /redoc |  | stable | redoc_html |
| GET, POST | /render/{timestamp_text}/{original_url:path} | replay | stable | render_archive |
| GET | /{spa_path:path} |  | stable | spa_fallback |
