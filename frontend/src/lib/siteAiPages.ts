import type {
  SiteAiDiffPayload,
  SiteAiFileItem,
  SiteAiFilePayload,
  SiteAiFilesPayload,
} from '../api/types';

export interface PageMerge<T> {
  value?: T;
  error: Error | null;
}

export interface SiteAiFileList {
  treeDigest: string;
  items: SiteAiFileItem[];
  loaded: number;
  total: number;
  hasMore: boolean;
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

export const mergeSiteAiFileLists = (
  pages: SiteAiFilesPayload[] | undefined,
  expectedTreeDigest?: string,
): PageMerge<SiteAiFileList> => {
  if (!pages?.length) return { error: null };
  const first = pages[0];
  if (!Number.isInteger(first.total) || first.total < 0) {
    return failed('The file list has an invalid total. Reload it.');
  }
  if (expectedTreeDigest !== undefined && first.tree_digest !== expectedTreeDigest) {
    return failed('The file tree no longer matches this review. Reload it.');
  }

  const items: SiteAiFileItem[] = [];
  const paths = new Set<string>();
  let loaded = 0;
  for (const [index, page] of pages.entries()) {
    if (page.tree_digest !== first.tree_digest || page.total !== first.total) {
      return failed('The file tree changed between pages. Reload it.');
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
    treeDigest: first.tree_digest,
    items,
    loaded,
    total: first.total,
    hasMore: pages.at(-1)?.has_more ?? false,
  });
};

const encodedByteLength = (content: string, encoding: 'utf-8' | 'base64'): number | null => {
  if (encoding === 'utf-8') return new TextEncoder().encode(content).byteLength;
  try {
    return atob(content).length;
  } catch {
    return null;
  }
};

const validBytePage = (
  page: Pick<SiteAiFilePayload, 'content' | 'content_bytes' | 'encoding' | 'has_more'>,
): boolean => {
  if (!Number.isInteger(page.content_bytes) || page.content_bytes < 0) return false;
  if (page.encoding === 'base64' && page.has_more && page.content.includes('=')) return false;
  return encodedByteLength(page.content, page.encoding) === page.content_bytes;
};

export const mergeSiteAiFilePages = (
  pages: SiteAiFilePayload[] | undefined,
  expectedTreeDigest?: string,
): PageMerge<SiteAiFilePayload> => {
  if (!pages?.length) return { error: null };
  const first = pages[0];
  if (!Number.isInteger(first.size) || first.size < 0) {
    return failed('The file has an invalid size. Reload it.');
  }
  if (expectedTreeDigest !== undefined && first.tree_digest !== expectedTreeDigest) {
    return failed('The file no longer belongs to this review. Reload it.');
  }

  let loaded = 0;
  for (const [index, page] of pages.entries()) {
    if (
      page.tree_digest !== first.tree_digest
      || page.path !== first.path
      || page.size !== first.size
      || page.sha256 !== first.sha256
      || page.type !== first.type
      || page.executable !== first.executable
      || page.encoding !== first.encoding
    ) {
      return failed('The file changed between pages. Reload it.');
    }
    if (page.offset !== loaded || !validBytePage(page)) {
      return failed('The file contains a missing, overlapping, or malformed page. Reload it.');
    }
    loaded += page.content_bytes;
    if (loaded > page.size) return failed('The file page exceeds its declared size. Reload it.');
    const expectedMore = loaded < page.size;
    if (
      (page.has_more && page.content_bytes === 0)
      || page.has_more !== expectedMore
      || page.next_offset !== (expectedMore ? loaded : null)
    ) {
      return failed('The file pagination boundary is invalid. Reload it.');
    }
    if (index < pages.length - 1 && !page.has_more) {
      return failed('The file continued past its final page. Reload it.');
    }
  }

  return merged({
    ...first,
    content: pages.map((page) => page.content).join(''),
    content_bytes: loaded,
    has_more: pages.at(-1)?.has_more ?? false,
    next_offset: pages.at(-1)?.next_offset ?? null,
  });
};

export const mergeSiteAiDiffPages = (
  pages: SiteAiDiffPayload[] | undefined,
  expectedCandidateDigest: string,
): PageMerge<SiteAiDiffPayload> => {
  if (!pages?.length) return { error: null };
  const first = pages[0];
  if (!Number.isInteger(first.total_bytes) || first.total_bytes < 0) {
    return failed('The diff has an invalid size. Reload it.');
  }
  if (first.candidate_digest !== expectedCandidateDigest) {
    return failed('The diff no longer belongs to this candidate. Reload it.');
  }

  let loaded = 0;
  for (const [index, page] of pages.entries()) {
    if (
      page.candidate_digest !== first.candidate_digest
      || page.base_digest !== first.base_digest
      || page.sha256 !== first.sha256
      || page.total_bytes !== first.total_bytes
      || page.encoding !== first.encoding
    ) {
      return failed('The diff changed between pages. Reload it.');
    }
    if (page.offset !== loaded || !validBytePage(page)) {
      return failed('The diff contains a missing, overlapping, or malformed page. Reload it.');
    }
    loaded += page.content_bytes;
    if (loaded > page.total_bytes) return failed('The diff page exceeds its declared size. Reload it.');
    const expectedMore = loaded < page.total_bytes;
    if (
      (page.has_more && page.content_bytes === 0)
      || page.has_more !== expectedMore
      || page.next_offset !== (expectedMore ? loaded : null)
    ) {
      return failed('The diff pagination boundary is invalid. Reload it.');
    }
    if (index < pages.length - 1 && !page.has_more) {
      return failed('The diff continued past its final page. Reload it.');
    }
  }

  return merged({
    ...first,
    content: pages.map((page) => page.content).join(''),
    content_bytes: loaded,
    has_more: pages.at(-1)?.has_more ?? false,
    next_offset: pages.at(-1)?.next_offset ?? null,
  });
};
