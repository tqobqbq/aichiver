import type {
  CaptureExecuteResult,
  CaptureDetail,
  CapturesPayload,
  FrontierRunResult,
  FrontierSummaryPayload,
  GeneratedScriptsPayload,
  GeneratedScriptDiff,
  GeneratedScriptPreview,
  OperatorPayload,
  OverviewPayload,
  ReadinessPayload,
  SearchPayload,
  SiteAiGenerateResult,
  SiteAiPackagesPayload,
  SiteAiReviewPayload,
  SiteAiRewriteResult,
  TableRowsPayload,
  ArchiveHistoryPayload,
  ArchiveUrlsPayload,
  DomainsPayload,
  DomainCapturesPayload,
  ExecutionsPayload,
  FileContent,
  FilesPayload,
  FrontierPagePayload,
  CrawlPlansPayload,
  HumanLabelQueue,
  HumanLabelSpecs,
  HumanLabelHistoryPayload,
  LlmJob,
  LlmJobsPayload,
  SettingsPayload,
  TableSchemaPayload,
  TableStatsPayload,
  TablesPayload,
  SiteAiPackageFilesPayload,
  SiteAiPackageFilePayload,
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
  generatedScripts: () => getJson<GeneratedScriptsPayload>('/api/generated-scripts'),
  generatedScriptPreview: (name: string) => getJson<GeneratedScriptPreview>(`/api/generated-scripts/${encodeURIComponent(name)}/preview`),
  generatedScriptDiff: (name: string, other: string) => getJson<GeneratedScriptDiff>(`/api/generated-scripts/${encodeURIComponent(name)}/diff/${encodeURIComponent(other)}`),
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
  captureManifest: (kind: string, id: number) => getJson<Record<string, unknown>>(`/api/captures/${kind}/${id}/manifest`),
  captureDependencies: (kind: string, id: number) => getJson<Record<string, unknown>>(`/api/captures/${kind}/${id}/dependency-index`),
  captureDebug: (kind: string, id: number) => getJson<Record<string, unknown>>(`/api/captures/${kind}/${id}/debug-package`),

  captureExecute: (url: string, proxyUrl: string | null, request?: { method: 'get' | 'post'; body?: string; contentType?: string }) =>
    postJson<CaptureExecuteResult>('/api/captures/execute', {
      url,
      proxy_url: proxyUrl,
      ...(request?.method === 'post' ? { request_method: 'post', request_body: request.body ?? '', request_content_type: request.contentType ?? 'application/json' } : {}),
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

  files: () => getJson<FilesPayload>('/api/files'),
  fileContent: (target: string) => getJson<FileContent>(`/api/files/content${queryString({ target })}`),
  fileSave: (target: string, content: string, baseDigest: string) =>
    putJson<FileContent>('/api/files/content', { target, content, base_digest: baseDigest }),
  fileDiff: (target: string, candidate: string) => postJson<Record<string, unknown>>('/api/files/diff', { target, candidate }),
  llmJobs: (beforeId?: number | null) => getJson<LlmJobsPayload>(`/api/llm-jobs${queryString({ before_id: beforeId })}`),
  llmJobArtifact: (id: number, name: 'diff' | 'candidate') => getJson<{ content: string }>(`/api/llm-jobs/${id}/artifacts/${name}`),
  llmSubmit: (target: string, instruction: string) => postJson<LlmJob>('/api/llm-jobs', { target, instruction, submitted_by: 'operator' }),
  llmApply: (id: number) => postJson<LlmJob>(`/api/llm-jobs/${id}/apply`),
  llmReject: (id: number, note = '') => postJson<LlmJob>(`/api/llm-jobs/${id}/reject`, { note }),
  llmRetry: (id: number) => postJson<LlmJob>(`/api/llm-jobs/${id}/retry`),
  llmCancel: (id: number) => postJson<LlmJob>(`/api/llm-jobs/${id}/cancel`),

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

  siteAiPackages: (cursor?: string | null, status?: string | null, limit = 50) =>
    getJson<SiteAiPackagesPayload>(`/api/site-ai/packages${queryString({ cursor, status, limit })}`),
  siteAiReview: (packageId: number) => getJson<SiteAiReviewPayload>(`/api/site-ai/packages/${packageId}`),
  siteAiPackageFiles: (packageId: number) => getJson<SiteAiPackageFilesPayload>(`/api/site-ai/packages/${packageId}/files`),
  siteAiPackageFile: (packageId: number, path: string) => getJson<SiteAiPackageFilePayload>(`/api/site-ai/packages/${packageId}/files/${path.split('/').map(encodeURIComponent).join('/')}`),
  siteAiGenerate: (apexHostname: string) =>
    postJson<SiteAiGenerateResult>('/api/site-ai/generate', { apex_hostname: apexHostname }),
  siteAiInstruction: (packageId: number, instruction: string) =>
    postJson(`/api/site-ai/packages/${packageId}/instructions`, { instruction, reviewer: 'operator' }),
  siteAiRewrite: (packageId: number, instruction: string) =>
    postJson<SiteAiRewriteResult>(`/api/site-ai/packages/${packageId}/rewrite`, { instruction }),
  siteAiApprove: (packageId: number, reviewNote: string) =>
    postJson(`/api/site-ai/packages/${packageId}/approve`, { review_note: reviewNote }),
  siteAiReject: (packageId: number, reviewNote: string) =>
    postJson(`/api/site-ai/packages/${packageId}/reject`, { review_note: reviewNote }),
  siteAiProductionReview: (packageId: number, decision: 'continue' | 'freeze_and_rewrite', note: string) =>
    postJson(`/api/site-ai/packages/${packageId}/production-review`, { decision, note, reviewer: 'operator' }),
};
