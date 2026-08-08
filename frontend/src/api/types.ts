// Hand-maintained mirrors of the FastAPI response shapes the console consumes.
// Fields the UI does not read are omitted; unknown extras are tolerated at runtime.

export type StatusTone = 'ok' | 'warn' | 'bad' | 'info';

export interface ReadinessSummary {
  status?: string;
  reasons?: string[];
}

export interface ReadinessPayload {
  readiness_summary?: ReadinessSummary;
  ai_provider?: {
    status?: string;
    provider_name?: string | null;
    transport?: string | null;
  };
  search?: {
    capture_count?: number;
    metadata_search_visible?: boolean;
    content_search_enabled?: boolean;
    ranking_visible?: boolean;
  };
  governance?: {
    active_package_count?: number;
    updating_package_count?: number;
    waiting_apex_count?: number;
    unfinished_job_count?: number;
  };
}

export interface OverviewPayload { recent?: Record<string, unknown> }

export interface OperatorRuntimeItem {
  primary?: string;
  secondary?: string;
  status?: string;
}

export interface OperatorPayload {
  schema?: {
    status?: string;
    revision?: string | null;
    expected_revision?: string | null;
  };
  readiness?: ReadinessSummary;
  runtime?: {
    status?: string;
    items?: OperatorRuntimeItem[];
  };
  frontier?: {
    queue?: {
      total?: number;
      eligible?: number;
      suppressed?: number;
      failed?: number;
    };
    runtime_queue?: {
      round_number?: number;
      watermark?: number;
      scan_id?: number;
      queue_size?: number;
      selected_count?: number;
      unflushed_outcomes?: number;
    };
  };
  site_ai?: {
    total?: number;
    packages?: SiteAiPackageSummary[];
  };
}

export interface FrontierSummaryPayload {
  eligible_count?: number;
  failed_count?: number;
  suppressed_count?: number;
  total_count?: number;
  sweep?: {
    round_number?: number;
  };
}

export interface CaptureItem {
  kind: string;
  id: number;
  http_status?: number | null;
  final_url?: string | null;
  captured_at?: number | null;
}

export interface CapturesPayload {
  items?: CaptureItem[];
}

export interface CaptureExecuteResult {
  url?: string;
  status?: string;
  reason?: string;
  error_kind?: string;
  next_action?: string;
  capture_kind?: string | null;
  capture_id?: number | null;
  package_id?: number | null;
  result?: Record<string, unknown>;
}

export interface FrontierRunResult {
  url?: string;
  status?: string;
  reason?: string;
  error_kind?: string;
  next_action?: string;
  capture_kind?: string | null;
  capture_id?: number | null;
  package_id?: number | null;
  result?: Record<string, unknown>;
}

export interface SearchResultItem {
  capture_kind: string;
  capture_id: number;
  final_url?: string | null;
  original_url?: string | null;
  snippet?: string | null;
  http_status?: number | null;
  captured_at?: number | null;
}

export interface SearchPayload {
  items?: SearchResultItem[];
}

export interface TableInfo {
  name: string;
  label?: string;
  exists?: boolean;
}

export interface TablesPayload {
  items?: TableInfo[];
}

export type TableRow = Record<string, unknown>;

export interface TableRowsPayload {
  items?: TableRow[];
  columns?: string[];
  has_more?: boolean;
  next_cursor?: string | null;
}

export interface ArchiveUrlItem { kind: 'get' | 'post'; id: number; url: string; request_content_type_code?: number }
export interface ArchiveUrlsPayload { items?: ArchiveUrlItem[]; has_more?: boolean; next_cursor?: string | null }
export interface ArchiveCaptureItem {
  kind: 'get' | 'post'; id: number; url_id: number; status: string; http_status?: number | null;
  final_url?: string | null; started_at?: number | null; finished_at?: number | null;
  artifact_available?: boolean; replay_url?: string | null;
  request_content_type?: string | null; request_body_digest?: string | null; request_body_size?: number | null;
}
export interface ArchiveHistoryPayload {
  url: string; identities?: { get_url_ids?: number[]; post_url_ids?: number[] }; items?: ArchiveCaptureItem[];
  has_more?: boolean; next_cursor?: string | null; timemap_url?: string;
}

