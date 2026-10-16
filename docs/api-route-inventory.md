# API 路由清单

由 `aichiver route-inventory > docs/api-route-inventory.md` 从已挂载路由生成，不要手改。

```text
GET    /
POST   /api/archive/captures
GET    /api/archive/history
GET    /api/archive/urls
GET    /api/captures/{capture_kind}/{capture_id}
GET    /api/crawl-plans
PATCH  /api/crawl-plans/{plan_id}
GET    /api/domains
GET    /api/domains/{apex_domain_id}/captures
POST   /api/domains/{apex_domain_id}/status
GET    /api/frontier/page
GET    /api/frontier/summary
POST   /api/frontier/{frontier_id}/retry
POST   /api/frontier/{frontier_id}/suppress
POST   /api/operator/periodic/run
POST   /api/operator/scripts/{run_id}/cancel
POST   /api/operator/topic/run
POST   /api/operator/topic/seed
GET    /api/overview/operator
GET    /api/readiness
GET    /api/site-ai/authoring-policy
PATCH  /api/site-ai/authoring-policy
GET    /api/site-ai/global-notes/reviews
POST   /api/site-ai/global-notes/reviews/approve
POST   /api/site-ai/global-notes/reviews/reject
GET    /api/site-ai/jobs
POST   /api/site-ai/jobs
GET    /api/site-ai/jobs/{job_id}
POST   /api/site-ai/jobs/{job_id}/cancel
GET    /api/site-ai/jobs/{job_id}/candidate/diff
GET    /api/site-ai/jobs/{job_id}/candidate/files
GET    /api/site-ai/jobs/{job_id}/candidate/files/{relative_path:path}
POST   /api/site-ai/jobs/{job_id}/resume
POST   /api/site-ai/jobs/{job_id}/review
GET    /api/site-ai/packages
DELETE /api/site-ai/packages/{package_id}
GET    /api/site-ai/packages/{package_id}
GET    /api/site-ai/packages/{package_id}/files
GET    /api/site-ai/packages/{package_id}/files/{relative_path:path}
POST   /api/topic-review/labels
GET    /api/topic-review/labels/{url_id}/history
POST   /api/topic-review/llm-labels/batch
GET    /api/topic-review/queue
GET    /api/topic-review/status
GET    /api/topic-review/term-candidates
POST   /api/topic-review/term-candidates/{candidate_id}/decision
GET    /docs
GET    /docs/oauth2-redirect
GET    /frontend/{name}
GET    /frontend/{name}/
GET    /frontend/{name}/_rev/{package_revision}
POST   /frontend/{name}/_rev/{package_revision}/_action
GET    /frontend/{name}/_rev/{package_revision}/{asset_path:path}
GET    /frontend/{name}/{asset_path:path}
GET    /health
GET    /openapi.json
GET    /package-render/{capture_kind}/{capture_id}
GET    /redoc
GET    /render/{timestamp_text}/{original_url:path}
POST   /render/{timestamp_text}/{original_url:path}
GET    /{spa_path:path}
```
