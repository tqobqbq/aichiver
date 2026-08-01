import type { ReactNode } from 'react';
import type { StatusTone } from '../api/types';

interface PanelProps {
  title: string;
  pill?: string;
  pillTone?: StatusTone | null;
  headingActions?: ReactNode;
  wide?: boolean;
  className?: string;
  children: ReactNode;
}

export const Panel = ({ title, pill, pillTone, headingActions, wide = true, className, children }: PanelProps) => (
  <article className={['panel', wide ? 'wide' : '', className ?? ''].filter(Boolean).join(' ')}>
    <div className="section-heading">
      <h2>{title}</h2>
      <div className="heading-actions">
        {headingActions}
        {pill !== undefined ? <span className={`pill ${pillTone ?? ''}`.trim()}>{pill}</span> : null}
      </div>
    </div>
    {children}
  </article>
);

interface StatusCardProps {
  label: string;
  value: string;
  tone: StatusTone;
  detail: string;
  loading?: boolean;
}

export const StatusCard = ({ label, value, tone, detail, loading = false }: StatusCardProps) => (
  <article className="panel" aria-busy={loading}>
    <p className="label">{label}</p>
    {loading ? (
      <>
        <span className="skeleton" style={{ height: '1.6rem', marginTop: 12 }} />
        <span className="skeleton" style={{ height: '0.9rem', marginTop: 10, width: '70%' }} />
      </>
    ) : (
      <>
        <strong className={`status-value ${tone}`}>{value}</strong>
        <span className="detail">{detail}</span>
      </>
    )}
  </article>
);

interface ListProps<T> {
  items: T[];
  emptyLabel: string;
  loading?: boolean;
  className?: string;
  renderItem: (item: T, index: number) => ReactNode;
}

export const List = <T,>({ items, emptyLabel, loading = false, className, renderItem }: ListProps<T>) => (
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
