export type CaptureId = string;

export const packageRenderHref = (kind: string, id: CaptureId, originalUrl: string): string =>
  `/package-render/${encodeURIComponent(kind)}/${encodeURIComponent(id)}?${new URLSearchParams({ url: originalUrl })}`;

export const replayRenderHref = (timestamp: number, originalUrl: string): string =>
  `/render/${timestamp}/${originalUrl}`;

/**
 * Scale counts shared by the overview and crawl endpoints. The backend serves
 * them from a short-lived cache, so `computed_at` is the instant they were
 * measured, never the instant the response arrived.
 */
export interface DisplayCounts {
  computed_at: number;
  frontier: { estimated_total: number | null };
  site_ai_packages: {
    total: number;
    ready: number;
    waiting: number;
    modifying: number;
    unavailable: number;
    waiting_apex: number;
  };
  authoring_workflows: { unfinished: number };
}
