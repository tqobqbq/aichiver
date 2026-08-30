import { getJson } from './client';

const frontierKey = ['crawl', 'frontier'] as const;

export const frontierKeys = {
  all: frontierKey,
  summary: [...frontierKey, 'summary'] as const,
};

interface FrontierSummaryPayload {
  eligible_count?: number;
  sweep?: { persisted_cursor?: number };
}

export const frontierApi = {
  summary: () => getJson<FrontierSummaryPayload>('/api/frontier/summary'),
};
