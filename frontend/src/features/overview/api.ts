import { getJson, queryString } from '@/shared/api/client';
import type { OperatorPayload } from './types';

export const overviewKeys = {
  all: ['overview'] as const,
  operator: ['overview', 'operator'] as const,
};

export const overviewApi = {
  // `recompute` asks the backend to measure display counts again instead of
  // serving its short-lived cache; live readiness is always read fresh.
  operator: (recompute = false) =>
    getJson<OperatorPayload>(`/api/overview/operator${queryString({ refresh: recompute ? 'true' : null })}`),
};
