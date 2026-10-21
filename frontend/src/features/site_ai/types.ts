export interface SiteAiAuthoringPolicy {
  success_weight: number;
  failure_weight: number;
  thresholds: string;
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
  has_more: boolean;
  next_offset: number | null;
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
  has_more: boolean;
  next_offset: number | null;
}
interface SiteAiBinaryFile extends SiteAiFileItem {
  type: 'bytes';
  has_more: false;
  next_offset: null;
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
  | 'publishing'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'rejected';
export interface SiteAiDeleteReceipt {
  package_id: number;
  deleted: true;
}
export type SiteAiReviewAction = 'modify' | 'reject' | 'accept';
type SiteAiJobAction = SiteAiReviewAction | 'cancel' | 'resume';
export interface SiteAiPackageSummary {
  id: number;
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
  apex_hostname: string;
  apex_domain_id: number | null;
  /** The apex's package when the candidate was submitted; null when the apex did not exist. */
  from_package_id: number | null;
}
export interface SiteAiJob {
  job_id: number;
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
  apex_bindings: SiteAiApexBinding[];
  resolution: string | null;
  allowed_actions: SiteAiJobAction[];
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
  has_more: boolean;
  next_offset: number | null;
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
  changed: boolean;
}
