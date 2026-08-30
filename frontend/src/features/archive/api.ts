import { getJson, queryString } from '@/shared/api/client';
import type { CaptureId } from '@/shared/api/wire';
import type { ArchiveHistoryPayload, ArchiveUrlsPayload } from './types';

export const archiveKeys = {
  all: ['archive'] as const,
  urls: (search: unknown) => ['archive', 'urls', search] as const,
  history: (url: string | null, kind: string) => ['archive', 'history', url, kind] as const,
  capture: (kind?: string, id?: CaptureId) => ['archive', 'capture', kind, id] as const,
};

export const archiveApi = {
  urls: (options: Record<string, string | number | null | undefined>) =>
    getJson<ArchiveUrlsPayload>(`/api/archive/urls${queryString(options)}`),
  history: (options: Record<string, string | number | null | undefined>) =>
    getJson<ArchiveHistoryPayload>(`/api/archive/history${queryString(options)}`),
};