export interface FrontierItem {
  id: number; url: string; topic_score?: number; uncertainty_score?: number; priority_score?: number;
  suppression_reason?: string | null; last_error_kind?: string | null; consecutive_failures?: number;
  last_attempted_at?: number | null; last_success_at?: number | null;
}
export interface FrontierPagePayload { profile?: string; source?: string; ordering?: string; items?: FrontierItem[]; has_more?: boolean; next_cursor?: number | null }
export interface DomainItem {
  id: number; apex_hostname: string; status?: string; crawl_count?: number; success_count?: number; failure_count?: number;
  site_ai_package_id: number; pending_site_ai_package_id: number | null; site_ai_package_waiting: boolean;
}
export interface DomainsPayload { items?: DomainItem[]; has_more?: boolean; next_cursor?: string | null }
export interface DomainCaptureItem {
  kind: 'get' | 'post'; id: number; final_url?: string | null; http_status?: number | null;
  status?: string; occurred_at?: number | null; captured_at?: number | null;
}
export interface DomainCapturesPayload { domain?: DomainItem; items?: DomainCaptureItem[]; has_more?: boolean; next_cursor?: string | null }
export interface CrawlPlanItem {
  id: number; apex_domain_id: number; entrypoint?: string; interval_seconds?: number; status?: string;
  next_run_at?: number | null; last_run_at?: number | null; consecutive_failures?: number; last_error?: string | null;
}
export interface CrawlPlansPayload { items?: CrawlPlanItem[]; has_more?: boolean; next_cursor?: number | null }
export interface ExecutionItem {
  kind: 'get' | 'post'; id: number; package_id?: number | null; occurred_at?: number | null;
  final_url?: string | null; status?: string; captured_at?: number | null; capture_kind?: string;
  capture_id?: number | null;
}
export interface ExecutionsPayload { items?: ExecutionItem[]; has_more?: boolean; next_cursor?: string | null }

export interface HumanLabelSpec { kind: string; label: string; subjects: string[]; vocabulary: string[] }
export interface HumanLabelSpecs { items?: HumanLabelSpec[] }
export interface HumanLabelQueue { kind: string; subject_kind: string; vocabulary?: string[]; items?: Array<Record<string, unknown>>; has_more?: boolean; next_cursor?: number | null }

export interface SettingItem {
  key: string; type: 'bool' | 'int' | 'float'; description: string; category: string;
  apply_mode: 'live' | 'next-run' | 'restart-required'; minimum?: number | null; maximum?: number | null;
  default_value: boolean | number; override_value?: boolean | number | null; active_value: boolean | number;
  pending_value?: boolean | number | null; restart_targets?: string[]; updated_at?: number | null;
}
export interface ReadOnlySetting { key: string; value?: unknown; configured?: boolean; apply_mode?: 'restart-required' }
export interface SettingsPayload { editable?: SettingItem[]; read_only?: ReadOnlySetting[] }
export interface TableStat { name: string; exists: boolean; row_count?: number | null; estimated: boolean; column_count: number; index_count?: number; table_bytes?: number | null; index_bytes?: number | null; total_bytes?: number | null; analyzed_at?: number | null }
export interface TableStatsPayload { items?: TableStat[]; extra_tables?: string[]; count_strategy?: string }
export interface TableSchemaPayload { table: string; columns?: Array<{ name: string; type: string; nullable: boolean; primary_key: boolean; masked: boolean; sortable: boolean; filterable: boolean }> }

export interface CaptureDetail {
  id?: number; kind?: 'get' | 'post' | string; final_url?: string | null; http_status?: number | null;
  captured_at?: number | null;
  artifact_id?: number | null; response_artifact_id?: number | null; request_body_id?: number | null;
  request_artifact_id?: number | null; request_content_type_code?: number | null; content_type_code?: number | null;
  [key: string]: unknown;
}

