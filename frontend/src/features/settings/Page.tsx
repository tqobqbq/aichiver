import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { RotateCcw, Save } from 'lucide-react';
import { settingsApi, settingsKeys } from './api';
import type { SettingItem } from './types';
import { PageSection, QueryState, StatusBadge, formatUnix } from '@/shared/components/Console';
import { useToast } from '@/shared/lib/toast';

const parseSettingValue = (item: SettingItem, value: boolean | string): boolean | number => {
  if (item.type === 'bool') return Boolean(value);
  const text = String(value).trim();
  if (!text || (item.type === 'int' && !/^-?\d+$/.test(text))) throw new Error(item.type === 'int' ? 'Enter a whole number' : 'Enter a valid number');
  const parsed = Number(text);
  if (!Number.isFinite(parsed)) throw new Error('Enter a valid number');
  if (item.minimum !== null && item.minimum !== undefined && parsed < item.minimum) throw new Error(`Value must be at least ${item.minimum}`);
  if (item.maximum !== null && item.maximum !== undefined && parsed > item.maximum) throw new Error(`Value must be at most ${item.maximum}`);
  return parsed;
};

const SettingControl = ({ item }: { item: SettingItem }) => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const desired = item.override_value ?? item.active_value;
  const [value, setValue] = useState<boolean | string>(typeof desired === 'boolean' ? desired : String(desired));
  const [dirty, setDirty] = useState(false);
  useEffect(() => {
    if (!dirty) setValue(typeof desired === 'boolean' ? desired : String(desired));
  }, [desired, dirty]);

  const save = useMutation({
    mutationFn: () => settingsApi.save(item.key, parseSettingValue(item, value)),
    onSuccess: () => {
      setDirty(false);
      pushToast({ kind: 'success', title: `${item.key} saved` });
      void queryClient.invalidateQueries({ queryKey: settingsKeys.all });
    },
    onError: (error) => pushError('Setting save failed', error),
  });
  const reset = useMutation({
    mutationFn: () => settingsApi.reset(item.key),
    onSuccess: () => {
      setDirty(false);
      pushToast({ kind: 'success', title: `${item.key} reset` });
      void queryClient.invalidateQueries({ queryKey: settingsKeys.all });
    },
    onError: (error) => pushError('Setting reset failed', error),
  });
  const busy = save.isPending || reset.isPending;

  return (
    <div className="setting-row">
      <div className="setting-copy">
        <div><strong>{item.key}</strong><StatusBadge tone={item.apply_mode === 'restart-required' ? 'warn' : 'info'}>{item.apply_mode}</StatusBadge></div>
        <p>{item.description}</p>
        <dl className="setting-values"><div><dt>Default</dt><dd>{String(item.default_value)}</dd></div><div><dt>Override</dt><dd>{item.override_value === null || item.override_value === undefined ? 'None' : String(item.override_value)}</dd></div><div><dt>Active</dt><dd>{String(item.active_value)}</dd></div><div><dt>Pending</dt><dd>{item.pending_value === null || item.pending_value === undefined ? 'None' : String(item.pending_value)}</dd></div></dl>
        <small>{item.apply_mode === 'next-run' ? 'Used by the next operation' : item.apply_mode === 'restart-required' ? `Requires restart${item.restart_targets?.length ? `: ${item.restart_targets.join(', ')}` : ''}` : 'Applied live'}{item.updated_at ? ` · updated ${formatUnix(item.updated_at)}` : ''}</small>
      </div>
      <div className="setting-input">
        {item.type === 'bool' ? <label className="toggle"><input type="checkbox" checked={Boolean(value)} disabled={busy} onChange={(event) => { setValue(event.target.checked); setDirty(true); }} /><span>{Boolean(value) ? 'Enabled' : 'Disabled'}</span></label> : <input aria-label={item.key} type="number" min={item.minimum ?? undefined} max={item.maximum ?? undefined} step={item.type === 'int' ? 1 : 'any'} value={String(value)} disabled={busy} onChange={(event) => { setValue(event.target.value); setDirty(true); }} />}
        <button className="icon-button" type="button" title="Save setting" aria-label={`Save ${item.key}`} disabled={!dirty || busy} onClick={() => save.mutate()}><Save size={16} /></button>
        <button className="icon-button secondary" type="button" title="Reset override" aria-label={`Reset ${item.key}`} disabled={item.override_value === null || item.override_value === undefined || busy} onClick={() => reset.mutate()}><RotateCcw size={16} /></button>
      </div>
    </div>
  );
};

export const SettingsPage = () => {
  const settings = useQuery({ queryKey: settingsKeys.all, queryFn: settingsApi.get });
  const categories = useMemo(() => {
    const result = new Map<string, SettingItem[]>();
    for (const item of settings.data?.editable ?? []) result.set(item.category, [...(result.get(item.category) ?? []), item]);
    return result;
  }, [settings.data]);
  const pending = settings.data?.editable?.filter((item) => item.pending_value !== null && item.pending_value !== undefined) ?? [];

  return (
    <div className="page-stack">
      {pending.length ? <div className="restart-banner"><strong>Restart pending</strong><span>{pending.map((item) => `${item.key}${item.restart_targets?.length ? ` (${item.restart_targets.join(', ')})` : ''}`).join(' · ')}</span></div> : null}
      <QueryState loading={settings.isPending} error={!settings.data ? settings.error : null} staleError={settings.data ? settings.error : null} empty={!settings.data?.editable?.length} emptyLabel="No runtime settings are editable" refreshing={settings.isFetching && !settings.isPending} onRetry={() => void settings.refetch()}>
        {[...categories.entries()].map(([category, items]) => <PageSection title={category} key={category}><div className="settings-list">{items.map((item) => <SettingControl item={item} key={item.key} />)}</div></PageSection>)}
      </QueryState>
      <PageSection title="Environment Configuration">
        <QueryState loading={settings.isPending} error={!settings.data ? settings.error : null} staleError={settings.data ? settings.error : null} empty={!settings.data?.read_only?.length} emptyLabel="No environment settings are exposed" refreshing={settings.isFetching && !settings.isPending} onRetry={() => void settings.refetch()}><div className="readonly-grid">{(settings.data?.read_only ?? []).map((item) => <div key={item.key}><strong>{item.key}</strong><span>{String(item.value ?? 'Not configured')}</span><StatusBadge tone="neutral">{item.apply_mode ?? 'restart-required'}</StatusBadge></div>)}</div></QueryState>
      </PageSection>
    </div>
  );
};
