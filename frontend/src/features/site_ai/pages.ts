import type {
  SiteAiDiffPayload,
  SiteAiFileItem,
  SiteAiFilePayload,
  SiteAiFilesPayload,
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
  offset: number;
  content_bytes: number;
}

interface MergedBytes {
  content: string;
  contentBytes: number;
}

const failed = <T>(message: string): PageMerge<T> => ({ error: new Error(message) });
const merged = <T>(value: T): PageMerge<T> => ({ value, error: null });
const revision = (page: SiteAiFilesPayload | SiteAiFilePayload): string | null => (
  'candidate_commit_oid' in page ? page.candidate_commit_oid : page.current_commit_oid
);
const samePackageRevision = (
  page: SiteAiFilesPayload | SiteAiFilePayload,
  commitOid: string | null,
) => !('current_commit_oid' in page) || page.current_commit_oid === commitOid;

export const nextFileListOffset = (page: SiteAiFilesPayload): number | undefined => {
  const end = page.offset + page.items.length;
  return end < page.total ? end : undefined;
};

export const nextContentOffset = (page: SiteAiFilePayload | SiteAiDiffPayload): number | undefined => {
  if ('type' in page && page.type === 'bytes') return undefined;
  const total = 'total_bytes' in page ? page.total_bytes : page.size;
  const end = page.offset + page.content_bytes;
  return end < total ? end : undefined;
};

export const mergeFileLists = (
  pages: SiteAiFilesPayload[] | undefined,
  expectedCommitOid?: string | null,
): PageMerge<SiteAiFileList> => {
  if (!pages?.length) return { error: null };
  const first = pages[0];
  const commitOid = revision(first);
  if (expectedCommitOid !== undefined && !samePackageRevision(first, expectedCommitOid)) {
    return failed('The package revision changed. Reload it.');
  }

  const items: SiteAiFileItem[] = [];
  const paths = new Set<string>();
  let loaded = 0;
  for (const [index, page] of pages.entries()) {
    if (!samePackageRevision(page, commitOid) || page.total !== first.total) {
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
    if (loaded < page.total && page.items.length === 0) {
      return failed('The file list pagination boundary is invalid. Reload it.');
    }
    if (index < pages.length - 1 && loaded === page.total) {
      return failed('The file list continued past its final page. Reload it.');
    }
  }
  return merged({ commitOid, items, loaded, total: first.total });
};

export const validateSiteAiBytePage = <T extends BytePage>(page: T): T => {
  if (new TextEncoder().encode(page.content).byteLength !== page.content_bytes) {
    throw new Error('The response contains malformed UTF-8 content. Reload it.');
  }
  return page;
};

export const validateSiteAiFilePage = <T extends SiteAiFilePayload>(page: T): T => {
  if (page.type === 'text') validateSiteAiBytePage(page);
  return page;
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
    if (page.offset !== loaded) {
      return new Error(`The ${subject} contains a missing or overlapping page. Reload it.`);
    }
    loaded += page.content_bytes;
    if (loaded > totalBytes) {
      return new Error(`The ${subject} page exceeds its declared size. Reload it.`);
    }
    if (loaded < totalBytes && page.content_bytes === 0) {
      return new Error(`The ${subject} pagination boundary is invalid. Reload it.`);
    }
    if (index < pages.length - 1 && loaded === totalBytes) {
      return new Error(`The ${subject} continued past its final page. Reload it.`);
    }
  }
  return { content: pages.map((page) => page.content).join(''), contentBytes: loaded };
};

export const mergeFilePages = (
  pages: SiteAiFilePayload[] | undefined,
  expectedCommitOid?: string | null,
): PageMerge<SiteAiFilePayload> => {
  if (!pages?.length) return { error: null };
  const first = pages[0];
  const commitOid = revision(first);
  if (expectedCommitOid !== undefined && !samePackageRevision(first, expectedCommitOid)) {
    return failed('The package revision changed. Reload it.');
  }
  if (first.type === 'bytes') return merged(first);
  const textPages = pages.filter((page) => page.type === 'text');
  if (textPages.length !== pages.length) return failed('The file changed between pages. Reload it.');

  const content = mergeBytePages(
    textPages,
    first.size,
    (page, identity) => samePackageRevision(page, commitOid)
      && page.path === identity.path
      && page.size === identity.size
      && page.executable === identity.executable,
    'file',
  );
  if (content instanceof Error) return { error: content };
  return merged({ ...first, content: content.content, content_bytes: content.contentBytes });
};

export const mergeDiffPages = (pages: SiteAiDiffPayload[] | undefined): PageMerge<SiteAiDiffPayload> => {
  if (!pages?.length) return { error: null };
  const first = pages[0];
  const content = mergeBytePages(
    pages,
    first.total_bytes,
    (page, identity) => page.base_commit_oid === identity.base_commit_oid
      && page.total_bytes === identity.total_bytes,
    'diff',
  );
  if (content instanceof Error) return { error: content };
  return merged({ ...first, content: content.content, content_bytes: content.contentBytes });
};
