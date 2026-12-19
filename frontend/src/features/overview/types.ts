import type { DisplayCounts } from '@/shared/api/wire';

/** One block of consecutive labels: what the page model expected of the labeled pages against what the labels said. */
export interface LabelCensusBlock {
  first_label: number;
  labels: number;
  missed_positives: number;
  false_alarms: number;
  unbiased_labels: number;
  unbiased_log_loss: number | null;
  verify_labels: number;
  verify_precision: number | null;
}

export interface OperatorPayload {
  execution_readiness: { status: string; reasons: string[] };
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
    learning: {
      state: string;
      model: {
        labels: number;
        reference_pages: number;
        reference_mode?: string;
        target_counts: { direct: number; strong_given_direct: number; discovery: number };
        delta_w?: number;
        sparse_active?: boolean;
        census: LabelCensusBlock[];
      } | null;
      sampling?: {
        rate: number;
        min_rate?: number;
        current_rate?: number;
        warm_selected: number;
        warm_labels: number;
      } | null;
    };
  };
  counts: DisplayCounts;
}
