import type { ArchiveCaptureItem } from './types';
import { archiveApi, archiveKeys } from './api';
import { RecordIdentity, RecordTable } from '@/shared/components/RecordTable';
import { CaptureLink } from '@/shared/components/CaptureLink';
import { StatusBadge } from '@/shared/components/Console';
import { useRecordList } from '@/shared/lib/recordList';
import { formatBytes, formatTimestamp } from '@/shared/lib/format';
import type { ReactNode } from 'react';

export const captureTone = (row: { error_kind: string | null; http_status: number | null }) =>
  row.error_kind || (row.http_status ?? 0) >= 400 ? 'bad' : (row.http_status ?? 0) >= 300 ? 'warn' : 'ok';

export const CaptureRecords = ({ filters = {}, onSelect, selected, toolbar }: {
  filters?: Record<string, string | number | null | undefined>;
  onSelect?: (capture: ArchiveCaptureItem) => void;
  selected?: ArchiveCaptureItem | null;
  toolbar?: ReactNode;
}) => {
  const list = useRecordList({
    queryKey: archiveKeys.captures(filters),
    fetchPage: (params, signal) => archiveApi.captures({ ...params, ...filters }, signal),
  });
  return <RecordTable title="Captures" description="Archived responses, newest first. Select a capture to inspect its evidence and replay."
    list={list} rowKey={(row) => `${row.kind}:${row.id}`} rowTone={captureTone}
    selectedKey={selected ? `${selected.kind}:${selected.id}` : null} toolbar={toolbar}
    searchPlaceholder="Capture ID, full URL or hostname" sortLabel="Capture ID"
    columns={[
      { key: 'id', label: 'Capture / finished', render: (row) => <RecordIdentity primary={<CaptureLink kind={row.kind} id={row.id} url={row.url} />} secondary={formatTimestamp(row.finished_at)} /> },
      { key: 'url', label: 'URL / identity', className: 'record-url', render: (row) => <RecordIdentity primary={row.final_url} secondary={`${row.kind.toUpperCase()} · URL #${row.url_id}`} /> },
      { key: 'status', label: 'Result', render: (row) => <RecordIdentity primary={<StatusBadge tone={captureTone(row)}>{row.error_kind ?? `HTTP ${row.http_status ?? 'n/a'}`}</StatusBadge>} secondary={row.error_message} /> },
      { key: 'duration', label: 'Duration', className: 'record-number', render: (row) => `${row.duration_seconds.toFixed(2)} s` },
      { key: 'artifact', label: 'Artifact / request', render: (row) => <RecordIdentity primary={row.kind === 'get' ? row.artifact_id ?? 'No artifact' : row.response_artifact_id ?? 'No response artifact'} secondary={row.kind === 'post' ? `${row.request_content_type} · ${formatBytes(row.request_body_size)}` : 'GET'} /> },
    ]}
    actions={onSelect ? (row) => <button type="button" className="secondary small" aria-label={`Inspect ${row.kind.toUpperCase()} #${row.id}`} aria-current={selected?.kind === row.kind && selected.id === row.id} onClick={() => onSelect(row)}>Inspect</button> : undefined}
  />;
};
