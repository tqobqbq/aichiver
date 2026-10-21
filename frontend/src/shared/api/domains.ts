import { getJson, queryString } from './client';

export const domainKeys = {
  all: ['domains'] as const,
};

export interface DomainItem {
  id: number;
  apex_hostname: string;
  status: string;
  site_ai_package_id: number;
  pending_site_ai_package_id: number | null;
  site_ai_package_waiting: boolean;
  route_state: 'ready' | 'waiting' | 'modifying' | 'unavailable';
  success_count: number;
  failure_count: number;
  automatic_authoring_count: number;
  score: number;
  next_threshold: number | null;
}

interface DomainsPayload {
  items: DomainItem[];
  has_more: boolean;
  next_cursor: string | null;
}

export const domainsApi = {
  list: (cursor?: string | null, limit = 50) =>
    getJson<DomainsPayload>(`/api/domains${queryString({ cursor, limit })}`),
};
