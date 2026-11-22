import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import html from '../../../index.html?raw';
import { useTheme } from '@/shared/lib/theme';

const prepaint = () => {
  const script = html.match(/<script>([\s\S]*?)<\/script>/)?.[1];
  expect(script).toBeDefined();
  new Function(script!)();
};
const ThemeToggle = () => {
  const { theme, toggleTheme } = useTheme();
  return <button onClick={toggleTheme}>{theme}</button>;
};

beforeEach(() => {
  localStorage.clear();
  delete document.documentElement.dataset.theme;
  vi.stubGlobal('matchMedia', vi.fn().mockReturnValue({ matches: true }));
});
afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  delete document.documentElement.dataset.theme;
});

it('sets the OS theme before React and initializes the hook from that same value', () => {
  prepaint();
  expect(document.documentElement.dataset.theme).toBe('dark');
  render(<ThemeToggle />);
  expect(screen.getByRole('button', { name: 'dark' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'dark' }));
  expect(document.documentElement.dataset.theme).toBe('light');
  expect(localStorage.getItem('aichiver-theme')).toBe('light');
});

it('prefers a saved theme and ignores an invalid saved value', () => {
  localStorage.setItem('aichiver-theme', 'light');
  prepaint();
  expect(document.documentElement.dataset.theme).toBe('light');
  localStorage.setItem('aichiver-theme', 'invalid');
  prepaint();
  expect(document.documentElement.dataset.theme).toBe('dark');
});
