import type {
  SiteAiCandidateFilePayload,
  SiteAiCandidateFilesPayload,
  SiteAiDiffPayload,
  SiteAiFileItem,
  SiteAiFilePayload,
  SiteAiFilesPayload,
  SiteAiPackageFilePayload,
  SiteAiPackageFilesPayload,
} from './types';

interface PageMerge<T> {
  value?: T;
  error: Error | null;
}

interface SiteAiFileList {
  commitOid: string | null;
  items: SiteAiFileItem[];
  loaded: number;
  total: number;
}

interface BytePage {
  content: string;
  encoding: 'utf-8' | 'base64';
  offset: number;
  content_bytes: number;
  has_more: boolean;
  next_offset: number | null;
}

interface MergedBytes {
  content: string;
  contentBytes: number;
}

export const isCompleteSiteAiDiff = (diff: SiteAiDiffPayload | undefined): boolean => (
  diff !== undefined
  && !diff.has_more
  && diff.next_offset === null
  && diff.content_bytes === diff.total_bytes
);

const failed = <T>(message: string): PageMerge<T> => ({
  error: new Error(message),
});

const merged = <T>(value: T): PageMerge<T> => ({ value, error: null });

const fileListRevision = (page: SiteAiFilesPayload): string | null => (
  'candidate_commit_oid' in page ? page.candidate_commit_oid : page.current_commit_oid
);

const mergeSiteAiFileLists = (
  pages: SiteAiFilesPayload[] | undefined,
  expectedCommitOid?: string | null,
): PageMerge<SiteAiFileList> => {
  if (!pages?.length) return { error: null };
  const first = pages[0];
  if (!Number.isInteger(first.total) || first.total < 0) {
    return failed('The file list has an invalid total. Reload it.');
  }
  const commitOid = fileListRevision(first);
  if (expectedCommitOid !== undefined && commitOid !== expectedCommitOid) {
    return failed('The package revision changed. Reload it.');
  }

  const items: SiteAiFileItem[] = [];
  const paths = new Set<string>();
  let loaded = 0;
  for (const [index, page] of pages.entries()) {
    if (fileListRevision(page) !== commitOid || page.total !== first.total) {
      return failed('The package revision changed between pages. Reload it.');
    }
    if (page.offset !== loaded || page.items.length > page.total - page.offset) {
      return failed('The file list contains a missing or overlapping page. Reload it.');
    }
    for (const item of page.items) {
      if (paths.has(item.path)) {
        return failed('The file list contains a duplicate path. Reload it.');
      }
      paths.add(item.path);
      items.push(item);
    }
    loaded += page.items.length;
    const expectedNext = page.has_more ? loaded : null;
    if (
      (page.has_more && page.items.length === 0)
      || page.next_offset !== expectedNext
      || page.has_more !== (loaded < page.total)
    ) {
      return failed('The file list pagination boundary is invalid. Reload it.');
    }
    if (index < pages.length - 1 && !page.has_more) {
      return failed('The file list continued past its final page. Reload it.');
    }
  }

  return merged({
    commitOid,
    items,
    loaded,
    total: first.total,
  });
};

export const mergeSiteAiCandidateFileLists = (
  pages: SiteAiCandidateFilesPayload[] | undefined,
  expectedCommitOid: string,
): PageMerge<SiteAiFileList> => mergeSiteAiFileLists(pages, expectedCommitOid);

export const mergeSiteAiPackageFileLists = (
  pages: SiteAiPackageFilesPayload[] | undefined,
  expectedCommitOid?: string | null,
): PageMerge<SiteAiFileList> => mergeSiteAiFileLists(pages, expectedCommitOid);

const encodedByteLength = (content: string, encoding: 'utf-8' | 'base64'): number | null => {
  if (encoding === 'utf-8') return new TextEncoder().encode(content).byteLength;
  try {
    return atob(content).length;
  } catch {
    return null;
  }
};

const validBytePage = (page: BytePage): boolean => {
  if (!Number.isInteger(page.content_bytes) || page.content_bytes < 0) return false;
  if (page.encoding === 'base64' && page.has_more && page.content.includes('=')) return false;
  return encodedByteLength(page.content, page.encoding) === page.content_bytes;
};

