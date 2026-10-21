import {
  getJson,
  patchJson,
  postJson,
  queryString,
} from '@/shared/api/client';
import { frontierKeys } from '@/shared/api/frontier';
import type {
  CaptureExecuteResult,
  CrawlPlanItem,
  CrawlPlansPayload,
  CrawlPlanUpdateRequest,
  DomainCapturesPayload,
  FrontierPagePayload,
} from './types';

export const crawlKeys = {
  all: ['crawl'] as const,
  frontierPage: [...frontierKeys.all, 'page'] as const,
  domainCaptures: (id: number | null) => ['crawl', 'domains', id, 'captures'] as const,
  plans: ['crawl', 'plans'] as const,
};

export const crawlApi = {
  captureRequest: (id: number) =>
    getJson<CaptureExecuteResult>(`/api/archive/capture-requests/${id}`),
  capture: (
    url: string,
    proxyUrl: string | null,
    request?: { method: 'get' | 'post'; body?: string; contentType?: string },
  ) => postJson<CaptureExecuteResult>('/api/archive/captures', {
    url,
    method: request?.method ?? 'get',
    proxy_url: proxyUrl,
    ...(request?.method === 'post'
      ? { body: request.body ?? '', content_type: request.contentType ?? 'application/json' }
      : {}),
  }),
  frontierPage: (afterId?: number | null, limit = 50) =>
    getJson<FrontierPagePayload>(`/api/frontier/page${queryString({ after_url_id: afterId, limit })}`),
  retryFrontier: (id: number) => postJson(`/api/frontier/${id}/retry`),
  suppressFrontier: (id: number, reason: string) =>
    postJson(`/api/frontier/${id}/suppress`, { reason }),
  domainCaptures: (id: number, cursor?: string | null, limit = 30) =>
    getJson<DomainCapturesPayload>(`/api/domains/${id}/captures${queryString({ cursor, limit })}`),
  updateDomainStatus: (id: number, status: string) =>
    postJson(`/api/domains/${id}/status`, { status }),
  plans: (afterId?: number | null, limit = 50) =>
    getJson<CrawlPlansPayload>(`/api/crawl-plans${queryString({ after_id: afterId, limit })}`),
  updatePlan: (id: number, payload: CrawlPlanUpdateRequest) =>
    patchJson<CrawlPlanItem>(`/api/crawl-plans/${id}`, payload),
};
