import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { ArrowDown, ArrowUp, Database, Search, X } from 'lucide-react';
import { dataApi, dataKeys } from './api';
import type { TableRow, TableSchemaPayload } from './types';
import { CursorLoadMore, PageSection, QueryState, StatusBadge, formatBytes, formatUnix } from '@/shared/components/Console';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '@/shared/lib/pagination';

type TableColumn = NonNullable<TableSchemaPayload['columns']>[number];

const cellText = (value: unknown): string => {
  if (value === null || value === undefined) return '';
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
};

const operationsFor = (column: TableColumn | undefined) => {
  if (!column) return [{ value: 'eq', label: 'Equals' }];
  const result = [{ value: 'eq', label: 'Equals' }];
  if (/(CHAR|TEXT|STRING|VARCHAR)/i.test(column.type)) result.unshift({ value: 'contains', label: 'Contains' });
  if (/(INT|NUMERIC|DECIMAL|FLOAT|REAL|DOUBLE|DATE|TIME)/i.test(column.type)) result.push({ value: 'gte', label: 'At least' }, { value: 'lte', label: 'At most' });
  return result;
};

export const DataPage = () => {
  const stats = useQuery({ queryKey: dataKeys.stats, queryFn: dataApi.stats });
  const tables = useQuery({ queryKey: dataKeys.tables, queryFn: dataApi.tables });
  const [tableName, setTableName] = useState('');
  const [sortBy, setSortBy] = useState('');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc');
  const [filterColumn, setFilterColumn] = useState('');
  const [filterValueInput, setFilterValueInput] = useState('');
  const [filterValue, setFilterValue] = useState('');
  const [filterOp, setFilterOp] = useState('eq');

  const existingTables = useMemo(() => (tables.data?.items ?? []).filter((item) => item.exists !== false), [tables.data]);
  useEffect(() => {
    if (!tableName && existingTables.length) setTableName(existingTables[0].name);
  }, [existingTables, tableName]);

  const schema = useQuery({ queryKey: dataKeys.schema(tableName), queryFn: () => dataApi.schema(tableName), enabled: Boolean(tableName) });
  useEffect(() => {
    const columns = schema.data?.columns ?? [];
    if (!columns.some((column) => column.name === sortBy && column.sortable)) {
      const fallback = columns.find((column) => column.primary_key && column.sortable) ?? columns.find((column) => column.sortable);
      setSortBy(fallback?.name ?? '');
    }
    if (filterColumn && !columns.some((column) => column.name === filterColumn && column.filterable)) {
      setFilterColumn(''); setFilterValue(''); setFilterValueInput('');
    }
  }, [filterColumn, schema.data, sortBy]);

  const rows = useInfiniteQuery({
    queryKey: dataKeys.rows(tableName, { sortBy, sortDir, filterColumn, filterOp, filterValue }),
    queryFn: ({ pageParam }) => dataApi.rows(tableName, {
      cursor: pageParam,
      sortBy,
      sortDir,
      filterColumn: filterValue && filterColumn ? filterColumn : undefined,
      filterOp: filterValue ? filterOp : undefined,
      filterValue: filterValue || undefined,
    }),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
    enabled: Boolean(tableName && schema.data && sortBy),
  });

  const schemaColumns = schema.data?.columns ?? [];
  const selectedFilterColumn = schemaColumns.find((column) => column.name === filterColumn);
  const filterOperations = operationsFor(selectedFilterColumn);
  const columns = rows.data?.pages[0]?.columns ?? schemaColumns.map((column) => column.name);
  const primaryKeys = schemaColumns.filter((column) => column.primary_key).map((column) => column.name);
  const rowItems = useMemo(() => flattenCursorPages(rows.data, (row: TableRow) => {
    const keys = primaryKeys.length ? primaryKeys : columns;
    return JSON.stringify(keys.map((key) => row[key]));
  }), [columns, primaryKeys, rows.data]);

  const changeTable = (name: string) => {
    setTableName(name); setSortBy(''); setSortDir('desc'); setFilterColumn(''); setFilterValue(''); setFilterValueInput(''); setFilterOp('eq');
  };
  const toggleSort = (column: string) => {
    if (sortBy === column) setSortDir((current) => current === 'asc' ? 'desc' : 'asc');
    else { setSortBy(column); setSortDir('asc'); }
  };
  const changeFilterColumn = (name: string) => {
    const column = schemaColumns.find((item) => item.name === name);
    setFilterColumn(name); setFilterValue(''); setFilterValueInput(''); setFilterOp(operationsFor(column)[0].value);
  };
  const applyFilter = (event: FormEvent) => { event.preventDefault(); setFilterValue(filterValueInput.trim()); };
  const clearFilter = () => { setFilterValue(''); setFilterValueInput(''); };

  return (
    <div className="page-stack">
      <PageSection title="Table Statistics" actions={stats.data?.count_strategy ? <StatusBadge tone="info">{stats.data.count_strategy.replaceAll('-', ' ')}</StatusBadge> : undefined}>
        <QueryState loading={stats.isPending} error={!stats.data ? stats.error : null} staleError={stats.data ? stats.error : null} empty={!stats.data?.items?.length} emptyLabel="No ORM tables are registered" refreshing={stats.isFetching && !stats.isPending} onRetry={() => void stats.refetch()}>
          {stats.data?.extra_tables?.length ? <div className="notice"><span>Unmapped tables</span><strong>{stats.data.extra_tables.join(', ')}</strong></div> : null}
          <div className="stats-grid">{(stats.data?.items ?? []).map((item) => <button type="button" disabled={!item.exists} className={`stat-tile ${tableName === item.name ? 'selected' : ''}`} key={item.name} onClick={() => changeTable(item.name)}><div><Database size={17} /><strong>{item.name}</strong></div><span>{item.exists ? `${item.row_count ?? 'n/a'}${item.estimated ? ' est.' : ''}` : 'Missing'}</span><small>{item.column_count} columns · {item.index_count ?? 0} indexes</small><small>table {formatBytes(item.table_bytes)} · index {formatBytes(item.index_bytes)} · total {formatBytes(item.total_bytes)}</small><small>analyzed {formatUnix(item.analyzed_at)}</small></button>)}</div>
        </QueryState>
      </PageSection>

      <PageSection title="Table Browser" actions={<select aria-label="Table" value={tableName} disabled={tables.isPending || !existingTables.length} onChange={(event) => changeTable(event.target.value)}>{existingTables.map((table) => <option key={table.name} value={table.name}>{table.label ?? table.name}</option>)}</select>}>
        <QueryState loading={tables.isPending} error={!tables.data ? tables.error : null} staleError={tables.data ? tables.error : null} empty={!existingTables.length} emptyLabel="No existing tables are available" refreshing={tables.isFetching && !tables.isPending} onRetry={() => void tables.refetch()}>
          <QueryState loading={schema.isPending} error={!schema.data ? schema.error : null} staleError={schema.data ? schema.error : null} empty={!schemaColumns.length} emptyLabel="This table has no visible columns" refreshing={schema.isFetching && !schema.isPending} onRetry={() => void schema.refetch()}>
            <form className="filter-bar" onSubmit={applyFilter}>
              <label className="field"><span>Column</span><select value={filterColumn} onChange={(event) => changeFilterColumn(event.target.value)}><option value="">No filter</option>{schemaColumns.filter((column) => column.filterable).map((column) => <option key={column.name} value={column.name}>{column.name}</option>)}</select></label>
              <label className="field"><span>Operation</span><select value={filterOp} disabled={!filterColumn} onChange={(event) => setFilterOp(event.target.value)}>{filterOperations.map((operation) => <option key={operation.value} value={operation.value}>{operation.label}</option>)}</select></label>
              <label className="field grow"><span>Value</span><input type="text" value={filterValueInput} disabled={!filterColumn} onChange={(event) => setFilterValueInput(event.target.value)} /></label>
              <button type="submit" disabled={!filterColumn || !filterValueInput.trim()}><Search size={17} />Filter</button>
              {filterValue ? <button className="icon-button secondary" type="button" title="Clear filter" aria-label="Clear filter" onClick={clearFilter}><X size={17} /></button> : null}
            </form>
            <QueryState loading={rows.isPending} error={!rowItems.length ? rows.error : null} staleError={rowItems.length && !rows.isFetchNextPageError ? rows.error : null} empty={!rowItems.length} emptyLabel="No rows match this view" refreshing={rows.isFetching && !rows.isPending && !rows.isFetchingNextPage} onRetry={() => void rows.refetch()}>
              <div className="table-wrap large"><table><thead><tr>{columns.map((column) => {
                const sortable = schemaColumns.find((item) => item.name === column)?.sortable;
                return <th key={column}><button type="button" className="table-sort" disabled={!sortable} onClick={() => toggleSort(column)}>{column}{sortBy === column ? sortDir === 'asc' ? <ArrowUp size={13} /> : <ArrowDown size={13} /> : null}</button></th>;
              })}</tr></thead><tbody>{rowItems.map((row, index) => <tr key={JSON.stringify(primaryKeys.length ? primaryKeys.map((key) => row[key]) : [index, ...columns.map((key) => row[key])])}>{columns.map((column) => <td key={column} title={cellText(row[column])}>{cellText(row[column])}</td>)}</tr>)}</tbody></table></div>
              <CursorLoadMore hasMore={rows.hasNextPage} loading={rows.isFetchingNextPage} error={cursorLoadError(rows)} onLoad={() => void rows.fetchNextPage()} onRetry={() => void rows.fetchNextPage()} />
            </QueryState>
          </QueryState>
        </QueryState>
      </PageSection>
    </div>
  );
};
