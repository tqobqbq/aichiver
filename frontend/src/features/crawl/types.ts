import type { CaptureId } from '@/shared/api/wire';

export type { CaptureId } from '@/shared/api/wire';

export interface CaptureRef { kind: 'get' | 'post'; id: CaptureId }
export interface CaptureExecuteResult {
  url?: string;
  status?: string;
  reason?: string;
  next_action?: string;
  capture_kind?: string | null;
  capture_id?: CaptureId | null;
}
export interface CaptureDetail {
  id?: CaptureId;
  kind?: 'get' | 'post' | string;
  final_url?: string | null;
  http_status?: number | null;
  captured_at?: number | null;
  [key: string]: unknown;
}
export interface FrontierSummaryPayload {
  eligible_count?: number;
  failed_count?: number;
  suppressed_count?: number;
  total_count?: number;
  sweep?: { persisted_cursor?: number };
}
export interface FrontierItem {
  id: number;
  url: string;
  score?: number;
  topic_score?: number;
  uncertainty?: number;
  score_version?: number;
  suppression_reason?: string | null;
  last_processing_attempted_at?: number | null;
  last_processing_success_at?: number | null;
  last_processing_error_kind?: string | null;
  processing_consecutive_failures?: number;
  last_fetch_attempted_at?: number | null;
  last_fetch_success_at?: number | null;
  last_fetch_error_kind?: string | null;
  last_http_status?: number | null;
  last_complete_get_capture?: CaptureRef | null;
}
export interface FrontierPagePayload {
  items?: FrontierItem[];
  has_more?: boolean;
  next_cursor?: number | null;
}
export interface DomainItem {
  id: number;
  apex_hostname: string;
  status?: string;
  success_count?: number;
  failure_count?: number;
  site_ai_package_id: number;
  pending_site_ai_package_id: number | null;
  site_ai_package_waiting: boolean;
}
export interface DomainsPayload {
  items?: DomainItem[];
  has_more?: boolean;
  next_cursor?: string | null;
}
export interface DomainCaptureItem {
  kind: 'get' | 'post';
  id: CaptureId;
  final_url?: string | null;
  http_status?: number | null;
  occurred_at?: number | null;
  captured_at?: number | null;
}
export interface DomainCapturesPayload {
  items?: DomainCaptureItem[];
  has_more?: boolean;
  next_cursor?: string | null;
}
export interface CrawlPlanItem {
  id: number;
  site_ai_package_id: number;
  apex_domain_id: number | null;
  task_name: string;
  interval_seconds: number;
  enabled: boolean;
  schedule_version: number;
  last_settlement_token: string | null;
  next_run_at: number | null;
  last_run_at: number | null;
  consecutive_failures: number;
  last_error: string | null;
  created_at: number | null;
  updated_at: number | null;
}
export interface CrawlPlansPayload {
  items?: CrawlPlanItem[];
  has_more?: boolean;
  next_cursor?: number | null;
}
export interface CrawlPlanUpdateRequest {
  expected_schedule_version: number;
  enabled?: boolean;
  interval_seconds?: number;
  run_now?: boolean;
}
export interface ExecutionItem {
  kind: 'get' | 'post';
  id: CaptureId;
  package_id?: number | null;
  occurred_at?: number | null;
  final_url?: string | null;
  captured_at?: number | null;
}
export interface ExecutionsPayload {
  items?: ExecutionItem[];
  has_more?: boolean;
  next_cursor?: string | null;
}