export interface HumanLabelRecord {
  id: number; kind?: string; subject_kind?: string; subject_id?: number; url_id?: number; label?: string;
  note?: string | null; reviewer?: string | null; evidence?: Record<string, unknown> | null; created_at?: number | null;
}
export interface HumanLabelHistoryPayload {
  items?: HumanLabelRecord[]; latest?: HumanLabelRecord | null; has_more?: boolean; next_cursor?: string | number | null;
}

export interface TopicReviewItem extends Record<string, unknown> {
  url_id: number; url?: string; topic_hit_score?: number; topic_uncertainty_score?: number;
  priority_score?: number; review_reason?: string;
}
export interface TopicReviewQueuePayload { items?: TopicReviewItem[]; has_more?: boolean; next_cursor?: string | null }
export interface TopicLabelHistoryPayload extends HumanLabelHistoryPayload {
  subject?: { url_id: number; url?: string; is_deleted?: boolean };
}

export interface SiteAiFileItem {
  path: string;
  size: number;
  sha256: string;
  type: 'text' | 'bytes';
  executable: boolean;
}
export interface SiteAiFilesPayload {
  tree_digest: string;
  items: SiteAiFileItem[];
  offset: number;
  total: number;
  has_more: boolean;
  next_offset: number | null;
}
export interface SiteAiFilePayload extends SiteAiFileItem {
  tree_digest: string;
  content: string;
  encoding: 'utf-8' | 'base64';
  offset: number;
  content_bytes: number;
  has_more: boolean;
  next_offset: number | null;
}

export type SiteAiPackageStatus = 'active' | 'updating';
export type SiteAiStartOperation = 'select' | 'repair';
export type SiteAiWorkflowOperation = SiteAiStartOperation | 'create' | 'reuse' | 'change' | 'delete';
export type SiteAiJobState =
  | 'generating'
  | 'validating'
  | 'awaiting_review'
  | 'publishing'
  | 'activated'
  | 'activation_failed'
  | 'canceling'
  | 'aborting'
  | 'rejecting'
  | 'fencing'
  | 'draining';
export type SiteAiReviewAction = 'modify' | 'reject' | 'accept';
export type SiteAiJobAction = SiteAiReviewAction | 'cancel';

export interface SiteAiPackageSummary {
  id: number;
  status: SiteAiPackageStatus;
  created_at?: number | null;
  updated_at?: number | null;
  current_binding_count: number;
  pending_binding_count: number;
}

export interface SiteAiPackagesPayload {
  items?: SiteAiPackageSummary[];
  has_more?: boolean;
  next_cursor?: string | null;
}

export interface SiteAiJobReview {
  candidate_digest: string;
  reviewed_epoch: number;
  matches_candidate: boolean;
  effective_limits: {
    validation: Record<string, number>;
    runtime: Record<string, number>;
  };
}

export interface SiteAiJob {
  job_id: number;
  apex_domain_id?: number | null;
  target_package_id?: number | null;
  operation: SiteAiWorkflowOperation;
  state: SiteAiJobState;
  review_instruction?: string | null;
  candidate_digest?: string | null;
  claim_epoch: number;
  created_at?: number | null;
  updated_at?: number | null;
  allowed_actions: SiteAiJobAction[];
  review?: SiteAiJobReview | null;
}

export interface SiteAiJobsPayload { items?: SiteAiJob[]; has_more?: boolean; next_cursor?: string | null }
export interface SiteAiDiffPayload {
  candidate_digest: string;
  base_digest: string;
  sha256: string;
  total_bytes: number;
  content: string;
  encoding: 'utf-8';
  offset: number;
  content_bytes: number;
  has_more: boolean;
  next_offset: number | null;
}
export interface SiteAiStartJobRequest {
  apex_domain_id: number;
  operation: SiteAiStartOperation;
  target_package_id?: number | null;
  instruction?: string;
}

export interface SiteAiJobReceipt { job_id: number; state: SiteAiJobState }
