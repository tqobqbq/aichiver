import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { archiveApi } from '@/features/archive/api';
import { ArchivePage } from '@/features/archive/Page';
import { ToastProvider } from '@/shared/lib/toast';

afterEach(() => vi.restoreAllMocks());

describe('archive URL identities', () => {
  it('shows signed URL ids and Content-Type code 0', async () => {
    vi.spyOn(archiveApi, 'urls').mockResolvedValue({
      items: [{ kind: 'post', id: -2147483648, url: 'https://example.com/form', request_content_type_code: 0 }],
      has_more: false,
      next_cursor: null,
    });
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={queryClient}>
        <ToastProvider>
          <ArchivePage />
        </ToastProvider>
      </QueryClientProvider>,
    );

    await userEvent.setup().click(screen.getByRole('button', { name: 'Search' }));

    expect(await screen.findByText('POST identity #-2147483648 · Content-Type #0')).toBeVisible();
  });
});
