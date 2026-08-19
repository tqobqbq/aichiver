import { getJson, queryString } from '@/shared/api/client';
import type {
  ExecutionsPayload,
  FrontierSummaryPayload,
  OperatorPayload,
  ReadinessPayload,
} from './types';

export const overviewKeys = {
  all: ['overview'] as const,
  readiness: ['overview', 'readiness'] as const,
  operator: ['overview', 'operator'] as const,
  frontier: ['overview', 'frontier'] as const,
  executions: ['overview', 'executions'] as const,
};

export const overviewApi = {
  readiness: () => getJson<ReadinessPayload>('/api/readiness'),
  operator: () => getJson<OperatorPayload>('/api/overview/operator'),
  frontier: () => getJson<FrontierSummaryPayload>('/api/frontier/summary'),
  executions: (cursor?: string | null, limit = 40) =>
    getJson<ExecutionsPayload>(`/api/executions/recent${queryString({ cursor, limit })}`),
};
