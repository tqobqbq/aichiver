import { afterEach, describe, expect, it, vi } from 'vitest';
import type { SiteAiCandidateFilePayload, SiteAiCandidateFilesPayload, SiteAiDiffPayload, SiteAiTextFilePage } from '@/features/site_ai/types';
import {
  mergeDiffPages,
  mergeFileLists,
  mergeFilePages,
  nextContentOffset,
  nextFileListOffset,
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
  ...overrides,
});

afterEach(() => vi.restoreAllMocks());

describe('Site-AI offset pagination', () => {
  it('merges a contiguous file list', () => {
    const result = mergeFileLists([
      fileListPage(),
      fileListPage({ items: [{ path: 'lifecycle.py', size: 4, executable: true }], offset: 1 }),
    ]);
    expect(result.error).toBeNull();
    expect(result.value).toMatchObject({ loaded: 2, total: 2 });
    expect(result.value?.items.map((item) => item.path)).toEqual(['router.py', 'lifecycle.py']);
  });

  it('rejects duplicate paths, offset gaps, and list bounds violations', () => {
    expect(mergeFileLists([fileListPage(), fileListPage({ offset: 1 })]).error).not.toBeNull();
    expect(mergeFileLists([
      fileListPage(),
      fileListPage({ items: [{ path: 'lifecycle.py', size: 4, executable: false }], offset: 2 }),
    ]).error).not.toBeNull();
    expect(mergeFileLists([fileListPage({ total: 0 })]).error).not.toBeNull();
  });

  it('checks package revisions against the selected release and between pages', () => {
    const first = { current_commit_oid: commitOid, items: fileListPage().items, offset: 0, total: 2 };
    expect(mergeFileLists([first], otherCommitOid).error).not.toBeNull();
    expect(mergeFileLists([first, {
      ...first, current_commit_oid: otherCommitOid, offset: 1,
      items: [{ path: 'lifecycle.py', size: 4, executable: false }],
    }], commitOid).error).not.toBeNull();
    const text = {
      current_commit_oid: commitOid, type: 'text' as const, path: 'router.py', executable: false,
      size: 5, offset: 0, content: 'hel', content_bytes: 3, encoding: 'utf-8' as const,
    };
    expect(mergeFilePages([text], otherCommitOid).error).not.toBeNull();
    expect(mergeFilePages([text, {
      ...text, current_commit_oid: otherCommitOid, offset: 3, content: 'lo', content_bytes: 2,
    }], commitOid).error).not.toBeNull();
  });

  it('does not revalidate candidate commit echoes already bound by the endpoint', () => {
    expect(mergeFileLists([
      fileListPage(),
      fileListPage({ candidate_commit_oid: otherCommitOid, offset: 1, items: [{ path: 'other.py', size: 0, executable: false }] }),
    ]).error).toBeNull();
    expect(mergeFilePages([
      filePage(), { ...filePage({ content: 'lo', offset: 3, content_bytes: 2 }), candidate_commit_oid: otherCommitOid },
    ]).error).toBeNull();
    expect(mergeDiffPages([
      diffPage(), diffPage({ candidate_commit_oid: otherCommitOid, content: 'de', offset: 3, content_bytes: 2 }),
    ]).error).toBeNull();
  });

  it('losslessly joins UTF-8 ranges and rejects malformed ranges', () => {
    const result = mergeFilePages([filePage({ content: 'πa' }), filePage({ content: 'bc', offset: 3, content_bytes: 2 })]);
    expect(result.error).toBeNull();
    expect(result.value).toMatchObject({ content: 'πabc' });
    expect(() => validateSiteAiFilePage(filePage({ content_bytes: 2 }))).toThrow(/malformed/);
    expect(mergeFilePages([filePage({ offset: 1 })]).error).not.toBeNull();
  });

  it('returns binary metadata without decoding content', () => {
    const page: SiteAiCandidateFilePayload = {
      candidate_commit_oid: commitOid, path: 'image.png', size: 5, executable: false, type: 'bytes',
    };
    expect(mergeFilePages([validateSiteAiFilePage(page)]).value).toEqual(page);
    expect(nextContentOffset(page)).toBeUndefined();
  });

  it('checks UTF-8 bytes once per new page, without re-encoding previous pages', () => {
    const encode = vi.spyOn(TextEncoder.prototype, 'encode');
    const first = validateSiteAiBytePage(diffPage({ content: 'π', content_bytes: 2 }));
    expect(mergeDiffPages([first]).error).toBeNull();
    const second = validateSiteAiBytePage(diffPage({ content: 'abc', offset: 2, content_bytes: 3 }));
    expect(mergeDiffPages([first, second]).value?.content).toBe('πabc');
    expect(encode).toHaveBeenCalledTimes(2);
    expect(() => validateSiteAiBytePage(diffPage({ content: 'π', content_bytes: 1 }))).toThrow(/malformed/);
  });

  it('merges diff ranges while preserving base identity and bounds', () => {
    const result = mergeDiffPages([diffPage(), diffPage({ content: 'de', offset: 3, content_bytes: 2 })]);
    expect(result.error).toBeNull();
    expect(result.value?.content).toBe('abcde');
    expect(nextContentOffset(result.value!)).toBeUndefined();
    expect(nextContentOffset(mergeDiffPages([diffPage()]).value!)).toBe(3);
    expect(mergeDiffPages([diffPage({ total_bytes: 2 })]).error).not.toBeNull();
    expect(mergeDiffPages([diffPage(), diffPage({ base_commit_oid: null, offset: 3 })]).error).not.toBeNull();
  });

  it('derives continuation offsets from returned items and UTF-8 bytes', () => {
    expect(nextFileListOffset(fileListPage())).toBe(1);
    expect(nextFileListOffset(fileListPage({ offset: 1 }))).toBeUndefined();
    expect(nextFileListOffset(fileListPage({ items: [], total: 0 }))).toBeUndefined();
    expect(nextContentOffset(filePage({ content: 'π', content_bytes: 2 }))).toBe(2);
    expect(nextContentOffset(filePage({ content: 'lo', offset: 3, content_bytes: 2 }))).toBeUndefined();
    expect(nextContentOffset(filePage({ content: '', content_bytes: 0, size: 0 }))).toBeUndefined();
  });

  it('rejects pages that make no progress or continue past the declared end', () => {
    expect(mergeFileLists([fileListPage({ items: [] })]).error).not.toBeNull();
    expect(mergeFileLists([
      fileListPage({ total: 1 }), fileListPage({ offset: 1, items: [], total: 1 }),
    ]).error).not.toBeNull();
    expect(mergeDiffPages([diffPage({ content: '', content_bytes: 0 })]).error).not.toBeNull();
    expect(mergeDiffPages([
      diffPage({ total_bytes: 3 }), diffPage({ offset: 3, content: '', content_bytes: 0, total_bytes: 3 }),
    ]).error).not.toBeNull();
  });
});
