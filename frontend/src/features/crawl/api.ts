import {
  getJson,
  patchJson,
  postJson,
  queryString,
} from '@/shared/api/client';
import { replayRenderHref, type CaptureId } from '@/shared/api/wire';
import type {
  CaptureDetail,
  CaptureExecuteResult,
  CrawlPlanItem,
  CrawlPlansPayload,
  CrawlPlanUpdateRequest,
  DomainCapturesPayload,
  DomainsPayload,
  ExecutionsPayload,
  FrontierPagePayload,
  FrontierSummaryPayload,
} from './types';

export const crawlKeys = {
  all: ['crawl'] as const,
  frontier: ['crawl', 'frontier'] as const,
  frontierPage: ['crawl', 'frontier', 'page'] as const,
  frontierSummary: ['crawl', 'frontier', 'summary'] as const,
  domains: ['crawl', 'domains'] as const,
  domainCaptures: (id: number | null) => ['crawl', 'domains', id, 'captures'] as const,
  plans: ['crawl', 'plans'] as const,
  executions: ['crawl', 'executions'] as const,
  trace: (target: unknown) => ['crawl', 'executions', 'trace', target] as const,
};

export const crawlApi = {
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
  captureDetail: (kind: string, id: CaptureId) =>
    getJson<CaptureDetail>(`/api/captures/${kind}/${id}`),
  frontierPage: (afterId?: number | null, limit = 50) =>
    getJson<FrontierPagePayload>(`/api/frontier/page${queryString({ after_url_id: afterId, limit })}`),
  frontierSummary: () => getJson<FrontierSummaryPayload>('/api/frontier/summary'),
  retryFrontier: (id: number) => postJson(`/api/frontier/${id}/retry`),
  suppressFrontier: (id: number, reason: string) =>
    postJson(`/api/frontier/${id}/suppress`, { reason }),
  domains: (cursor?: string | null, limit = 50) =>
    getJson<DomainsPayload>(`/api/domains${queryString({ cursor, limit })}`),
  domainCaptures: (id: number, cursor?: string | null, limit = 30) =>
    getJson<DomainCapturesPayload>(`/api/domains/${id}/captures${queryString({ cursor, limit })}`),
  updateDomainStatus: (id: number, status: string) =>
    postJson(`/api/domains/${id}/status`, { status }),
  executions: (cursor?: string | null, limit = 40) =>
    getJson<ExecutionsPayload>(`/api/executions/recent${queryString({ cursor, limit })}`),
  executionTrace: (kind: string, id: CaptureId) =>
    getJson<Record<string, unknown>>(`/api/executions/trace/${kind}/${id}`),
  plans: (afterId?: number | null, limit = 50) =>
    getJson<CrawlPlansPayload>(`/api/crawl-plans${queryString({ after_id: afterId, limit })}`),
  updatePlan: (id: number, payload: CrawlPlanUpdateRequest) =>
    patchJson<CrawlPlanItem>(`/api/crawl-plans/${id}`, payload),
  replayHref: replayRenderHref,
};
