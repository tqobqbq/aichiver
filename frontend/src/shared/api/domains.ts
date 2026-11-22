import { deleteJson, getJson, queryString } from './client';
import { useCursorList } from '@/shared/lib/pagination';
import type { ListParams, RecordPage } from '@/shared/lib/recordList';

export const domainKeys = {
  all: ['domains'] as const,
  full: ['domains', 'full'] as const,
};

export interface DomainItem {
  id: number;
  apex_hostname: string;
  status: string;
  site_ai_package_id: number;
  pending_site_ai_package_id: number | null;
  site_ai_package_waiting: boolean;
  site_ai_package_has_writer: boolean;
  blacklisted: boolean;
  route_state: 'ready' | 'waiting' | 'modifying' | 'unavailable';
  success_count: number;
  failure_count: number;
  automatic_authoring_count: number;
  score: number;
  next_threshold: number | null;
}

export interface FullDomainItem {
  id: number;
  hostname: string;
  subdomain: string | null;
  apex_domain_id: number;
  apex_hostname: string;
  site_ai_package_id: number;
  status: string;
}

interface DomainsPayload {
  items: DomainItem[];
  has_more: boolean;
  next_cursor: string | null;
}

export const domainsApi = {
  list: (params: Partial<ListParams> = {}, signal?: AbortSignal) =>
    getJson<DomainsPayload>(`/api/domains${queryString({ ...params })}`, signal),
  full: (params: ListParams, signal?: AbortSignal) =>
    getJson<RecordPage<FullDomainItem>>(`/api/domains/full${queryString({ ...params })}`, signal),
  unblacklist: (id: number) => deleteJson<{ id: number; blacklisted: boolean }>(`/api/domains/${id}/blacklist`),
};

const domainKey = (item: DomainItem) => String(item.id);

export const useDomainList = () => useCursorList({
  queryKey: domainKeys.all,
  fetchPage: (cursor: string | null) => domainsApi.list({ cursor, limit: 50 }),
  itemKey: domainKey,
});
