import type {
  CaptureExecuteResult,
  CaptureDetail,
  CapturesPayload,
  FrontierRunResult,
  FrontierSummaryPayload,
  OperatorPayload,
  OverviewPayload,
  ReadinessPayload,
  SearchPayload,
  SiteAiDiffPayload,
  SiteAiFilePayload,
  SiteAiFilesPayload,
  SiteAiJob,
  SiteAiJobReceipt,
  SiteAiJobsPayload,
  SiteAiPackageSummary,
  SiteAiPackagesPayload,
  SiteAiPackageStatus,
  SiteAiReviewAction,
  SiteAiStartJobRequest,
  TableRowsPayload,
  ArchiveHistoryPayload,
  ArchiveUrlsPayload,
  DomainsPayload,
  DomainCapturesPayload,
  ExecutionsPayload,
  FrontierPagePayload,
  CrawlPlansPayload,
  HumanLabelQueue,
  HumanLabelSpecs,
  HumanLabelHistoryPayload,
  SettingsPayload,
  TableSchemaPayload,
  TableStatsPayload,
  TablesPayload,
  TopicLabelHistoryPayload,
  TopicReviewQueuePayload,
} from './types';

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, statusText: string, detail: string) {
    super(detail ? `${status} ${statusText}: ${detail}` : `${status} ${statusText}`);
    this.name = 'ApiError';
    this.status = status;
  }
}

const parseErrorDetail = (raw: string): string => {
  if (!raw) {
    return '';
  }
  try {
    const parsed: unknown = JSON.parse(raw);
    if (parsed && typeof parsed === 'object' && 'detail' in parsed) {
      const detail = (parsed as { detail: unknown }).detail;
      if (typeof detail === 'string') return detail;
      if (detail && typeof detail === 'object') {
        const payload = detail as { message?: unknown; reason?: unknown; error_kind?: unknown; next_action?: unknown };
        const message = typeof payload.message === 'string' ? payload.message : '';
        const reason = typeof payload.reason === 'string' ? payload.reason : '';
        const kind = typeof payload.error_kind === 'string' ? payload.error_kind : '';
        const action = typeof payload.next_action === 'string' ? payload.next_action : '';
        if (message || reason || kind) return [message || reason || 'Request failed.', message && reason && `[${reason}]`, kind && `(${kind})`, action && `Next: ${action}`].filter(Boolean).join(' ');
      }
      return JSON.stringify(detail);
    }
  } catch {
    // Not JSON; fall through to the raw text.
  }
  return raw;
};

export const request = async <T>(url: string, init?: RequestInit): Promise<T> => {
  const response = await fetch(url, {
    ...init,
    headers: {
      accept: 'application/json',
      ...(init?.body ? { 'content-type': 'application/json' } : {}),
      ...init?.headers,
    },
  });
  if (!response.ok) {
    const detail = parseErrorDetail(await response.text().catch(() => ''));
    throw new ApiError(response.status, response.statusText, detail);
  }
  return (await response.json()) as T;
};

const getJson = <T>(url: string): Promise<T> => request<T>(url);
const getNoStoreJson = <T>(url: string): Promise<T> => request<T>(url, { cache: 'no-store' });

const postJson = <T>(url: string, payload: unknown = {}): Promise<T> =>
  request<T>(url, { method: 'POST', body: JSON.stringify(payload) });

const putJson = <T>(url: string, payload: unknown): Promise<T> =>
  request<T>(url, { method: 'PUT', body: JSON.stringify(payload) });

const deleteJson = <T>(url: string): Promise<T> => request<T>(url, { method: 'DELETE' });

const queryString = (values: Record<string, string | number | null | undefined>): string => {
  const query = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => {
    if (value !== null && value !== undefined && value !== '') query.set(key, String(value));
  });
  const encoded = query.toString();
  return encoded ? `?${encoded}` : '';
};

export const replayRenderHref = (timestamp: number, originalUrl: string): string =>
  `/render/${timestamp}/${originalUrl}`;

