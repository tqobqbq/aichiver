import { getJson, queryString } from '@/shared/api/client';
import type { TableRowsPayload, TableSchemaPayload, TableStatsPayload, TablesPayload } from './types';

export const dataKeys = {
  all: ['data'] as const,
  stats: ['data', 'stats'] as const,
  tables: ['data', 'tables'] as const,
  schema: (name: string) => ['data', 'table', name, 'schema'] as const,
  rows: (name: string, options: unknown) => ['data', 'table', name, 'rows', options] as const,
};

export const dataApi = {
  tables: () => getJson<TablesPayload>('/api/tables'),
  rows: (name: string, options: {
    limit?: number;
    cursor?: string | null;
    sortBy?: string;
    sortDir?: string;
    filterColumn?: string;
    filterOp?: string;
    filterValue?: string;
  } = {}) => getJson<TableRowsPayload>(`/api/tables/${encodeURIComponent(name)}${queryString({
    limit: options.limit ?? 50,
    cursor: options.cursor,
    sort_by: options.sortBy,
    sort_dir: options.sortDir,
    filter_column: options.filterColumn,
    filter_op: options.filterOp,
    filter_value: options.filterValue,
  })}`),
  stats: () => getJson<TableStatsPayload>('/api/tables/stats'),
  schema: (name: string) =>
    getJson<TableSchemaPayload>(`/api/tables/${encodeURIComponent(name)}/schema`),
};
