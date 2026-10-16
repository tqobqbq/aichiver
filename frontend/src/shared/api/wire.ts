export type CaptureId = string;

const CANONICAL_CAPTURE_ID = /^(?:0|[1-9][0-9]*)$/;

export const captureIdFromWire = (value: unknown): CaptureId => {
  if (typeof value !== 'string' || !CANONICAL_CAPTURE_ID.test(value)) {
    throw new TypeError('Capture ID must be a canonical non-negative decimal string');
  }
  return value;
};

export const replayRenderHref = (timestamp: number, originalUrl: string): string =>
  `/render/${timestamp}/${originalUrl}`;

/**
 * Scale counts shared by the overview and crawl endpoints. The backend serves
 * them from a short-lived cache, so `computed_at` is the instant they were
 * measured, never the instant the response arrived.
 */
export interface DisplayCounts {
  computed_at: number;
  frontier: { total: number; eligible: number; suppressed: number; failed: number };
  site_ai_packages: { total: number; active: number; updating: number; waiting_apex: number };
  llm_jobs: { unfinished: number };
}