export const api = {
  readiness: () => getJson<ReadinessPayload>('/api/readiness'),
  overview: () => getJson<OverviewPayload>('/api/overview'),
  operator: () => getJson<OperatorPayload>('/api/overview/operator'),
  frontierSummary: () => getJson<FrontierSummaryPayload>('/api/frontier/summary'),
  captures: () => getJson<CapturesPayload>('/api/captures'),
  search: (query: string) => getJson<SearchPayload>(`/api/search?q=${encodeURIComponent(query)}`),
  tables: () => getJson<TablesPayload>('/api/tables'),
  tableRows: (name: string, options: { limit?: number; cursor?: string | null; sortBy?: string; sortDir?: string; filterColumn?: string; filterOp?: string; filterValue?: string } = {}) =>
    getJson<TableRowsPayload>(`/api/tables/${encodeURIComponent(name)}${queryString({
      limit: options.limit ?? 50,
      cursor: options.cursor,
      sort_by: options.sortBy,
      sort_dir: options.sortDir,
      filter_column: options.filterColumn,
      filter_op: options.filterOp,
      filter_value: options.filterValue,
    })}`),
  tableStats: () => getJson<TableStatsPayload>('/api/tables/stats'),
  tableSchema: (name: string) => getJson<TableSchemaPayload>(`/api/tables/${encodeURIComponent(name)}/schema`),

  archiveUrls: (options: Record<string, string | number | null | undefined>) =>
    getJson<ArchiveUrlsPayload>(`/api/archive/urls${queryString(options)}`),
  archiveHistory: (options: Record<string, string | number | null | undefined>) =>
    getJson<ArchiveHistoryPayload>(`/api/archive/history${queryString(options)}`),
  captureDetail: (kind: string, id: number) => getJson<CaptureDetail>(`/api/captures/${kind}/${id}`),

  captureExecute: (url: string, proxyUrl: string | null, request?: { method: 'get' | 'post'; body?: string; contentType?: string }) =>
    postJson<CaptureExecuteResult>('/api/archive/captures', {
      url,
      method: request?.method ?? 'get',
      proxy_url: proxyUrl,
      ...(request?.method === 'post' ? { body: request.body ?? '', content_type: request.contentType ?? 'application/json' } : {}),
    }),
  frontierRunNext: (proxyUrl: string | null) =>
    postJson<FrontierRunResult>('/api/frontier/run-next', { proxy_url: proxyUrl }),
  frontierPage: (afterId?: number | null, limit = 50) =>
    getJson<FrontierPagePayload>(`/api/frontier/page${queryString({ after_url_id: afterId, limit })}`),
  frontierRetry: (id: number) => postJson(`/api/frontier/${id}/retry`),
  frontierSuppress: (id: number, reason: string) => postJson(`/api/frontier/${id}/suppress`, { reason }),
  domains: (cursor?: string | null, limit = 50) =>
    getJson<DomainsPayload>(`/api/domains${queryString({ cursor, limit })}`),
  domainCaptures: (id: number, cursor?: string | null, limit = 30) =>
    getJson<DomainCapturesPayload>(`/api/domains/${id}/captures${queryString({ cursor, limit })}`),
  domainStatus: (id: number, status: string) => postJson(`/api/domains/${id}/status`, { status }),
  executions: (cursor?: string | null, limit = 40) =>
    getJson<ExecutionsPayload>(`/api/executions/recent${queryString({ cursor, limit })}`),
  executionTrace: (kind: string, id: number) => getJson<Record<string, unknown>>(`/api/executions/trace/${kind}/${id}`),
  crawlPlans: (afterId?: number | null, limit = 50) => getJson<CrawlPlansPayload>(`/api/crawl-plans${queryString({ after_id: afterId, limit })}`),
  crawlPlanStatus: (id: number, status: 'active' | 'paused') => postJson(`/api/crawl-plans/${id}/status`, { status }),

  humanLabelSpecs: () => getJson<HumanLabelSpecs>('/api/human-labels/specs'),
  humanLabelQueue: (kind: string, subjectKind: string, afterId?: number | null) =>
    getJson<HumanLabelQueue>(`/api/human-labels/queue${queryString({ kind, subject_kind: subjectKind, after_id: afterId })}`),
  humanLabel: (payload: Record<string, unknown>) => postJson('/api/human-labels', payload),
  humanLabelHistory: (kind: string, subjectKind: string, subjectId: number, beforeId?: number | null) =>
    getJson<HumanLabelHistoryPayload>(`/api/human-labels/history${queryString({ kind, subject_kind: subjectKind, subject_id: subjectId, before_id: beforeId })}`),
  topicReviewQueue: (cursor?: string | null, limit = 25) =>
    getJson<TopicReviewQueuePayload>(`/api/topic-review/queue${queryString({ cursor, limit })}`),
  topicLabelHistory: (urlId: number, cursor?: string | null) =>
    getJson<TopicLabelHistoryPayload>(`/api/topic-review/labels/${urlId}/history${queryString({ cursor })}`),
  topicLabel: (urlId: number, label: string, evidence?: Record<string, unknown>) =>
    postJson('/api/topic-review/labels', { url_id: urlId, label, reviewer: 'operator', evidence }),

  settings: () => getJson<SettingsPayload>('/api/settings'),
  settingSave: (key: string, value: unknown) => putJson(`/api/settings/${encodeURIComponent(key)}`, { value, updated_by: 'operator' }),
  settingReset: (key: string) => deleteJson(`/api/settings/${encodeURIComponent(key)}`),

  siteAiPackages: (cursor?: string | null, status?: SiteAiPackageStatus | null, limit = 50) =>
    getNoStoreJson<SiteAiPackagesPayload>(`/api/site-ai/packages${queryString({ cursor, status, limit })}`),
  siteAiPackage: (packageId: number) => getNoStoreJson<SiteAiPackageSummary>(`/api/site-ai/packages/${packageId}`),
  siteAiPackageFiles: (packageId: number, offset = 0, limit = 100) =>
    getNoStoreJson<SiteAiFilesPayload>(`/api/site-ai/packages/${packageId}/files${queryString({ offset, limit })}`),
  siteAiPackageFile: (packageId: number, path: string, offset = 0, limit = 65_536) =>
    getNoStoreJson<SiteAiFilePayload>(`/api/site-ai/packages/${packageId}/files/${path.split('/').map(encodeURIComponent).join('/')}${queryString({ offset, limit })}`),
  siteAiJobs: (cursor?: string | null, limit = 50) =>
    getNoStoreJson<SiteAiJobsPayload>(`/api/site-ai/jobs${queryString({ cursor, limit })}`),
  siteAiJob: (jobId: number) => getNoStoreJson<SiteAiJob>(`/api/site-ai/jobs/${jobId}`),
  siteAiStartJob: (payload: SiteAiStartJobRequest) =>
    postJson<SiteAiJobReceipt>('/api/site-ai/jobs', payload),
  siteAiJobDiff: (jobId: number, candidateDigest: string, offset = 0, limit = 65_536) =>
    getNoStoreJson<SiteAiDiffPayload>(`/api/site-ai/jobs/${jobId}/candidate/diff${queryString({ candidate_digest: candidateDigest, offset, limit })}`),
  siteAiCandidateFiles: (jobId: number, candidateDigest: string, offset = 0, limit = 100) =>
    getNoStoreJson<SiteAiFilesPayload>(`/api/site-ai/jobs/${jobId}/candidate/files${queryString({ candidate_digest: candidateDigest, offset, limit })}`),
  siteAiCandidateFile: (jobId: number, candidateDigest: string, path: string, offset = 0, limit = 65_536) =>
    getNoStoreJson<SiteAiFilePayload>(`/api/site-ai/jobs/${jobId}/candidate/files/${path.split('/').map(encodeURIComponent).join('/')}${queryString({ candidate_digest: candidateDigest, offset, limit })}`),
  siteAiReviewJob: (jobId: number, action: SiteAiReviewAction, expectedDigest: string | null, expectedReviewEpoch: number, instruction?: string) =>
    postJson<SiteAiJobReceipt>(`/api/site-ai/jobs/${jobId}/review`, {
      action,
      expected_candidate_digest: expectedDigest,
      expected_review_epoch: expectedReviewEpoch,
      ...(instruction ? { instruction } : {}),
    }),
  siteAiCancelJob: (jobId: number) => postJson<SiteAiJobReceipt>(`/api/site-ai/jobs/${jobId}/cancel`),
  siteAiDeletePackage: (packageId: number, replacements: Record<string, number> = {}) =>
    postJson<SiteAiJobReceipt>(`/api/site-ai/packages/${packageId}/delete`, { replacements }),
};
