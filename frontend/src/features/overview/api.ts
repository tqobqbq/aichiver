import { getJson } from '@/shared/api/client';
import type { OperatorPayload } from './types';

export const overviewKeys = {
  all: ['overview'] as const,
  operator: ['overview', 'operator'] as const,
};

export const overviewApi = {
  operator: () => getJson<OperatorPayload>('/api/overview/operator'),
};
