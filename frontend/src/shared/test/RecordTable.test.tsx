import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { RecordTable } from '../components/RecordTable';
import { useRecordList, type ListParams, type RecordPage } from '../lib/recordList';

type Row = { id: number; name: string };
const page = (id: number, more = true): RecordPage<Row, number> => ({ items: [{ id, name: `Record ${id}` }], has_more: more, next_cursor: more ? id : null });
const setup = () => {
  const fetchPage = vi.fn<(params: ListParams<number>, signal: AbortSignal) => Promise<RecordPage<Row, number>>>().mockResolvedValue(page(0));
  const onAction = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const Example = () => {
    const list = useRecordList({ queryKey: ['records'], fetchPage });
    return <RecordTable title="Records" list={list} rowKey={(row) => String(row.id)} columns={[
      { key: 'id', label: 'ID', render: (row) => row.id },
      { key: 'name', label: 'Name', render: (row) => row.name },
    ]} actions={(row) => <button type="button" onClick={() => onAction(row.id)}>Retry record</button>} />;
  };
  render(<QueryClientProvider client={client}><Example /></QueryClientProvider>);
  return { fetchPage, onAction, client, user: userEvent.setup() };
};

it('uses a zero-valued cursor for adjacent pages and requests an arbitrary jump directly', async () => {
  const { fetchPage, user, onAction } = setup();
  await user.click(await screen.findByRole('button', { name: 'Retry record' }));
  expect(onAction).toHaveBeenCalledWith(0);
  fetchPage.mockResolvedValueOnce(page(-1));
  await user.click(screen.getByRole('button', { name: 'Records next page' }));
  expect(await screen.findByText('Record -1')).toBeVisible();
  expect(fetchPage).toHaveBeenLastCalledWith(expect.objectContaining({ cursor: 0, offset: 0, limit: 25 }), expect.any(AbortSignal));
  const jump = screen.getByRole('spinbutton', { name: 'Records page number' });
  await user.clear(jump);
  await user.type(jump, '12');
  fetchPage.mockResolvedValueOnce(page(-120));
  await user.click(screen.getByRole('button', { name: 'Go' }));
  expect(await screen.findByText('Record -120')).toBeVisible();
  expect(fetchPage).toHaveBeenLastCalledWith({ offset: 275, limit: 25, q: '', match: 'exact' }, expect.any(AbortSignal));
  expect(fetchPage).toHaveBeenCalledTimes(3);
});

it('resets pagination and cursors when searching or changing page size', async () => {
  const { fetchPage, user } = setup();
  await screen.findByText('Record 0');
  await user.click(screen.getByRole('button', { name: 'Records next page' }));
  await screen.findByText('Page 2');
  await user.type(screen.getByRole('searchbox'), 'example');
  await user.selectOptions(screen.getByRole('combobox', { name: 'Records search mode' }), 'contains');
  await user.click(screen.getByRole('button', { name: 'Search Records' }));
  await waitFor(() => expect(fetchPage).toHaveBeenLastCalledWith({ offset: 0, limit: 25, q: 'example', match: 'contains' }, expect.any(AbortSignal)));
  expect(screen.getByText('Page 1')).toBeVisible();
  await user.selectOptions(screen.getByRole('combobox', { name: 'Records rows per page' }), '50');
  await waitFor(() => expect(fetchPage).toHaveBeenLastCalledWith({ offset: 0, limit: 50, q: 'example', match: 'contains' }, expect.any(AbortSignal)));
});

it('retains stale data on refresh failure, retries the current page and disables Next at the end', async () => {
  const { fetchPage, client, user } = setup();
  await screen.findByText('Record 0');
  fetchPage.mockRejectedValueOnce(new Error('offline'));
  await act(() => client.invalidateQueries({ queryKey: ['records'] }));
  expect(screen.getByText('Record 0')).toBeVisible();
  expect(await screen.findByText(/Showing cached data.*offline/)).toBeVisible();
  fetchPage.mockResolvedValueOnce(page(0, false));
  await user.click(screen.getByRole('button', { name: 'Retry' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Records next page' })).toBeDisabled());
  expect(screen.getByRole('columnheader', { name: 'ID' })).toHaveAttribute('aria-sort', 'descending');
  expect(screen.getByRole('region', { name: 'Records scrollable records' })).toHaveAttribute('tabindex', '0');
});

it('recovers from an out-of-range jump using First without inventing totals', async () => {
  const { fetchPage, user } = setup();
  await screen.findByText('Record 0');
  fetchPage.mockResolvedValueOnce({ items: [], has_more: false, next_cursor: null });
  const jump = screen.getByRole('spinbutton', { name: 'Records page number' });
  await user.clear(jump);
  await user.type(jump, '100');
  await user.click(screen.getByRole('button', { name: 'Go' }));
  expect(await screen.findByText(/No matching records on page 100/)).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Records first page' }));
  expect(await screen.findByText('Record 0')).toBeVisible();
  expect(screen.getByText('Page 1')).toBeVisible();
});
