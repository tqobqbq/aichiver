# Mounted API Route Inventory

> Generated from `app.routes`; do not edit route rows by hand.

| Method | Path | Tags | Readiness | Endpoint |
| --- | --- | --- | --- | --- |
| GET | / |  | stable | index |
| POST | /api/archive/captures | archive | stable | create_archive_capture |
| GET | /api/archive/history | archive | stable | url_capture_history |
| GET | /api/archive/urls | archive | stable | search_url_identities |
| GET | /api/captures/{capture_kind}/{capture_id} | captures | stable | get_capture |
| GET | /api/crawl-plans | crawl-plans | stable | list_crawl_plans |
| PATCH | /api/crawl-plans/{plan_id} | crawl-plans | stable | update_crawl_plan |
| GET | /api/domains | domains | stable | list_apex_domains |
| GET | /api/domains/{apex_domain_id}/captures | domains | stable | list_domain_captures |
| POST | /api/domains/{apex_domain_id}/status | domains | stable | update_domain_status |
| GET | /api/executions/recent | executions | stable | recent_executions |
| GET | /api/executions/trace/{capture_kind}/{capture_id} | executions | stable | execution_trace |
| GET | /api/frontier/page | frontier | stable | frontier_page |
| GET | /api/frontier/summary | frontier | stable | frontier_summary |
| POST | /api/frontier/{frontier_id}/retry | frontier | stable | retry_frontier |
| POST | /api/frontier/{frontier_id}/suppress | frontier | stable | suppress_frontier |
| POST | /api/human-labels | human-labels | stable | append_label |
| GET | /api/human-labels/history | human-labels | stable | label_history |
| GET | /api/human-labels/queue | human-labels | stable | label_queue |
| GET | /api/human-labels/specs | human-labels | stable | label_specs |
| GET | /api/overview/operator | overview | stable | operator_dashboard |
| GET | /api/readiness | readiness | operator | get_readiness |
| GET | /api/readiness/site-ai-agent | readiness | operator | get_site_ai_agent_preflight |
| GET | /api/readiness/storage | readiness | operator | get_storage_health |
| GET | /api/replay/timegate | replay | stable | replay_timegate |
| GET | /api/replay/timemap | replay | stable | replay_timemap |
| GET | /api/search | search | stable | search |
| GET | /api/settings | settings | stable | list_runtime_settings |
| DELETE | /api/settings/{key} | settings | stable | delete_runtime_setting |
| PUT | /api/settings/{key} | settings | stable | set_runtime_setting |
| GET | /api/site-ai/jobs | site-ai | stable | list_jobs |
| POST | /api/site-ai/jobs | site-ai | stable | start_job |
| GET | /api/site-ai/jobs/{job_id} | site-ai | stable | get_job |
| POST | /api/site-ai/jobs/{job_id}/cancel | site-ai | stable | cancel_job |
| GET | /api/site-ai/jobs/{job_id}/candidate/diff | site-ai | stable | candidate_diff |
| GET | /api/site-ai/jobs/{job_id}/candidate/files | site-ai | stable | list_candidate_files |
| GET | /api/site-ai/jobs/{job_id}/candidate/files/{relative_path:path} | site-ai | stable | get_candidate_file |
| POST | /api/site-ai/jobs/{job_id}/review | site-ai | stable | review_job |
| GET | /api/site-ai/packages | site-ai | stable | list_packages |
| GET | /api/site-ai/packages/{package_id} | site-ai | stable | get_package |
| POST | /api/site-ai/packages/{package_id}/delete | site-ai | stable | delete_package |
| GET | /api/site-ai/packages/{package_id}/files | site-ai | stable | list_package_files |
| GET | /api/site-ai/packages/{package_id}/files/{relative_path:path} | site-ai | stable | get_package_file |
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
| GET | /frontend/{name} | site-ai-frontend | stable | current_frontend_root_without_slash |
| GET | /frontend/{name}/ | site-ai-frontend | stable | current_frontend_root |
| GET | /frontend/{name}/_rev/{package_revision} | site-ai-frontend | stable | revision_frontend_root_without_slash |
| POST | /frontend/{name}/_rev/{package_revision}/_action | site-ai-frontend | stable | frontend_action |
| GET | /frontend/{name}/_rev/{package_revision}/{asset_path:path} | site-ai-frontend | stable | revision_frontend_asset |
| GET | /frontend/{name}/{asset_path:path} | site-ai-frontend | stable | current_frontend_path |
| GET | /health |  | stable | health |
| GET | /openapi.json |  | stable | openapi |
| GET | /package-render/{capture_kind}/{capture_id} | site-ai-render | stable | render_package_capture |
| GET | /redoc |  | stable | redoc_html |
| GET, POST | /render/{timestamp_text}/{original_url:path} | replay | stable | render_archive |
| GET | /{spa_path:path} |  | stable | spa_fallback |
