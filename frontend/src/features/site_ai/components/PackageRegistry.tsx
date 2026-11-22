import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import { useSourceFiles } from '../useSourceFiles';
import { FileBrowser } from './FileBrowser';
import { PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { useRecordList } from '@/shared/lib/recordList';
import { RecordIdentity, RecordTable } from '@/shared/components/RecordTable';
import { statusTone } from '@/shared/lib/status';
import { useToast } from '@/shared/lib/toast';
import { SpaLink } from '@/shared/lib/navigation';
import { conversationHref } from '@/features/conversations/format';


export const PackageRegistry = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [packageId, setPackageId] = useState<number | null>(null);
  const packages = useRecordList({ queryKey: siteAiKeys.packages, fetchPage: siteAiApi.packages });
  const packageItems = packages.items;
  const selectedPackage = packageItems.find((item) => item.id === packageId) ?? packageItems[0];
  const selectedId = selectedPackage?.id ?? null;
  const hasCurrentSource = selectedPackage && (selectedPackage.id === 0 || selectedPackage.current_commit_oid !== null);
  const source = useSourceFiles(hasCurrentSource ? {
    kind: 'package', packageId: selectedPackage.id, commitOid: selectedPackage.current_commit_oid,
  } : null, async () => {
    const refreshed = await packages.query.refetch();
    const current = refreshed.data?.items.find((row) => row.id === selectedId);
    return current !== undefined && current.current_commit_oid !== selectedPackage?.current_commit_oid;
  });
  const deletePackage = useMutation({
    mutationFn: (id: number) => siteAiApi.deletePackage(id),
    onSuccess: (receipt) => {
      pushToast({ kind: 'success', title: `Package #${receipt.package_id} deleted` });
      void Promise.all([
        queryClient.invalidateQueries({ queryKey: siteAiKeys.packages }),
        queryClient.invalidateQueries({ queryKey: siteAiKeys.jobs }),
      ]);
    },
    onError: (error) => pushError('Package delete failed', error),
  });

  return <div className="page-stack">
    <RecordTable title="Package registry" description="Releases, domain bindings and runtime availability." list={packages} rowKey={(row) => String(row.id)}
      rowTone={(row) => statusTone(row.status)} selectedKey={selectedId == null ? null : String(selectedId)} searchPlaceholder="Package ID or exact frontend name"
      columns={[
        { key: 'id', label: 'Package', className: 'record-mono', render: (row) => <button className="record-link" type="button" aria-current={row.id === selectedId} onClick={() => setPackageId(row.id)}>package #{row.id}{row.id === 0 ? ' · default' : ''}</button> },
        { key: 'name', label: 'Frontend', render: (row) => row.frontend_name ?? 'Not registered' },
        { key: 'status', label: 'Runtime', render: (row) => <RecordIdentity primary={<StatusBadge status={row.status} />} secondary={`${row.runtime_paused ? 'Paused' : 'Available'}${row.has_writer ? ' · writer active' : ''}`} /> },
        { key: 'commit', label: 'Current release', className: 'record-mono', render: (row) => row.current_commit_oid?.slice(0, 12) ?? (row.id === 0 ? 'application deployment' : 'Unpublished') },
        { key: 'bindings', label: 'Current / pending bindings', className: 'record-number', render: (row) => `${row.current_binding_count} / ${row.pending_binding_count}` },
      ]}
      actions={(row) => <><button type="button" className="secondary small" onClick={() => setPackageId(row.id)}>View source</button><SpaLink href={conversationHref(null, row.id)}>对话</SpaLink></>}
    />
    {selectedPackage && <PageSection title={`Package #${selectedId} · source`}>
            {selectedId !== null ? <SpaLink href={conversationHref(null, selectedId)}>查看 Package #{selectedId} 的全部对话</SpaLink> : null}
            {hasCurrentSource ? <QueryState query={source.itemsQuery} error={source.fileList.error} empty={source.fileList.value?.total === 0} emptyLabel="No package files">
              <div className="package-file-heading"><span>{source.fileList.value?.loaded ?? 0} / {source.fileList.value?.total ?? 0} · {selectedPackage?.current_commit_oid ? `commit ${selectedPackage.current_commit_oid.slice(0, 12)}` : 'application deployment'}</span></div>
              <FileBrowser {...source} />
            </QueryState> : selectedPackage ? <p className="muted">此 package 尚未发布，请在上方审核区查看候选代码和试运行前端。</p> : null}
            {selectedPackage && selectedPackage.id !== 0 ? <>
              <button className="secondary site-ai-delete" type="button" disabled={deletePackage.isPending || selectedPackage.current_binding_count > 0 || selectedPackage.has_writer} onClick={() => window.confirm(`Delete package #${selectedPackage.id}?`) && deletePackage.mutate(selectedPackage.id)}>Delete package</button>
              <p className="muted">Rebind current and pending apexes, disable plans, and finish authoring jobs before deleting a package.</p>
            </> : null}
    </PageSection>}
  </div>;
};
