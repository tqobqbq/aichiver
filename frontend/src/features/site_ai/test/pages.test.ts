import { describe, expect, it } from 'vitest';
import type { SiteAiCandidateFilePayload, SiteAiCandidateFilesPayload, SiteAiDiffPayload } from '@/features/site_ai/types';
import {
  isCompleteSiteAiDiff,
  mergeSiteAiDiffPages,
  mergeSiteAiCandidateFileLists,
  mergeSiteAiCandidateFilePages,
} from '@/features/site_ai/pages';

const commitOid = 'a'.repeat(40);
const otherCommitOid = 'b'.repeat(40);

const fileListPage = (overrides: Partial<SiteAiCandidateFilesPayload> = {}): SiteAiCandidateFilesPayload => ({
  candidate_commit_oid: commitOid,
  items: [{ path: 'router.py', size: 3, executable: false }],
  offset: 0,
  total: 2,
  has_more: true,
  next_offset: 1,
  ...overrides,
});

const filePage = (overrides: Partial<SiteAiCandidateFilePayload> = {}): SiteAiCandidateFilePayload => ({
  candidate_commit_oid: commitOid,
  path: 'router.py',
  size: 5,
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
  candidate_commit_oid: commitOid,
  base_commit_oid: otherCommitOid,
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
  it('merges a contiguous file list bound to one commit', () => {
    const result = mergeSiteAiCandidateFileLists([
      fileListPage(),
      fileListPage({
        items: [{ path: 'lifecycle.py', size: 4, executable: true }],
        offset: 1,
        has_more: false,
        next_offset: null,
      }),
    ], commitOid);

    expect(result.error).toBeNull();
    expect(result.value).toMatchObject({ loaded: 2, total: 2 });
    expect(result.value?.items.map((item) => item.path)).toEqual(['router.py', 'lifecycle.py']);
  });

  it('rejects mixed commits, duplicate paths, and offset gaps', () => {
    expect(mergeSiteAiCandidateFileLists([fileListPage({ candidate_commit_oid: otherCommitOid })], commitOid).error).not.toBeNull();
    expect(mergeSiteAiCandidateFileLists([
      fileListPage(),
      fileListPage({ offset: 1, has_more: false, next_offset: null }),
    ], commitOid).error).not.toBeNull();
    expect(mergeSiteAiCandidateFileLists([
      fileListPage(),
      fileListPage({
        items: [{ path: 'lifecycle.py', size: 4, executable: false }],
        offset: 2,
        has_more: false,
        next_offset: null,
      }),
    ], commitOid).error).not.toBeNull();
  });

  it('losslessly joins UTF-8 byte ranges and rejects malformed ranges', () => {
    const result = mergeSiteAiCandidateFilePages([
      filePage(),
      filePage({ content: 'lo', offset: 3, content_bytes: 2, has_more: false, next_offset: null }),
    ], commitOid);

    expect(result.error).toBeNull();
    expect(result.value?.content).toBe('hello');
    expect(mergeSiteAiCandidateFilePages([filePage({ content_bytes: 2 })], commitOid).error).not.toBeNull();
    expect(mergeSiteAiCandidateFilePages([filePage({ offset: 1 })], commitOid).error).not.toBeNull();
  });

  it('joins independently encoded binary pages only when boundaries are safe', () => {
    const result = mergeSiteAiCandidateFilePages([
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
    ], commitOid);

    expect(result.error).toBeNull();
    expect(atob(result.value?.content ?? '')).toBe('\x00\x01\x02\xff\x00');
    expect(mergeSiteAiCandidateFilePages([
      filePage({ type: 'bytes', encoding: 'base64', content: 'AA==', content_bytes: 1 }),
    ], commitOid).error).not.toBeNull();
  });

  it('binds a contiguous diff to the requested candidate', () => {
    const result = mergeSiteAiDiffPages([
      diffPage(),
      diffPage({ content: 'de', offset: 3, content_bytes: 2, has_more: false, next_offset: null }),
    ], commitOid);

    expect(result.error).toBeNull();
    expect(result.value?.content).toBe('abcde');
    expect(isCompleteSiteAiDiff(result.value)).toBe(true);
    expect(isCompleteSiteAiDiff(mergeSiteAiDiffPages([diffPage()], commitOid).value)).toBe(false);
    expect(mergeSiteAiDiffPages([diffPage()], otherCommitOid).error).not.toBeNull();
    expect(mergeSiteAiDiffPages([diffPage({ next_offset: 4 })], commitOid).error).not.toBeNull();
  });
});
