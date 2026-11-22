import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ToastProvider, useToast } from '@/shared/lib/toast';

const Controls = () => {
  const { pushError, pushToast } = useToast();
  return <>
    <button onClick={() => pushError('Save failed', new Error('Please retry the save'))}>Error</button>
    <button onClick={() => pushToast({ kind: 'success', title: 'Saved' })}>Success</button>
  </>;
};

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

it('keeps actionable errors until dismissal while successes expire', () => {
  render(<ToastProvider><Controls /></ToastProvider>);
  fireEvent.click(screen.getByRole('button', { name: 'Error' }));
  for (let index = 0; index < 5; index += 1) fireEvent.click(screen.getByRole('button', { name: 'Success' }));

  const error = screen.getByRole('alert');
  expect(error).toHaveTextContent('Save failed');
  expect(error).toHaveTextContent('Please retry the save');
  expect(screen.getAllByRole('status')).toHaveLength(5);
  expect(error.parentElement).not.toHaveAttribute('aria-live');

  act(() => vi.advanceTimersByTime(6000));

  expect(screen.queryByRole('status')).not.toBeInTheDocument();
  expect(screen.getByRole('alert')).toBe(error);
  fireEvent.click(within(error).getByRole('button', { name: 'Dismiss notification' }));
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});
