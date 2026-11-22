import { useMemo, useState } from 'react';
import { useInfiniteQuery } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from './api';
import { mergeFileLists, mergeFilePages, nextContentOffset, nextFileListOffset } from './pages';
import type { SiteAiFilePayload, SiteAiFilesPayload } from './types';

type Source =
  | { kind: 'candidate'; jobId: number; commitOid: string }
  | { kind: 'package'; packageId: number; commitOid: string | null };

export const useSourceFiles = (source: Source | null, reloadRevision: () => Promise<boolean> = async () => false) => {
  const [chosen, setChosen] = useState<string | null>(null);
  const candidate = source?.kind === 'candidate' ? source : null;
  const packageSource = source?.kind === 'package' ? source : null;
  const expectedCommitOid = packageSource?.commitOid;
  const staleTime = source?.commitOid ? 'static' as const : 0;
  const itemsQuery = useInfiniteQuery({
    queryKey: candidate
      ? siteAiKeys.candidateFiles(candidate.jobId, candidate.commitOid)
      : siteAiKeys.packageFiles(packageSource?.packageId ?? null, expectedCommitOid ?? null),
    queryFn: async ({ pageParam }): Promise<SiteAiFilesPayload> => candidate
      ? siteAiApi.candidateFiles(candidate.jobId, candidate.commitOid, pageParam)
      : siteAiApi.packageFiles(packageSource!.packageId, pageParam),
    initialPageParam: 0,
    getNextPageParam: nextFileListOffset,
    staleTime,
    enabled: source !== null,
  });
  const fileList = useMemo(
    () => mergeFileLists(itemsQuery.data?.pages, expectedCommitOid),
    [itemsQuery.data, expectedCommitOid],
  );
  const items = fileList.value?.items ?? [];
  const selected = items.some((item) => item.path === chosen) ? chosen : items[0]?.path ?? null;
  const contentQuery = useInfiniteQuery({
    queryKey: candidate
      ? siteAiKeys.candidateFile(candidate.jobId, candidate.commitOid, selected)
      : siteAiKeys.packageFile(packageSource?.packageId ?? null, expectedCommitOid ?? null, selected),
    queryFn: async ({ pageParam }): Promise<SiteAiFilePayload> => candidate
      ? siteAiApi.candidateFile(candidate.jobId, candidate.commitOid, selected!, pageParam)
      : siteAiApi.packageFile(packageSource!.packageId, selected!, pageParam),
    initialPageParam: 0,
    getNextPageParam: nextContentOffset,
    staleTime,
    enabled: source !== null && selected !== null,
  });
  const fileContent = useMemo(
    () => mergeFilePages(contentQuery.data?.pages, expectedCommitOid),
    [contentQuery.data, expectedCommitOid],
  );

  return {
    fileList,
    items,
    selected,
    onSelect: setChosen,
    content: fileContent.value,
    contentError: fileContent.error,
    itemsQuery: {
      ...itemsQuery,
      refetch: async () => await reloadRevision() ? itemsQuery : itemsQuery.refetch(),
    },
    contentQuery: {
      ...contentQuery,
      refetch: async () => await reloadRevision() ? contentQuery : contentQuery.refetch(),
    },
    error: fileList.error ?? itemsQuery.error ?? fileContent.error ?? contentQuery.error,
  };
};
