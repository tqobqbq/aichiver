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
interface SiteAiFilePage extends SiteAiFileItem {
  type: 'text' | 'bytes';
  content: string;
  encoding: 'utf-8' | 'base64';
  offset: number;
  content_bytes: number;
  has_more: boolean;
  next_offset: number | null;
}
export interface SiteAiCandidateFilePayload extends SiteAiFilePage {
  candidate_commit_oid: string;
}
export interface SiteAiPackageFilePayload extends SiteAiFilePage {
  current_commit_oid: string | null;
}
export type SiteAiFilePayload = SiteAiCandidateFilePayload | SiteAiPackageFilePayload;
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
  current_commit_oid: string | null;
  current_binding_count: number;
  pending_binding_count: number;
}
export interface SiteAiPackagesPayload {
  items: SiteAiPackageSummary[];
  has_more: boolean;
  next_cursor: string | null;
}
export interface SiteAiJob {
  job_id: number;
  apex_domain_id: number | null;
  target_package_id: number | null;
  operation: SiteAiWorkflowOperation;
  state: SiteAiJobState;
  review_instruction: string | null;
  candidate_commit_oid: string | null;
  claim_epoch: number;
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

export interface SiteAiKnowledgeProposalTopic {
  candidate_path: string;
  candidate_sha256: string;
  content: string;
  suggested_approved_path: string;
  expected_approved_sha256: string | null;
  promoted: boolean;
}

export interface SiteAiKnowledgeProposal {
  profile: 'aichiver-site-ai-knowledge-proposal-v1';
  job_id: number;
  apex_domain_id: number;
  candidate_commit_oid: string;
  review_epoch: number;
  manifest_sha256: string;
  captured_at: string;
  topics: SiteAiKnowledgeProposalTopic[];
  requires_explicit_promotion: true;
}

export interface SiteAiKnowledgePromotionRequest {
  apex_domain_id: number;
  candidate_commit_oid: string;
  review_epoch: number;
  manifest_sha256: string;
  candidate_path: string;
  candidate_sha256: string;
  approved_path: string;
  reviewed_content: string;
  expected_approved_sha256: string | null;
  reviewed_generic_attestation: true;
}

export interface SiteAiKnowledgePromotionReceipt {
  profile: 'aichiver-site-ai-knowledge-promotion-v1';
  promoted_at: string;
  job_id: number;
  apex_domain_id: number;
  candidate_commit_oid: string;
  review_epoch: number;
  manifest_sha256: string;
  candidate_path: string;
  candidate_sha256: string;
  approved_path: string;
  previous_approved_sha256: string | null;
  approved_sha256: string;
  approved_bytes: number;
  reviewed_generic_attestation: true;
}