const mergeBytePages = <T extends BytePage>(
  pages: T[],
  totalBytes: number,
  sameIdentity: (page: T, first: T) => boolean,
  subject: 'file' | 'diff',
): MergedBytes | Error => {
  const first = pages[0];
  let loaded = 0;
  for (const [index, page] of pages.entries()) {
    if (!sameIdentity(page, first)) {
      return new Error(`The ${subject} changed between pages. Reload it.`);
    }
    if (page.offset !== loaded || !validBytePage(page)) {
      return new Error(`The ${subject} contains a missing, overlapping, or malformed page. Reload it.`);
    }
    loaded += page.content_bytes;
    if (loaded > totalBytes) {
      return new Error(`The ${subject} page exceeds its declared size. Reload it.`);
    }
    const expectedMore = loaded < totalBytes;
    if (
      (page.has_more && page.content_bytes === 0)
      || page.has_more !== expectedMore
      || page.next_offset !== (expectedMore ? loaded : null)
    ) {
      return new Error(`The ${subject} pagination boundary is invalid. Reload it.`);
    }
    if (index < pages.length - 1 && !page.has_more) {
      return new Error(`The ${subject} continued past its final page. Reload it.`);
    }
  }
  return {
    content: pages.map((page) => page.content).join(''),
    contentBytes: loaded,
  };
};

const fileRevision = (page: SiteAiFilePayload): string | null => (
  'candidate_commit_oid' in page ? page.candidate_commit_oid : page.current_commit_oid
);

const mergeSiteAiFilePages = (
  pages: SiteAiFilePayload[] | undefined,
  expectedCommitOid?: string | null,
): PageMerge<SiteAiFilePayload> => {
  if (!pages?.length) return { error: null };
  const first = pages[0];
  if (!Number.isInteger(first.size) || first.size < 0) {
    return failed('The file has an invalid size. Reload it.');
  }
  const commitOid = fileRevision(first);
  if (expectedCommitOid !== undefined && commitOid !== expectedCommitOid) {
    return failed('The file no longer belongs to this review. Reload it.');
  }

  const content = mergeBytePages(
    pages,
    first.size,
    (page, identity) => fileRevision(page) === commitOid
      && page.path === identity.path
      && page.size === identity.size
      && page.type === identity.type
      && page.executable === identity.executable
      && page.encoding === identity.encoding,
    'file',
  );
  if (content instanceof Error) return { error: content };

  return merged({
    ...first,
    content: content.content,
    content_bytes: content.contentBytes,
    has_more: content.contentBytes < first.size,
    next_offset: content.contentBytes < first.size ? content.contentBytes : null,
  });
};

export const mergeSiteAiCandidateFilePages = (
  pages: SiteAiCandidateFilePayload[] | undefined,
  expectedCommitOid: string,
): PageMerge<SiteAiFilePayload> => mergeSiteAiFilePages(pages, expectedCommitOid);

export const mergeSiteAiPackageFilePages = (
  pages: SiteAiPackageFilePayload[] | undefined,
  expectedCommitOid?: string | null,
): PageMerge<SiteAiFilePayload> => mergeSiteAiFilePages(pages, expectedCommitOid);

export const mergeSiteAiDiffPages = (
  pages: SiteAiDiffPayload[] | undefined,
  expectedCandidateCommitOid: string,
): PageMerge<SiteAiDiffPayload> => {
  if (!pages?.length) return { error: null };
  const first = pages[0];
  if (!Number.isInteger(first.total_bytes) || first.total_bytes < 0) {
    return failed('The diff has an invalid size. Reload it.');
  }
  if (first.candidate_commit_oid !== expectedCandidateCommitOid) {
    return failed('The diff no longer belongs to this candidate. Reload it.');
  }

  const content = mergeBytePages(
    pages,
    first.total_bytes,
    (page, identity) => page.candidate_commit_oid === identity.candidate_commit_oid
      && page.base_commit_oid === identity.base_commit_oid
      && page.total_bytes === identity.total_bytes
      && page.encoding === identity.encoding,
    'diff',
  );
  if (content instanceof Error) return { error: content };

  return merged({
    ...first,
    content: content.content,
    content_bytes: content.contentBytes,
    has_more: content.contentBytes < first.total_bytes,
    next_offset: content.contentBytes < first.total_bytes ? content.contentBytes : null,
  });
};
