export interface TableInfo {
  name: string;
  label?: string;
  exists?: boolean;
}

export interface TablesPayload { items?: TableInfo[] }
export type TableRow = Record<string, unknown>;
export interface TableRowsPayload {
  items?: TableRow[];
  columns?: string[];
  has_more?: boolean;
  next_cursor?: string | null;
}
export interface TableStat {
  name: string;
  exists: boolean;
  row_count?: number | null;
  estimated: boolean;
  column_count: number;
  index_count?: number;
  table_bytes?: number | null;
  index_bytes?: number | null;
  total_bytes?: number | null;
  analyzed_at?: number | null;
}
export interface TableStatsPayload {
  items?: TableStat[];
  extra_tables?: string[];
  count_strategy?: string;
}
export interface TableSchemaPayload {
  columns?: Array<{
    name: string;
    type: string;
    primary_key: boolean;
    sortable: boolean;
    filterable: boolean;
  }>;
}
