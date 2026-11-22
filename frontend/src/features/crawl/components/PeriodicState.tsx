import { useMutation, useQueryClient } from '@tanstack/react-query';
import { CirclePause, Play } from 'lucide-react';
import { crawlApi, crawlKeys } from '../api';
import type { CrawlPlanItem } from '../types';
import { StatusBadge } from '@/shared/components/Console';
import { RecordIdentity, RecordTable } from '@/shared/components/RecordTable';
import { formatTimestamp } from '@/shared/lib/format';
import { useRecordList, type RecordPage } from '@/shared/lib/recordList';
import { useToast } from '@/shared/lib/toast';


export const PeriodicState = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const plans = useRecordList({ queryKey: crawlKeys.plans, fetchPage: crawlApi.plans });
  const update = useMutation({
    mutationFn: ({ id, expectedScheduleVersion, enabled }: {
      id: number;
      expectedScheduleVersion: number;
      enabled: boolean;
    }) => crawlApi.updatePlan(id, {
      expected_schedule_version: expectedScheduleVersion,
      enabled,
    }),
    onSuccess: async (saved) => {
      pushToast({ kind: 'success', title: 'Crawl plan updated' });
      await queryClient.cancelQueries({ queryKey: crawlKeys.plans });
      queryClient.setQueriesData<RecordPage<CrawlPlanItem, number>>({ queryKey: crawlKeys.plans }, (current) => current && {
        ...current, items: current.items.map((item) => item.id === saved.id ? saved : item),
      });
    },
    onError: (error) => {
      pushError('Plan update failed', error);
      return queryClient.invalidateQueries({ queryKey: crawlKeys.plans });
    },
  });

  return <RecordTable title="Crawl Plans" description="Scheduled package tasks and their latest execution state." list={plans} rowKey={(row) => String(row.id)} searchPlaceholder="Plan ID or exact task name"
    rowTone={(row) => row.consecutive_failures ? 'bad' : row.enabled ? 'ok' : 'neutral'}
    columns={[
      { key: 'id', label: 'ID', className: 'record-mono', render: (row) => `#${row.id}` },
      { key: 'task', label: 'Task / scope', render: (row) => <RecordIdentity primary={row.task_name} secondary={`Package #${row.site_ai_package_id} · ${row.apex_domain_id === null ? 'all apexes' : `apex #${row.apex_domain_id}`}`} /> },
      { key: 'state', label: 'Status', render: (row) => <StatusBadge status={row.enabled ? 'enabled' : 'disabled'} /> },
      { key: 'schedule', label: 'Next run / interval', render: (row) => <RecordIdentity primary={formatTimestamp(row.next_run_at)} secondary={`Every ${row.interval_seconds}s · version ${row.schedule_version}`} /> },
      { key: 'errors', label: 'Failures', render: (row) => <RecordIdentity primary={row.consecutive_failures} secondary={row.last_error} /> },
    ]}
    actions={(row) => <button className="icon-button secondary" type="button" disabled={update.isPending} title={row.enabled ? 'Disable plan' : 'Enable plan'} aria-label={row.enabled ? `Disable ${row.task_name}` : `Enable ${row.task_name}`} onClick={() => update.mutate({ id: row.id, expectedScheduleVersion: row.schedule_version, enabled: !row.enabled })}>{row.enabled ? <CirclePause size={16} /> : <Play size={16} />}</button>}
  />;
};
