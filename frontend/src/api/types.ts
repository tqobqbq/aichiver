// Hand-maintained mirrors of the FastAPI response shapes the console consumes.
// Fields the UI does not read are omitted; unknown extras are tolerated at runtime.

export type StatusTone = 'ok' | 'warn' | 'bad' | 'info';
export type CaptureId = string;
export type HumanSubjectId = number | CaptureId;

const CANONICAL_CAPTURE_ID = /^(?:0|[1-9][0-9]*)$/;

/** Validate a Capture ID from an untyped JSON/form boundary without numeric coercion. */
export const captureIdFromWire = (value: unknown): CaptureId => {
  if (typeof value !== 'string' || !CANONICAL_CAPTURE_ID.test(value)) {
    throw new TypeError('Capture ID must be a canonical non-negative decimal string');
  }
  return value;
};

interface ReadinessSummary {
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

interface OperatorRuntimeItem {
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
      scan_id?: number;
      volatile_cursor?: number;
      persisted_cursor?: number;
      queue_size?: number;
      in_flight_count?: number;
      settled_since_flush?: number;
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
    persisted_cursor?: number;
  };
}

export interface CaptureExecuteResult {
  url?: string;
  status?: string;
  reason?: string;
  next_action?: string;
  capture_kind?: string | null;
  capture_id?: CaptureId | null;
}

interface TableInfo {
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
  kind: 'get' | 'post'; id: CaptureId; http_status?: number | null;
  final_url?: string | null; finished_at?: number | null;
  request_content_type?: string | null; request_body_digest?: string | null; request_body_size?: number | null;
}
export interface ArchiveHistoryPayload {
  items?: ArchiveCaptureItem[];
  has_more?: boolean; next_cursor?: string | null; timemap_url?: string;
}

export interface FrontierItem {
  id: number; url: string; topic_score?: number; uncertainty_score?: number; priority_score?: number;
  suppression_reason?: string | null; last_error_kind?: string | null; consecutive_failures?: number;
}
export interface FrontierPagePayload { items?: FrontierItem[]; has_more?: boolean; next_cursor?: number | null }
export interface DomainItem {
  id: number; apex_hostname: string; status?: string; success_count?: number; failure_count?: number;
  site_ai_package_id: number; pending_site_ai_package_id: number | null; site_ai_package_waiting: boolean;
}
export interface DomainsPayload { items?: DomainItem[]; has_more?: boolean; next_cursor?: string | null }
export interface DomainCaptureItem {
  kind: 'get' | 'post'; id: CaptureId; final_url?: string | null; http_status?: number | null;
  occurred_at?: number | null; captured_at?: number | null;
}
export interface DomainCapturesPayload { items?: DomainCaptureItem[]; has_more?: boolean; next_cursor?: string | null }
export interface CrawlPlanItem {
  id: number; entrypoint?: string; interval_seconds?: number; status?: string;
  next_run_at?: number | null; consecutive_failures?: number; last_error?: string | null;
}
export interface CrawlPlansPayload { items?: CrawlPlanItem[]; has_more?: boolean; next_cursor?: number | null }
export interface ExecutionItem {
  kind: 'get' | 'post'; id: CaptureId; package_id?: number | null; occurred_at?: number | null;
  final_url?: string | null; captured_at?: number | null;
}
export interface ExecutionsPayload { items?: ExecutionItem[]; has_more?: boolean; next_cursor?: string | null }

interface HumanLabelSpec { kind: string; subjects: string[]; vocabulary: string[] }
export interface HumanLabelSpecs { items?: HumanLabelSpec[] }
export interface HumanLabelQueueItem extends Record<string, unknown> { id: HumanSubjectId }
export interface HumanLabelQueue { vocabulary?: string[]; items?: HumanLabelQueueItem[]; has_more?: boolean; next_cursor?: HumanSubjectId | null }

export interface SettingItem {
  key: string; type: 'bool' | 'int' | 'float'; description: string; category: string;
  apply_mode: 'live' | 'next-run' | 'restart-required'; minimum?: number | null; maximum?: number | null;
  default_value: boolean | number; override_value?: boolean | number | null; active_value: boolean | number;
  pending_value?: boolean | number | null; restart_targets?: string[]; updated_at?: number | null;
}
interface ReadOnlySetting { key: string; value?: unknown; apply_mode?: 'restart-required' }
export interface SettingsPayload { editable?: SettingItem[]; read_only?: ReadOnlySetting[] }
interface TableStat { name: string; exists: boolean; row_count?: number | null; estimated: boolean; column_count: number; index_count?: number; table_bytes?: number | null; index_bytes?: number | null; total_bytes?: number | null; analyzed_at?: number | null }
export interface TableStatsPayload { items?: TableStat[]; extra_tables?: string[]; count_strategy?: string }
export interface TableSchemaPayload { columns?: Array<{ name: string; type: string; primary_key: boolean; sortable: boolean; filterable: boolean }> }

export interface CaptureDetail {
  id?: CaptureId; kind?: 'get' | 'post' | string; final_url?: string | null; http_status?: number | null;
  captured_at?: number | null;
  [key: string]: unknown;
}

export interface HumanLabelRecord {
  id: number; label?: string;
  note?: string | null; reviewer?: string | null; evidence?: Record<string, unknown> | null; created_at?: number | null;
}
export interface HumanLabelHistoryPayload {
  items?: HumanLabelRecord[]; latest?: HumanLabelRecord | null; has_more?: boolean; next_cursor?: string | number | null;
}

export interface TopicReviewItem extends Record<string, unknown> {
  url_id: number; url?: string; review_reason?: string;
}
export interface TopicReviewQueuePayload { items?: TopicReviewItem[]; has_more?: boolean; next_cursor?: string | null }
export type TopicLabelHistoryPayload = HumanLabelHistoryPayload;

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
type SiteAiWorkflowOperation = SiteAiStartOperation | 'create' | 'reuse' | 'change' | 'delete';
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
type SiteAiJobAction = SiteAiReviewAction | 'cancel';

export interface SiteAiPackageSummary {
  id: number;
  status: SiteAiPackageStatus;
  updated_at?: number | null;
  current_binding_count: number;
  pending_binding_count: number;
}

export interface SiteAiPackagesPayload {
  items?: SiteAiPackageSummary[];
  has_more?: boolean;
  next_cursor?: string | null;
}

interface SiteAiJobReview {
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

export interface SiteAiJobReceipt { job_id: number }
