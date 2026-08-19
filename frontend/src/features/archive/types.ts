import type { CaptureId } from '@/shared/api/wire';

export interface ArchiveUrlItem {
  kind: 'get' | 'post';
  id: number;
  url: string;
  request_content_type_code?: number;
}

export interface ArchiveUrlsPayload {
  items?: ArchiveUrlItem[];
  has_more?: boolean;
  next_cursor?: string | null;
}

export interface ArchiveCaptureItem {
  kind: 'get' | 'post';
  id: CaptureId;
  http_status?: number | null;
  final_url?: string | null;
  finished_at?: number | null;
  request_content_type?: string | null;
  request_body_digest?: string | null;
  request_body_size?: number | null;
}

export interface ArchiveHistoryPayload {
  items?: ArchiveCaptureItem[];
  has_more?: boolean;
  next_cursor?: string | null;
  timemap_url?: string;
}

export interface CaptureDetail {
  id?: CaptureId;
  kind?: 'get' | 'post' | string;
  final_url?: string | null;
  http_status?: number | null;
  captured_at?: number | null;
  [key: string]: unknown;
}
