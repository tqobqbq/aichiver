import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { ArrowDown, ChevronLeft, ChevronRight, ChevronsLeft, LoaderCircle, Search, X } from 'lucide-react';
import { QueryState } from './Console';
import type { RecordList } from '@/shared/lib/recordList';
import type { StatusTone } from '@/shared/lib/status';
import './RecordTable.css';

export interface RecordColumn<T> {
  key: string;
  label: string;
  render: (row: T) => ReactNode;
  className?: string;
}

export const RecordTable = <T, C extends string | number = string>({
  title, description, list, columns, rowKey, rowTone, selectedKey, actions, toolbar,
  searchPlaceholder = 'ID or exact name', searchLabel = 'Search records', emptyLabel = 'No matching records',
  sortLabel = 'ID', searchEnabled = true,
}: {
  title: string;
  description?: ReactNode;
  list: RecordList<T, C>;
  columns: RecordColumn<T>[];
  rowKey: (row: T) => string;
  rowTone?: (row: T) => StatusTone;
  selectedKey?: string | null;
  actions?: (row: T) => ReactNode;
  toolbar?: ReactNode;
  searchPlaceholder?: string;
  searchLabel?: string;
  emptyLabel?: string;
  sortLabel?: string;
  searchEnabled?: boolean;
}) => {
  const id = useId();
  const [draft, setDraft] = useState(list.search.q);
  const [match, setMatch] = useState(list.search.match);
  const [jump, setJump] = useState(String(list.page));
  const viewport = useRef<HTMLDivElement>(null);
  useEffect(() => { setDraft(list.search.q); setMatch(list.search.match); }, [list.search]);
  useEffect(() => { setJump(String(list.page)); viewport.current?.scrollTo?.({ top: 0 }); }, [list.page, list.limit, list.search]);
  const { query, items, page, limit } = list;
  const busy = query.isFetching;
  return <section className="record-panel" aria-labelledby={`${id}-title`}>
    <header className="record-heading">
      <div><div className="record-title"><h2 id={`${id}-title`}>{title}</h2><span className="record-count" title="Rows on this page">{query.data ? `${items.length} rows` : '—'}</span></div>{description ? <p>{description}</p> : null}</div>
      <span className="record-order">{busy ? <LoaderCircle className="spin" size={14} aria-label="Refreshing" /> : <ArrowDown size={14} aria-hidden="true" />}{sortLabel} descending</span>
    </header>
    {(searchEnabled || toolbar) && <div className="record-toolbar">
      {searchEnabled && <form className="record-search" onSubmit={(event) => { event.preventDefault(); list.setSearch({ q: draft.trim(), match }); }}>
        <div className="record-search-input"><Search size={16} aria-hidden="true" /><input aria-label={searchLabel} type="search" value={draft} onChange={(event) => setDraft(event.target.value)} placeholder={searchPlaceholder} /></div>
        <select aria-label={`${title} search mode`} value={match} onChange={(event) => setMatch(event.target.value as typeof match)}><option value="exact">Exact match</option><option value="contains">Contains</option></select>
        <button className="secondary small" type="submit" aria-label={`Search ${title}`}>Search</button>
        {(draft || list.search.q) && <button className="icon-button secondary record-clear" type="button" aria-label={`Clear ${title} search`} onClick={() => { setDraft(''); list.setSearch({ q: '', match }); }}><X size={15} /></button>}
      </form>}
      {toolbar}
    </div>}
    <div className="record-content" aria-busy={busy}>
      <QueryState query={query} refreshing={false} empty={!items.length} emptyLabel={page > 1 ? `${emptyLabel} on page ${page}. Return to an earlier page.` : emptyLabel}>
        <div className="record-scroll" ref={viewport} tabIndex={0} role="region" aria-label={`${title} scrollable records`}>
          <table className="record-table">
            <caption className="sr-only">{title}, {sortLabel} descending, page {page}</caption>
            <thead><tr>{columns.map((column, index) => <th key={column.key} scope="col" className={column.className} aria-sort={index === 0 ? 'descending' : undefined}>{column.label}</th>)}{actions && <th scope="col" className="record-actions">Actions</th>}</tr></thead>
            <tbody>{items.map((row) => <tr key={rowKey(row)} data-tone={rowTone?.(row)} aria-current={rowKey(row) === selectedKey ? 'true' : undefined}>
              {columns.map((column) => <td key={column.key} className={column.className}>{column.render(row)}</td>)}
              {actions && <td className="record-actions"><div className="record-row-actions">{actions(row)}</div></td>}
            </tr>)}</tbody>
          </table>
        </div>
      </QueryState>
    </div>
    <footer className="record-pagination" aria-label={`${title} pagination`}>
      <div className="record-page-size"><select aria-label={`${title} rows per page`} value={limit} onChange={(event) => list.setLimit(Number(event.target.value))}>{[25, 50, 100].map((size) => <option key={size} value={size}>{size} / page</option>)}</select><span>{items.length ? `${(page - 1) * limit + 1}–${(page - 1) * limit + items.length}` : '0'} shown</span></div>
      <div className="record-page-controls">
        <button className="icon-button secondary" type="button" aria-label={`${title} first page`} disabled={page === 1 || busy} onClick={() => list.setPage(1)}><ChevronsLeft size={16} /></button>
        <button className="icon-button secondary" type="button" aria-label={`${title} previous page`} disabled={page === 1 || busy} onClick={() => list.setPage(page - 1)}><ChevronLeft size={16} /></button>
        <span className="record-current-page" aria-live="polite">Page {page}</span>
        <button className="icon-button secondary" type="button" aria-label={`${title} next page`} disabled={!query.data?.has_more || busy} onClick={() => list.setPage(page + 1)}><ChevronRight size={16} /></button>
        <form className="record-jump" onSubmit={(event) => { event.preventDefault(); const value = Number(jump); if (Number.isSafeInteger(value) && value >= 1 && (value - 1) * limit <= 2147483647) list.setPage(value); }}>
          <input aria-label={`${title} page number`} type="number" min="1" max={Math.floor(2147483647 / limit) + 1} step="1" required value={jump} onChange={(event) => setJump(event.target.value)} />
          <button className="secondary small" type="submit" disabled={busy}>Go</button>
        </form>
      </div>
    </footer>
  </section>;
};

export const RecordIdentity = ({ primary, secondary }: { primary: ReactNode; secondary?: ReactNode }) => <div className="record-identity"><strong title={typeof primary === 'string' ? primary : undefined}>{primary}</strong>{secondary != null && <small title={typeof secondary === 'string' ? secondary : undefined}>{secondary}</small>}</div>;
