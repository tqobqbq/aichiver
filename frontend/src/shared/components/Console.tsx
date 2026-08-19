import type { ReactNode } from 'react';
import { AlertCircle, Inbox, LoaderCircle, RefreshCw } from 'lucide-react';

export const formatUnix = (value: unknown): string => {
  if (typeof value !== 'number') return 'Not recorded';
  return new Date(value * 1000).toLocaleString();
};

export const formatBytes = (value: unknown): string => {
  if (typeof value !== 'number') return 'Unknown';
  if (value < 1024) return `${value} B`;
  const units = ['KiB', 'MiB', 'GiB', 'TiB'];
  let size = value / 1024;
  let unit = units[0];
  for (let index = 1; index < units.length && size >= 1024; index += 1) {
    size /= 1024;
    unit = units[index];
  }
  return `${size.toFixed(size >= 10 ? 1 : 2)} ${unit}`;
};

export const QueryState = ({
  loading,
  error,
  empty,
  emptyLabel = 'No records',
  refreshing = false,
  staleError,
  onRetry,
  children,
}: {
  loading?: boolean;
  error?: Error | null;
  empty?: boolean;
  emptyLabel?: string;
  refreshing?: boolean;
  staleError?: Error | null;
  onRetry?: () => void;
  children: ReactNode;
}) => {
  if (loading) return <div className="state"><LoaderCircle className="spin" size={20} /><span>Loading</span></div>;
  if (error) return <div className="state error" role="alert"><AlertCircle size={20} /><span>{error.message}</span>{onRetry ? <button className="secondary small" type="button" onClick={onRetry}><RefreshCw size={14} />Retry</button> : null}</div>;
  if (empty) return <div className="state"><Inbox size={20} /><span>{emptyLabel}</span></div>;
  return <>{staleError ? <div className="query-stale" role="status"><AlertCircle size={14} /><span>Showing cached data. Refresh failed: {staleError.message}</span>{onRetry ? <button className="secondary small" type="button" onClick={onRetry}><RefreshCw size={14} />Retry</button> : null}</div> : refreshing ? <div className="query-refreshing" role="status"><LoaderCircle className="spin" size={14} />Refreshing</div> : null}{children}</>;
};

export const CursorLoadMore = ({
  hasMore,
  loading,
  error,
  onLoad,
  onRetry,
  label = 'Load more',
}: {
  hasMore?: boolean;
  loading?: boolean;
  error?: Error | null;
  onLoad: () => void;
  onRetry?: () => void;
  label?: string;
}) => {
  if (error) {
    return <div className="pagination-state error" role="alert"><span>{error.message}</span>{onRetry ? <button className="secondary small" type="button" onClick={onRetry}><RefreshCw size={14} />Retry</button> : null}</div>;
  }
  if (!hasMore) return null;
  return <button className="secondary load-more" type="button" disabled={loading} onClick={onLoad}>{loading ? <><LoaderCircle className="spin" size={15} />Loading</> : label}</button>;
};

export const JsonBlock = ({ value }: { value: unknown }) => (
  <pre className="code-block">{JSON.stringify(value, null, 2)}</pre>
);

export const PageSection = ({ title, actions, children, className = '' }: { title: string; actions?: ReactNode; children: ReactNode; className?: string }) => (
  <section className={`page-section ${className}`.trim()}>
    <div className="section-title"><h2>{title}</h2>{actions ? <div className="section-actions">{actions}</div> : null}</div>
    {children}
  </section>
);

export const StatusBadge = ({ children, tone = 'neutral' }: { children: ReactNode; tone?: 'ok' | 'warn' | 'bad' | 'info' | 'neutral' }) => (
  <span className={`badge ${tone}`}>{children}</span>
);

export const toneFor = (value: unknown): 'ok' | 'warn' | 'bad' | 'info' | 'neutral' => {
  const text = String(value ?? '').toLowerCase();
  if (['ok', 'ready', 'active', 'completed', 'good', 'relevant', 'strong', 'validated'].includes(text)) return 'ok';
  if (['failed', 'bad', 'blocked', 'banned', 'invalid'].includes(text)) return 'bad';
  if (['pending', 'queued', 'running', 'partial', 'weak', 'paused', 'degraded'].includes(text)) return 'warn';
  return text ? 'info' : 'neutral';
};
