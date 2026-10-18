import type { ReactNode } from 'react';
import type { StatusTone } from '@/shared/lib/status';

interface PanelProps {
  title: string;
  pill?: string;
  pillTone?: StatusTone | null;
  actions?: ReactNode;
  children: ReactNode;
}

export const Panel = ({ title, pill, pillTone, actions, children }: PanelProps) => (
  <article className="panel">
    <div className="section-heading">
      <h2>{title}</h2>
      <div className="heading-actions">
        {pill !== undefined ? <span className={`pill ${pillTone ?? ''}`.trim()}>{pill}</span> : null}
        {actions}
      </div>
    </div>
    {children}
  </article>
);

interface ListProps<T> {
  items: T[];
  emptyLabel: string;
  loading?: boolean;
  className?: string;
  renderItem: (item: T, index: number) => ReactNode;
}

const List = <T,>({ items, emptyLabel, loading = false, className, renderItem }: ListProps<T>) => (
  <ul className={['list', className ?? ''].filter(Boolean).join(' ')}>
    {loading ? (
      <li className="empty" aria-busy="true">
        <span className="skeleton" style={{ height: '0.95rem', width: '60%' }} />
      </li>
    ) : items.length === 0 ? (
      <li className="empty">{emptyLabel}</li>
    ) : (
      items.map((item, index) => renderItem(item, index))
    )}
  </ul>
);

export const KeyValueList = ({
  rows,
  emptyLabel,
  loading = false,
}: {
  rows: Array<{ primary: string; secondary: string }>;
  emptyLabel: string;
  loading?: boolean;
}) => (
  <List
    items={rows}
    emptyLabel={emptyLabel}
    loading={loading}
    className="compact-list"
    renderItem={(row, index) => (
      <li key={`${row.primary}-${index}`}>
        <span>{row.primary}</span>
        <span className="secondary">{row.secondary}</span>
      </li>
    )}
  />
);
