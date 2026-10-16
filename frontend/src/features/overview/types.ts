import type { DisplayCounts } from '@/shared/api/wire';

interface ReadinessSummary {
  status: string;
  reasons: string[];
}

export interface OperatorPayload {
  schema: {
    status: string;
    revision: string | null;
    expected_revision: string | null;
  };
  execution_readiness: ReadinessSummary;
  counts: DisplayCounts;
  site_ai: {
    packages: Array<{
      id: number;
      status: string;
      current_binding_count: number;
      pending_binding_count: number;
    }>;
  };
}
