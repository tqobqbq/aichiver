import type { DisplayCounts } from '@/shared/api/wire';

export interface OperatorPayload {
  db_schema: {
    status: string;
    current_revision: string | null;
    expected_revision: string;
    reasons: string[];
  };
  execution_readiness: { reasons: string[] };
  authoring_preflight: { status: string; reasons: string[] };
  runtime: {
    package_runtime: {
      closed: boolean;
      cell_target: number;
      active_count: number;
      blocked_package_ids: number[];
      runs: Array<{
        run_id: string;
        package_id: number;
        entry: string;
        function_name: string;
        url: string | null;
        state: string;
        pid: number | null;
      }>;
    };
  };
  counts: DisplayCounts;
}
