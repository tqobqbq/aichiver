import { getJson, queryString } from '@/shared/api/client';
import type { ArchiveUrlsPayload } from './types';
import type { RecordPage } from '@/shared/lib/recordList';
import type { ArchiveCaptureItem } from './types';

export const archiveKeys = {
  all: ['archive'] as const,
  urls: (search: unknown) => ['archive', 'urls', search] as const,
  captures: (filters: unknown) => ['archive', 'captures', filters] as const,
};

export const archiveApi = {
  urls: (options: Record<string, string | number | null | undefined>, signal?: AbortSignal) =>
    getJson<ArchiveUrlsPayload>(`/api/archive/urls${queryString(options)}`, signal),
  captures: (options: Record<string, string | number | null | undefined>, signal?: AbortSignal) =>
    getJson<RecordPage<ArchiveCaptureItem>>(`/api/archive/captures${queryString(options)}`, signal),
};
