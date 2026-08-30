import { getJson } from './client';
import type { CaptureId } from './wire';

export interface CaptureDetail {
  id?: CaptureId;
  final_url?: string | null;
  captured_at?: number | null;
  [key: string]: unknown;
}

export const captureApi = {
  detail: (kind: string, id: CaptureId) =>
    getJson<CaptureDetail>(`/api/captures/${kind}/${id}`),
};
