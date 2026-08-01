import type { InfiniteData } from '@tanstack/react-query';

export interface CursorPage<T, C = string | number | null> {
  items?: T[];
  has_more?: boolean;
  next_cursor?: C | null;
}

/** Flatten keyset pages while protecting the UI from an overlapping page. */
export const flattenCursorPages = <T, C>(
  data: InfiniteData<CursorPage<T, C>> | undefined,
  key: (item: T) => string,
): T[] => {
  const result: T[] = [];
  const seen = new Set<string>();
  for (const page of data?.pages ?? []) {
    for (const item of page.items ?? []) {
      const identity = key(item);
      if (seen.has(identity)) continue;
      seen.add(identity);
      result.push(item);
    }
  }
  return result;
};

export const cursorFromPage = <T, C>(page: CursorPage<T, C> | undefined): C | undefined =>
  page?.has_more && page.next_cursor !== null && page.next_cursor !== undefined ? page.next_cursor : undefined;

export const cursorLoadError = (query: { isFetchNextPageError?: boolean; error: Error | null }): Error | null =>
  query.isFetchNextPageError ? query.error : null;
