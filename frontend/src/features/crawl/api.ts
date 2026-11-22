import {
  getJson,
  patchJson,
  postJson,
  queryString,
} from '@/shared/api/client';
import type { SweepSnapshot } from '@/shared/api/frontier';
import type { DisplayCounts } from '@/shared/api/wire';
import type { ListParams } from '@/shared/lib/recordList';
import type {
  CaptureExecuteResult,
  CrawlPlanItem,
  CrawlPlansPayload,
  CrawlPlanUpdateRequest,
  FrontierPagePayload,
} from './types';

export interface FrontierLaneStatus {
  queue_size: number;
  in_flight_count: number;
  exhausted?: boolean;
}

export interface FrontierRunnerStatus {
  new_lane: FrontierLaneStatus;
  recrawl_lane: FrontierLaneStatus;
}

/** Discovery decisions since the service started: reasons (percentile, keyword, random, pruned, cold, ...) and tier_t1..t3. */
export type FrontierDecisionCounts = Record<string, number>;

export interface FrontierSummaryPayload {
  counts: DisplayCounts;
  sweep: SweepSnapshot | null;
  runner: FrontierRunnerStatus | null;
  decisions: FrontierDecisionCounts;
}

export const crawlKeys = {
  all: ['crawl'] as const,
  frontier: ['crawl', 'frontier'] as const,
  frontierSummary: ['crawl', 'frontier', 'summary'] as const,
  frontierPage: ['crawl', 'frontier', 'page'] as const,
  plans: ['crawl', 'plans'] as const,
  captureRequest: (id: number | null) => ['crawl', 'capture-requests', id] as const,
};

export const crawlApi = {
  frontierSummary: (recompute = false) =>
    getJson<FrontierSummaryPayload>(`/api/frontier/summary${queryString({ refresh: recompute ? 'true' : null })}`),
  captureRequest: (id: number) =>
    getJson<CaptureExecuteResult>(`/api/archive/capture-requests/${id}`),
  capture: (
    url: string,
    proxyUrl: string | null,
    request: { method: 'get' | 'post'; body: string; contentType: string },
  ) => postJson<CaptureExecuteResult>('/api/archive/captures', {
    url,
    method: request.method,
    proxy_url: proxyUrl,
    ...(request.method === 'post'
      ? { body: request.body, content_type: request.contentType }
      : {}),
  }),
  frontierPage: ({ cursor, ...params }: Partial<ListParams<number>> = {}, signal?: AbortSignal) =>
    getJson<FrontierPagePayload>(`/api/frontier/page${queryString({ ...params, before_url_id: cursor })}`, signal),
  retryFrontier: (id: number) => postJson<{ url_id: number; queued: boolean }>(`/api/frontier/${id}/retry`),
  suppressFrontier: (id: number, reason: string) =>
    postJson(`/api/frontier/${id}/suppress`, { reason }),
  updateDomainStatus: (id: number, status: string) =>
    postJson(`/api/domains/${id}/status`, { status }),
  plans: ({ cursor, ...params }: Partial<ListParams<number>> = {}, signal?: AbortSignal) =>
    getJson<CrawlPlansPayload>(`/api/crawl-plans${queryString({ ...params, before_id: cursor })}`, signal),
  updatePlan: (id: number, payload: CrawlPlanUpdateRequest) =>
    patchJson<CrawlPlanItem>(`/api/crawl-plans/${id}`, payload),
};
