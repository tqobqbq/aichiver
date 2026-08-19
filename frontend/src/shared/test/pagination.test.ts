import type { InfiniteData } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '@/shared/lib/pagination';

interface Row { id: number; value: string }
interface CursorPage<T, C = string | number | null> {
  items?: T[];
  has_more?: boolean;
  next_cursor?: C | null;
}

describe('cursor pagination helpers', () => {
  it('accumulates pages in server order and removes overlapping rows', () => {
    const data: InfiniteData<CursorPage<Row, string>, string | null> = {
      pages: [
        { items: [{ id: 1, value: 'one' }, { id: 2, value: 'two' }], has_more: true, next_cursor: 'two' },
        { items: [{ id: 2, value: 'duplicate' }, { id: 3, value: 'three' }], has_more: false, next_cursor: null },
      ],
      pageParams: [null, 'two'],
    };

    expect(flattenCursorPages(data, (row) => String(row.id))).toEqual([
      { id: 1, value: 'one' },
      { id: 2, value: 'two' },
      { id: 3, value: 'three' },
    ]);
  });

  it('continues only when the server supplies a next cursor', () => {
    expect(cursorFromPage({ items: [], has_more: true, next_cursor: 42 })).toBe(42);
    expect(cursorFromPage({ items: [], has_more: false, next_cursor: 42 })).toBeUndefined();
    expect(cursorFromPage({ items: [], has_more: true, next_cursor: null })).toBeUndefined();
  });

  it('separates next-page failures from stale refresh failures', () => {
    const error = new Error('network failed');
    expect(cursorLoadError({ isFetchNextPageError: true, error })).toBe(error);
    expect(cursorLoadError({ isFetchNextPageError: false, error })).toBeNull();
  });
});
