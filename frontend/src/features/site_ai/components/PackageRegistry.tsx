import { useEffect, useMemo, useState } from 'react';
import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import type { SiteAiPackageSummary } from '../types';
import { mergeSiteAiPackageFileLists, mergeSiteAiPackageFilePages } from '../pages';
import { FileBrowser } from './FileBrowser';
import { isLiveQuery, pinnedContentOptions } from '@/shared/api/refresh';
import { CursorLoadMore, QueryState } from '@/shared/components/Console';
import { Panel } from '@/shared/components/Panel';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '@/shared/lib/pagination';
import { statusTone } from '@/shared/lib/status';
import { useToast } from '@/shared/lib/toast';

export const PackageRegistry = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [packageId, setPackageId] = useState<number | null>(null);
  const [selectedFile, setSelectedFile] = useState<string | null>(null);
  const packages = useInfiniteQuery({
    queryKey: siteAiKeys.packages,
    queryFn: ({ pageParam }) => siteAiApi.packages(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
  });
  const packageItems = useMemo(
    () => flattenCursorPages(packages.data, (row: SiteAiPackageSummary) => String(row.id)),
    [packages.data],
  );
  useEffect(() => {
    if (!packageItems.some((item) => item.id === packageId)) setPackageId(packageItems[0]?.id ?? null);
  }, [packageId, packageItems]);
  const selectedPackage = packageItems.find((item) => item.id === packageId);
  const currentCommitOid = selectedPackage?.current_commit_oid;

  const packageFiles = useInfiniteQuery({
    queryKey: siteAiKeys.packageFiles(packageId, currentCommitOid ?? null),
    queryFn: ({ pageParam }) => siteAiApi.packageFiles(packageId as number, pageParam),
    initialPageParam: 0,
    getNextPageParam: (page) => page.has_more && page.next_offset !== null
      ? page.next_offset
      : undefined,
    ...pinnedContentOptions(currentCommitOid ?? null),
    enabled: packageId !== null,
  });
  const fileList = useMemo(
    () => mergeSiteAiPackageFileLists(packageFiles.data?.pages, currentCommitOid),
    [currentCommitOid, packageFiles.data],
  );
  const fileItems = fileList.value?.items ?? [];
  useEffect(() => {
    if (fileItems.length && !fileItems.some((item) => item.path === selectedFile)) {
      setSelectedFile(fileItems[0].path);
    }
    if (!fileItems.length) setSelectedFile(null);
  }, [fileItems, selectedFile]);
  const packageFile = useInfiniteQuery({
    queryKey: siteAiKeys.packageFile(packageId, currentCommitOid ?? null, selectedFile),
    queryFn: ({ pageParam }) => siteAiApi.packageFile(
      packageId as number,
      selectedFile as string,
      pageParam,
    ),
    initialPageParam: 0,
    getNextPageParam: (page) => page.has_more && page.next_offset !== null
      ? page.next_offset
      : undefined,
    ...pinnedContentOptions(currentCommitOid ?? null),
    enabled: packageId !== null && selectedFile !== null,
  });
  const fileContent = useMemo(
    () => mergeSiteAiPackageFilePages(packageFile.data?.pages, currentCommitOid),
    [currentCommitOid, packageFile.data],
  );
  const deletePackage = useMutation({
    mutationFn: (id: number) => siteAiApi.deletePackage(id),
    onSuccess: (receipt) => {
      pushToast({ kind: 'success', title: `Package #${receipt.package_id} deleted` });
      void queryClient.invalidateQueries({ queryKey: siteAiKeys.all, predicate: isLiveQuery });
    },
    onError: (error) => pushError('Package delete failed', error),
  });

  return (
    <Panel title="Package registry" pill={`${packageItems.length}`} pillTone={packages.isError ? 'bad' : null}>
      <QueryState
        loading={packages.isPending}
        error={!packageItems.length ? packages.error : null}
        empty={!packageItems.length}
        emptyLabel="No packages"
      >
        <div className="site-ai-package-layout">
          <div className="data-list dense">
            {packageItems.map((row) => (
              <button
                type="button"
                className={`data-row button-row-item ${row.id === packageId ? 'selected' : ''}`}
                key={row.id}
                onClick={() => setPackageId(row.id)}
              >
                <div>
                  <strong>package #{row.id}{row.id === 0 ? ' · default' : ''}</strong>
                  <small>{row.current_binding_count} current · {row.pending_binding_count} pending</small>
                </div>
                <span className={`pill ${statusTone(row.status)}`}>{row.status}</span>
              </button>
            ))}
          </div>
          <div>
            <QueryState loading={packageFiles.isPending} error={fileList.error ?? (!packageFiles.data ? packageFiles.error : null)} empty={fileList.value?.total === 0} emptyLabel="No package files" onRetry={() => void packageFiles.refetch()}><div className="package-file-heading"><span>{fileList.value?.loaded ?? 0} / {fileList.value?.total ?? 0} · {fileList.value?.commitOid ? `commit ${fileList.value.commitOid.slice(0, 12)}` : 'application deployment'}</span></div><FileBrowser items={fileItems} selected={selectedFile} onSelect={setSelectedFile} content={fileContent.value} loading={packageFile.isPending} hasMoreItems={packageFiles.hasNextPage} loadingMoreItems={packageFiles.isFetchingNextPage} itemsError={cursorLoadError(packageFiles)} onMoreItems={() => void packageFiles.fetchNextPage()} hasMoreContent={packageFile.hasNextPage} loadingMoreContent={packageFile.isFetchingNextPage} contentError={fileContent.error ?? packageFile.error} onMoreContent={() => void packageFile.fetchNextPage()} onRetryContent={() => void packageFile.refetch()} /></QueryState>
            {packageId !== null && packageId !== 0 ? <button className="secondary site-ai-delete" type="button" disabled={deletePackage.isPending || Boolean(selectedPackage?.current_binding_count || selectedPackage?.pending_binding_count)} onClick={() => window.confirm(`Delete package #${packageId}?`) && deletePackage.mutate(packageId)}>Delete package</button> : null}
            {packageId !== null && packageId !== 0 ? <p className="muted">Rebind current and pending apexes, disable plans, and finish authoring jobs before deleting a package.</p> : null}
          </div>
        </div>
        <CursorLoadMore hasMore={packages.hasNextPage} loading={packages.isFetchingNextPage} error={cursorLoadError(packages)} onLoad={() => void packages.fetchNextPage()} onRetry={() => void packages.fetchNextPage()} label="More packages" />
      </QueryState>
    </Panel>
  );
};
