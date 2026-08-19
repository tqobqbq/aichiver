export interface DomainItem {
  id: number;
  apex_hostname: string;
  site_ai_package_id: number;
  pending_site_ai_package_id: number | null;
  site_ai_package_waiting: boolean;
}
export interface DomainsPayload {
  items?: DomainItem[];
  has_more?: boolean;
  next_cursor?: string | null;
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
export interface SiteAiJobsPayload {
  items?: SiteAiJob[];
  has_more?: boolean;
  next_cursor?: string | null;
}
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
export interface SiteAiJobReceipt { job_id: number; state?: string }
