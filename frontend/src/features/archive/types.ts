import type { CaptureId } from '@/shared/api/wire';

export interface ArchiveUrlItem {
  kind: 'get' | 'post';
  id: number;
  url: string;
  request_content_type?: string;
  capture_id: CaptureId;
  finished_at: number;
  http_status: number | null;
  error_kind: string | null;
}

export interface ArchiveUrlsPayload {
  items: ArchiveUrlItem[];
  has_more: boolean;
  next_cursor: string | null;
}

interface ArchiveCaptureBase {
  id: CaptureId;
  url_id: number;
  url: string;
  http_status: number | null;
  error_kind: string | null;
  error_message: string | null;
  final_url: string;
  started_at: number;
  finished_at: number;
  duration_seconds: number;
  content_type_code: number;
}

export type ArchiveCaptureItem = ArchiveCaptureBase & (
  | { kind: 'get'; artifact_id: string | null }
  | {
    kind: 'post';
    response_artifact_id: string | null;
    request_artifact_id: string;
    request_content_type: string;
    request_body_digest: string;
    request_body_size: number;
  }
);
