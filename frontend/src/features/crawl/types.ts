import type { CaptureId } from '@/shared/api/wire';

export interface CaptureExecuteResult {
  request_id?: number;
  state?: string;
  route_state?: string;
  error?: string | null;
  url?: string;
  status?: string;
  reason?: string;
  reason_code?: string;
  error_kind?: string;
  retry_after_seconds?: number;
  captures?: { capture_kind: string; capture_id: CaptureId; finished_at: number }[];
  next_action?: string;
  capture_kind?: string | null;
  capture_id?: CaptureId | null;
}
export interface FrontierItem {
  id: number;
  url: string;
  score: number;
  topic_score: number;
  uncertainty: number;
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
export interface DomainCaptureItem {
  kind: 'get' | 'post';
  id: CaptureId;
  final_url: string;
  http_status: number | null;
  captured_at: number;
}
export interface DomainCapturesPayload {
  items: DomainCaptureItem[];
  has_more: boolean;
  next_cursor: string | null;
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
  enabled?: boolean;
  interval_seconds?: number;
  run_now?: boolean;
}
