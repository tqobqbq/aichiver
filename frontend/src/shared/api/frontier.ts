import { getJson, queryString } from './client';
import type { DisplayCounts } from './wire';

const frontierKey = ['crawl', 'frontier'] as const;

export const frontierKeys = {
  all: frontierKey,
  summary: [...frontierKey, 'summary'] as const,
};

export interface FrontierSummaryPayload {
  counts: DisplayCounts;
  sweep: {
    persisted_cursor: number;
    sweep_started_at: number;
    fixed_tail: number;
    threshold_round: number;
    urgency_policy_state: string;
  } | null;
}

export const frontierApi = {
  // The sweep round is always live; `recompute` additionally asks the backend
  // to measure the display counts again instead of serving its short cache.
  summary: (recompute = false) =>
    getJson<FrontierSummaryPayload>(`/api/frontier/summary${queryString({ refresh: recompute ? 'true' : null })}`),
};
