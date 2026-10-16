import type { Query } from '@tanstack/react-query';

/**
 * Refresh policy carried on a query's `meta`.
 *
 * The console refreshes live facts on a timer. Source content addressed by a
 * commit OID cannot change while that OID is part of its key, so a refresh must
 * never re-read it. Display counts arrive from a short-lived backend cache with
 * the instant they were measured, so only an explicit refresh asks the backend
 * to measure them again.
 */
export interface QueryRefreshMeta extends Record<string, unknown> {
  pinned?: boolean;
  recompute?: () => Promise<unknown>;
}

declare module '@tanstack/react-query' {
  interface Register {
    queryMeta: QueryRefreshMeta;
  }
}

/**
 * Options for source content addressed by `commitOid`. Package 0 is owned by
 * the deployment and has no commit to pin its bytes to, so it stays live.
 */
export const pinnedContentOptions = (
  commitOid: string | null,
): { staleTime: number; meta: QueryRefreshMeta } => (
  commitOid === null
    ? { staleTime: 0, meta: { pinned: false } }
    : { staleTime: Number.POSITIVE_INFINITY, meta: { pinned: true } }
);

/** Publish the explicit recompute of a query that carries display counts. */
export const recomputeMeta = (recompute: () => Promise<unknown>): QueryRefreshMeta => ({ recompute });

/** Live facts are everything that can still change under an unchanged key. */
export const isLiveQuery = (query: Query): boolean => query.meta?.pinned !== true;

/** The recompute a counts-bearing query published, when it has one. */
export const queryRecompute = (query: Query): (() => Promise<unknown>) | null => {
  return query.meta?.recompute ?? null;
};
