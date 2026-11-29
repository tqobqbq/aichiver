export interface SiteAiAuthoringPolicy {
  success_weight: number;
  failure_weight: number;
  thresholds: number[];
  global_notes_auto: boolean;
}

export interface SiteAiFileItem {
  path: string;
  size: number;
  executable: boolean;
}
interface SiteAiFilesPage {
  items: SiteAiFileItem[];
  offset: number;
  total: number;
}
export interface SiteAiCandidateFilesPayload extends SiteAiFilesPage {
  candidate_commit_oid: string;
}
export interface SiteAiPackageFilesPayload extends SiteAiFilesPage {
  current_commit_oid: string | null;
}
export type SiteAiFilesPayload = SiteAiCandidateFilesPayload | SiteAiPackageFilesPayload;
export interface SiteAiTextFilePage extends SiteAiFileItem {
  type: 'text';
  content: string;
  encoding: 'utf-8';
  offset: number;
  content_bytes: number;
}
interface SiteAiBinaryFile extends SiteAiFileItem {
  type: 'bytes';
}
type SiteAiFilePage = SiteAiTextFilePage | SiteAiBinaryFile;
export type SiteAiCandidateFilePayload = SiteAiFilePage & { candidate_commit_oid: string };
export type SiteAiPackageFilePayload = SiteAiFilePage & { current_commit_oid: string | null };
export type SiteAiFilePayload = SiteAiCandidateFilePayload | SiteAiPackageFilePayload;
export type SiteAiPackageStatus = 'ready' | 'waiting' | 'modifying' | 'unavailable';
export type SiteAiStartOperation = 'select' | 'repair';
type SiteAiWorkflowOperation = SiteAiStartOperation | 'create' | 'reuse' | 'change';
export type SiteAiJobState =
  | 'queued'
  | 'waiting_dependency'
  | 'draining'
  | 'cancelling'
  | 'generating'
  | 'validating'
  | 'awaiting_review'
  | 'awaiting_human'
  | 'publishing'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'rejected';
export interface SiteAiDeleteReceipt {
  package_id: number;
}
export type SiteAiReviewAction = 'modify' | 'reject' | 'accept';
type SiteAiJobAction = SiteAiReviewAction | 'cancel' | 'resume';
export interface SiteAiPackageSummary {
  id: number;
  frontend_name: string | null;
  status: SiteAiPackageStatus;
  has_writer: boolean;
  runtime_paused: boolean;
  current_commit_oid: string | null;
  current_binding_count: number;
  pending_binding_count: number;
}
export interface SiteAiPackagesPayload {
  items: SiteAiPackageSummary[];
  has_more: boolean;
  next_cursor: string | null;
}
/** An additional apex this job routes to its package at activation. */
export interface SiteAiApexBinding {
  apex_domain_id: number;
  apex_hostname: string;
  /** The apex's package when submitted; newly registered domains use package 0. */
  from_package_id: number;
}
export interface SiteAiJob {
  /** Pending/running LLM execution; job_id identifies the enclosing workflow. */
  llm_job_id: number | null;
  apex_hostname?: string | null;
  execution_paused?: boolean;
  job_id: number;
  conversation_id: number;
  apex_domain_id: number | null;
  target_package_id: number | null;
  wait_for_apex_id: number | null;
  operation: SiteAiWorkflowOperation;
  state: SiteAiJobState;
  review_instruction: string | null;
  candidate_commit_oid: string | null;
  claim_epoch: number;
  generation_scene: string;
  review_rounds: number;
  manual_review_required: boolean;
  review_owner: 'human' | 'automatic' | null;
  resumable: boolean;
  apex_bindings: SiteAiApexBinding[];
  resolution: string | null;
  allowed_actions: SiteAiJobAction[];
}
export interface SiteAiJobDetail extends SiteAiJob {
  runtime_error: Record<string, unknown> | null;
  review_evidence?: {
    submission: { submission_reason?: string; task_context?: { apex_domain?: string; discovery_reason?: string } } | null;
    validation: { status: string; phase: string; validation_scope?: string; not_covered?: string[]; seconds?: number; sdk_calls?: Record<string, number>; error?: unknown } | null;
  };
}
export interface SiteAiCandidatePreview {
  state: 'not_started' | 'validating' | 'validated' | 'opening' | 'ready' | 'failed' | 'discarded';
  snapshot_id?: string;
  validated_at?: string;
  validation_origin?: 'submission' | 'revalidation';
  candidate_commit_oid: string;
  frontend_name?: string | null;
  frontend_url?: string;
  started_at?: string;
  error?: string;
  reason?: string;
  snapshot?: {
    backend: 'btrfs'; captured_at: string; creation_seconds: number;
    referenced_bytes: number; exclusive_bytes: number; exclusive_limit_bytes: number;
    measurement_error?: string;
  };
  trial?: {
    status: string;
    phase: string;
    seconds: number;
    stages: Record<string, Record<string, number>>;
    error: { type: string; message: string; traceback: string } | null;
  } | null;
}
export interface SiteAiJobsPayload {
  items: SiteAiJob[];
  has_more: boolean;
  next_cursor: string | null;
}
export interface SiteAiDiffPayload {
  candidate_commit_oid: string;
  base_commit_oid: string | null;
  total_bytes: number;
  content: string;
  encoding: 'utf-8';
  offset: number;
  content_bytes: number;
}
export interface SiteAiStartJobRequest {
  apex_domain_id: number;
  operation: SiteAiStartOperation;
  target_package_id?: number | null;
  instruction?: string;
}
export interface SiteAiJobReceipt {
  job_id: number;
  state: SiteAiJobState;
}

export interface SiteAiGlobalNotesReview {
  conflicted: boolean;
  revision: number;
  job_id: number;
  turn_id: string;
  diff: string;
}

export interface SiteAiGlobalNotesReviews {
  items: SiteAiGlobalNotesReview[];
}

export interface SiteAiGlobalNotesDecision {
  job_id: number;
  turn_id: string;
  decision: 'approved' | 'rejected';
}
