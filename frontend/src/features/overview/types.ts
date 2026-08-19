import type { CaptureId } from '@/shared/api/wire';

interface ReadinessSummary {
  profile?: string;
  plane?: 'execution';
  status?: string;
  reasons?: string[];
}

export type RuntimePlane = 'execution' | 'learning' | 'governance' | 'authoring';

export interface RuntimeSlotStatus {
  plane?: RuntimePlane;
  state?: string;
  available?: boolean;
  ready?: boolean;
  degraded?: boolean;
  disabled?: boolean;
  error_kind?: string | null;
}

export interface RuntimeSlotsPayload {
  profile?: string;
  execution?: RuntimeSlotStatus;
  learning?: RuntimeSlotStatus;
  governance?: RuntimeSlotStatus;
  authoring?: RuntimeSlotStatus;
}

export interface AuthoringPreflightPayload {
  status?: string;
  reasons?: string[];
  provider?: {
    status?: string;
    provider_name?: string | null;
    transport?: string | null;
    reason?: string | null;
  };
}

export interface ReadinessPayload {
  execution_readiness?: ReadinessSummary;
  runtime_slots?: RuntimeSlotsPayload;
  authoring_preflight?: AuthoringPreflightPayload;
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

export interface OperatorPayload {
  schema?: {
    status?: string;
    revision?: string | null;
    expected_revision?: string | null;
  };
  execution_readiness?: ReadinessSummary;
  runtime?: {
    status?: string;
    items?: Array<{ primary?: string; secondary?: string; status?: string }>;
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
    packages?: Array<{
      id: number;
      status: string;
      current_binding_count: number;
      pending_binding_count: number;
    }>;
  };
}

export interface FrontierSummaryPayload {
  eligible_count?: number;
  failed_count?: number;
  suppressed_count?: number;
  total_count?: number;
  sweep?: { persisted_cursor?: number };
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
