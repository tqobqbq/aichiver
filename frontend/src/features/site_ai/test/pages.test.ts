import { describe, expect, it } from 'vitest';
import type { SiteAiDiffPayload, SiteAiFilePayload, SiteAiFilesPayload } from '@/features/site_ai/types';
import {
  isCompleteSiteAiDiff,
  mergeSiteAiDiffPages,
  mergeSiteAiFileLists,
  mergeSiteAiFilePages,
} from '@/features/site_ai/pages';

const digest = 'a'.repeat(64);
const otherDigest = 'b'.repeat(64);

const fileListPage = (overrides: Partial<SiteAiFilesPayload> = {}): SiteAiFilesPayload => ({
  tree_digest: digest,
  items: [{ path: 'router.py', size: 3, sha256: otherDigest, type: 'text', executable: false }],
  offset: 0,
  total: 2,
  has_more: true,
  next_offset: 1,
  ...overrides,
});

const filePage = (overrides: Partial<SiteAiFilePayload> = {}): SiteAiFilePayload => ({
  tree_digest: digest,
  path: 'router.py',
  size: 5,
  sha256: otherDigest,
  type: 'text',
  executable: false,
  content: 'hel',
  encoding: 'utf-8',
  offset: 0,
  content_bytes: 3,
  has_more: true,
  next_offset: 3,
  ...overrides,
});

const diffPage = (overrides: Partial<SiteAiDiffPayload> = {}): SiteAiDiffPayload => ({
  candidate_digest: digest,
  base_digest: otherDigest,
  sha256: 'c'.repeat(64),
  total_bytes: 5,
  content: 'abc',
  encoding: 'utf-8',
  offset: 0,
  content_bytes: 3,
  has_more: true,
  next_offset: 3,
  ...overrides,
});

describe('Site-AI offset pagination', () => {
  it('merges a contiguous file list bound to one tree', () => {
    const result = mergeSiteAiFileLists([
      fileListPage(),
      fileListPage({
        items: [{ path: 'lifecycle.py', size: 4, sha256: digest, type: 'text', executable: true }],
        offset: 1,
        has_more: false,
        next_offset: null,
      }),
    ], digest);

    expect(result.error).toBeNull();
    expect(result.value).toMatchObject({ loaded: 2, total: 2, hasMore: false });
    expect(result.value?.items.map((item) => item.path)).toEqual(['router.py', 'lifecycle.py']);
  });

  it('rejects mixed trees, duplicate paths, and offset gaps', () => {
    expect(mergeSiteAiFileLists([fileListPage({ tree_digest: otherDigest })], digest).error).not.toBeNull();
    expect(mergeSiteAiFileLists([
      fileListPage(),
      fileListPage({ offset: 1, has_more: false, next_offset: null }),
    ]).error).not.toBeNull();
    expect(mergeSiteAiFileLists([
      fileListPage(),
      fileListPage({
        items: [{ path: 'lifecycle.py', size: 4, sha256: digest, type: 'text', executable: false }],
        offset: 2,
        has_more: false,
        next_offset: null,
      }),
    ]).error).not.toBeNull();
  });

  it('losslessly joins UTF-8 byte ranges and rejects malformed ranges', () => {
    const result = mergeSiteAiFilePages([
      filePage(),
      filePage({ content: 'lo', offset: 3, content_bytes: 2, has_more: false, next_offset: null }),
    ], digest);

    expect(result.error).toBeNull();
    expect(result.value?.content).toBe('hello');
    expect(mergeSiteAiFilePages([filePage({ content_bytes: 2 })], digest).error).not.toBeNull();
    expect(mergeSiteAiFilePages([filePage({ offset: 1 })], digest).error).not.toBeNull();
  });

  it('joins independently encoded binary pages only when boundaries are safe', () => {
    const result = mergeSiteAiFilePages([
      filePage({ type: 'bytes', size: 5, encoding: 'base64', content: 'AAEC', content_bytes: 3 }),
      filePage({
        type: 'bytes',
        size: 5,
        encoding: 'base64',
        content: '/wA=',
        offset: 3,
        content_bytes: 2,
        has_more: false,
        next_offset: null,
      }),
    ], digest);

    expect(result.error).toBeNull();
    expect(atob(result.value?.content ?? '')).toBe('\x00\x01\x02\xff\x00');
    expect(mergeSiteAiFilePages([
      filePage({ type: 'bytes', encoding: 'base64', content: 'AA==', content_bytes: 1 }),
    ], digest).error).not.toBeNull();
  });

  it('binds a contiguous diff to the requested candidate', () => {
    const result = mergeSiteAiDiffPages([
      diffPage(),
      diffPage({ content: 'de', offset: 3, content_bytes: 2, has_more: false, next_offset: null }),
    ], digest);

    expect(result.error).toBeNull();
    expect(result.value?.content).toBe('abcde');
    expect(isCompleteSiteAiDiff(result.value)).toBe(true);
    expect(isCompleteSiteAiDiff(mergeSiteAiDiffPages([diffPage()], digest).value)).toBe(false);
    expect(mergeSiteAiDiffPages([diffPage()], otherDigest).error).not.toBeNull();
    expect(mergeSiteAiDiffPages([diffPage({ next_offset: 4 })], digest).error).not.toBeNull();
  });
});
