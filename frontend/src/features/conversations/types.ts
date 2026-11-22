import type { SiteAiJobDetail, SiteAiJobState } from '@/features/site_ai/types';

export interface ConversationSummary {
  conversation_id: number;
  title: string;
  package_id: number | null;
  apex_hostname: string | null;
  source: 'manual' | 'automatic';
  state: SiteAiJobState | null;
  scene: string | null;
  updated_at: string | null;
  provider: string | null;
  model: string | null;
  preview: string | null;
}

export interface ConversationPage {
  items: ConversationSummary[];
  has_more: boolean;
  next_cursor: string | null;
}

export interface UserMessage {
  id: number;
  job_id: number;
  content: string;
  created_at: string;
}

export interface AuditSession {
  llm_job_id: number | null;
  session_id: string;
  job_id: number;
  phase: string | null;
  scene: string | null;
  state: string;
  provider: string | null;
  model: string | null;
  started_at: string | null;
  updated_at: string | null;
  event_bytes: number;
  files: { name: string; size: number }[];
  usage: Record<string, unknown>;
}

export interface ConversationDetail extends ConversationSummary {
  jobs: SiteAiJobDetail[];
  messages: UserMessage[];
  messages_has_more: boolean;
  messages_next_cursor: string | null;
  sessions: AuditSession[];
  can_send: boolean;
  busy_reason: string | null;
  waiting_calls: Record<string, unknown>[];
}

export interface MessagePage {
  items: UserMessage[];
  has_more: boolean;
  next_cursor: string | null;
}

export interface EventBlock {
  kind: 'message' | 'prompt' | 'tool' | 'reasoning' | 'status';
  role?: 'assistant' | 'user';
  text?: string;
  tool_id?: string;
  message_id?: string;
  block_index?: number;
  source_text?: string;
  name?: string;
  input?: unknown;
  output?: unknown;
  status?: string;
  elapsed_seconds?: number | null;
  exit_code?: number | null;
  prompt_kind?: 'full' | 'delta';
  attempt?: number;
  resumed?: boolean;
}

export interface AuditEvent {
  id: string;
  offset: number;
  next_offset: number;
  created_at: string | null;
  turn: number | null;
  phase: string | null;
  scene: string | null;
  type: string;
  blocks: EventBlock[];
  raw: Record<string, unknown>;
}

export interface EventPage {
  items: AuditEvent[];
  offset: number;
  next_offset: number;
  has_more: boolean;
  active: boolean;
}

export interface AuditFilePage {
  name: string;
  content: string;
  offset: number;
  content_bytes: number;
  total_bytes: number;
  encoding: 'utf-8';
}

export interface ConversationReceipt {
  conversation_id: number;
  job_id: number;
  state: SiteAiJobState;
}

export interface ConversationFilters {
  package_id?: number;
  state?: string;
  scene?: string;
}

export interface SendMessage {
  instruction: string;
  expected_job_id: number;
  expected_candidate_commit_oid?: string;
  expected_review_epoch?: number;
}
