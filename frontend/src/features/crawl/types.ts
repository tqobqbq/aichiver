import type { CaptureId } from '@/shared/api/wire';

export interface CaptureExecuteResult {
  request_id: number;
  error?: string | null;
  url: string;
  status: string;
  reason_code?: string;
  error_kind?: string;
  retry_after_seconds?: number;
  captures?: { capture_kind: string; capture_id: CaptureId; finished_at: number }[];
  capture_kind?: string | null;
  capture_id?: CaptureId | null;
  finished_at?: number;
}
export interface FrontierItem {
  id: number;
  url: string;
  full_domain_id: number;
  apex_domain_id: number;
  apex_hostname: string;
  site_ai_package_id: number;
  discovered_kind: string;
  response_kind: string | null;
  processing_completed_count: number;
  last_fetch_success_at: number | null;
  score: number;
  epistemic: number | null;
  page_percentile: number | null;
  best_parent_percentile: number | null;
  frontier_rank: number;
  admission_propensity: number;
  admitted: boolean;
  suppression_reason: string | null;
  last_processing_error_kind: string | null;
  processing_consecutive_failures: number;
  last_fetch_error_kind: string | null;
  last_http_status: number | null;
}
export interface FrontierPagePayload {
  items: FrontierItem[];
  has_more: boolean;
  next_cursor: number | null;
}
export interface CrawlPlanItem {
  id: number;
  site_ai_package_id: number;
  apex_domain_id: number | null;
  task_name: string;
  interval_seconds: number;
  enabled: boolean;
  schedule_version: number;
  next_run_at: number | null;
  consecutive_failures: number;
  last_error: string | null;
}
export interface CrawlPlansPayload {
  items: CrawlPlanItem[];
  has_more: boolean;
  next_cursor: number | null;
}
export interface CrawlPlanUpdateRequest {
  expected_schedule_version: number;
  enabled: boolean;
}
