interface ReadinessSummary {
  status?: string;
  reasons?: string[];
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
