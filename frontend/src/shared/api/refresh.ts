interface QueryRefreshMeta extends Record<string, unknown> {
  /** Skip the shell timer, but still participate in manual and business refreshes. */
  autoRefresh?: boolean;
}

declare module '@tanstack/react-query' {
  interface Register {
    queryMeta: QueryRefreshMeta;
  }
}

export {};
