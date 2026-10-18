import { afterEach, describe, expect, it, vi } from 'vitest';
import type { SiteAiCandidateFilePayload, SiteAiCandidateFilesPayload, SiteAiDiffPayload, SiteAiTextFilePage } from '@/features/site_ai/types';
import {
  mergeSiteAiDiffPages,
  mergeSiteAiCandidateFileLists,
  mergeSiteAiCandidateFilePages,
  validateSiteAiBytePage,
  validateSiteAiFilePage,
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

const filePage = (overrides: Partial<SiteAiTextFilePage> = {}): SiteAiCandidateFilePayload => ({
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

afterEach(() => vi.restoreAllMocks());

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
    expect(result.value).toMatchObject({ content: 'hello' });
    expect(() => validateSiteAiFilePage(filePage({ content_bytes: 2 }))).toThrow(/malformed/);
    expect(mergeSiteAiCandidateFilePages([filePage({ offset: 1 })], commitOid).error).not.toBeNull();
  });

  it('returns binary metadata without requiring or decoding content', () => {
    const page: SiteAiCandidateFilePayload = {
      candidate_commit_oid: commitOid, path: 'image.png', size: 5, executable: false,
      type: 'bytes', has_more: false, next_offset: null,
    };
    const result = mergeSiteAiCandidateFilePages([validateSiteAiFilePage(page)], commitOid);
    expect(result.error).toBeNull();
    expect(result.value).toEqual(page);
  });

  it('checks UTF-8 bytes once on receipt, without re-encoding previous pages when appending', () => {
    const encode = vi.spyOn(TextEncoder.prototype, 'encode');
    const first = validateSiteAiBytePage(diffPage({ content: 'π', content_bytes: 2, next_offset: 2 }));
    expect(mergeSiteAiDiffPages([first], commitOid).error).toBeNull();
    const second = validateSiteAiBytePage(diffPage({
      content: 'abc', offset: 2, content_bytes: 3, has_more: false, next_offset: null,
    }));
    expect(mergeSiteAiDiffPages([first, second], commitOid).value?.content).toBe('πabc');
    expect(encode).toHaveBeenCalledTimes(2);
    expect(() => validateSiteAiBytePage(diffPage({ content: 'π', content_bytes: 1 }))).toThrow(/malformed/);
  });

  it('binds a contiguous diff to the requested candidate', () => {
    const result = mergeSiteAiDiffPages([
      diffPage(),
      diffPage({ content: 'de', offset: 3, content_bytes: 2, has_more: false, next_offset: null }),
    ], commitOid);

    expect(result.error).toBeNull();
    expect(result.value?.content).toBe('abcde');
    expect(result.value?.has_more).toBe(false);
    expect(mergeSiteAiDiffPages([diffPage()], commitOid).value?.has_more).toBe(true);
    expect(mergeSiteAiDiffPages([diffPage()], otherCommitOid).error).not.toBeNull();
    expect(mergeSiteAiDiffPages([diffPage({ next_offset: 4 })], commitOid).error).not.toBeNull();
  });
});
