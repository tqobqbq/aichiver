import { readFileSync } from 'node:fs';
import { URL as NodeURL } from 'node:url';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const source = readFileSync(new NodeURL('../../../../src/aichiver/package_ui/assets/ui.js', import.meta.url), 'utf8');
const html = readFileSync(new NodeURL('../../../../src/aichiver/package_ui/assets/index.html', import.meta.url), 'utf8');
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });
const values = { name: 'server value', limit: null, ratio: null, enabled: false };
const field = (name: string, label: string, kind: string) => ({ name, label, kind, required: false, minimum: null, maximum: null, help: '', options: [] });
const config = {
  title: 'Library', links: [],
  settings: {
    description: 'Preferences', save_action: 'save_settings',
    fields: [field('name', 'Name', 'text'), field('limit', 'Limit', 'integer'), field('ratio', 'Ratio', 'number'), field('enabled', 'Enabled', 'boolean')],
  },
};
const settingsRead = vi.fn<() => Promise<Response>>();
const save = vi.fn<() => Promise<Response>>();
const requests = vi.fn<typeof fetch>();
const listeners: Array<[string, EventListener]> = [];
const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((yes) => { resolve = yes; });
  return { promise, resolve };
};
const boot = async (route = 'settings') => {
  history.replaceState(null, '', `/#${route}`);
  const script = source.replaceAll('__SITE_AI_FRONTEND_BASE__', '/package').replace(/^export /gm, '');
  // Run the standalone asset as copied into a package, while tracking listeners for cleanup.
  new Function('addEventListener', script)((type: string, listener: EventListener) => {
    listeners.push([type, listener]);
    window.addEventListener(type, listener);
  });
  await screen.findByRole('heading', { level: 1, name: route === 'settings' ? 'Settings' : 'Library' });
};
const navigate = async (route: 'home' | 'settings' | 'operations') => {
  history.replaceState(null, '', `/#${route}`);
  window.dispatchEvent(new HashChangeEvent('hashchange'));
  return screen.findByRole('heading', { level: 1, name: { home: 'Library', settings: 'Settings', operations: 'Operations' }[route] });
};
const submit = () => screen.getByRole('button', { name: 'Save settings' });

beforeEach(() => {
  document.body.innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;
  document.body.setAttribute('data-package-ui', '');
  settingsRead.mockReset().mockImplementation(async () => json(values));
  save.mockReset().mockImplementation(async () => json({ message: 'Saved once.' }));
  requests.mockReset().mockImplementation(async (url, options) => {
    if (options?.method === 'POST') return save();
    const path = new URL(String(url), location.origin).pathname;
    if (path.endsWith('/_ui/config')) return json(config);
    if (path.endsWith('/_ui/settings')) return settingsRead();
    if (path.endsWith('/_ui/home')) return json({ summary: 'Home summary' });
    if (path.endsWith('/_ui/operations')) return json({ text: 'Operator guide' });
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal('fetch', requests);
});
afterEach(() => {
  for (const [type, listener] of listeners.splice(0)) window.removeEventListener(type, listener);
  document.body.removeAttribute('data-package-ui');
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

describe('generated package settings', () => {
  it('sends blank optional numbers as null and retains the save result after reload', async () => {
    await boot();
    await userEvent.setup().click(submit());
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Saved once.'));
    await waitFor(() => expect(settingsRead).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(submit()).toBeEnabled());
    const post = requests.mock.calls.find(([, options]) => options?.method === 'POST');
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ action: 'save_settings', payload: values });
    expect(screen.getByRole('status')).toHaveTextContent('Saved once.');
    expect(document.querySelector('main')).not.toHaveAttribute('aria-live');
  });

  it('keeps confirmed save success visible when reading the saved state fails', async () => {
    await boot();
    const input = screen.getByLabelText('Name');
    settingsRead.mockResolvedValueOnce(new Response('Read is offline', { status: 503 }));
    await userEvent.setup().click(submit());
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Saved once. Could not reload settings: Read is offline'));
    expect(screen.getByLabelText('Name')).toBe(input);
    expect(input).toBeEnabled();
    expect(submit()).toBeEnabled();
    expect(save).toHaveBeenCalledTimes(1);
  });

  it.each(['action', 'reload'] as const)('keeps newer edits made while the %s is pending', async (phase) => {
    await boot();
    const input = screen.getByLabelText('Name');
    const button = submit();
    const pending = deferred<Response>();
    if (phase === 'action') save.mockReturnValueOnce(pending.promise);
    else settingsRead.mockReturnValueOnce(pending.promise);
    const user = userEvent.setup();
    await user.click(button);
    if (phase === 'reload') await waitFor(() => expect(settingsRead).toHaveBeenCalledTimes(2));
    expect(button).toBeDisabled();
    expect(input).toBeEnabled();
    await user.clear(input);
    await user.type(input, 'newer draft');

    pending.resolve(json(phase === 'action' ? { message: 'Saved once.' } : values));

    await waitFor(() => expect(button).toBeEnabled());
    expect(screen.getByLabelText('Name')).toBe(input);
    expect(input).toHaveValue('newer draft');
    expect(screen.getByRole('status')).toHaveTextContent('Saved once. Newer edits have not been saved.');
    expect(settingsRead).toHaveBeenCalledTimes(phase === 'action' ? 1 : 2);
    expect(save).toHaveBeenCalledTimes(1);
  });

  it.each(['action', 'reload'] as const)('does not replace another route when the %s finishes', async (phase) => {
    await boot();
    const button = submit();
    const pending = deferred<Response>();
    if (phase === 'action') save.mockReturnValueOnce(pending.promise);
    else settingsRead.mockReturnValueOnce(pending.promise);
    await userEvent.setup().click(button);
    if (phase === 'reload') await waitFor(() => expect(settingsRead).toHaveBeenCalledTimes(2));
    const heading = await navigate('home');

    pending.resolve(json(phase === 'action' ? { message: 'Saved once.' } : values));

    await waitFor(() => expect(button).toBeEnabled());
    expect(screen.getByRole('heading', { level: 1 })).toBe(heading);
    expect(screen.getByText('Home summary')).toBeVisible();
    expect(screen.queryByText('Saved once.')).not.toBeInTheDocument();
    expect(settingsRead).toHaveBeenCalledTimes(phase === 'action' ? 1 : 2);
  });

  it.each(['action', 'reload'] as const)('does not overwrite a newly opened settings form when the old %s finishes', async (phase) => {
    await boot();
    const oldButton = submit();
    const pending = deferred<Response>();
    if (phase === 'action') save.mockReturnValueOnce(pending.promise);
    else settingsRead.mockReturnValueOnce(pending.promise);
    const user = userEvent.setup();
    await user.click(oldButton);
    if (phase === 'reload') await waitFor(() => expect(settingsRead).toHaveBeenCalledTimes(2));
    await navigate('home');
    await navigate('settings');
    const input = screen.getByLabelText('Name');
    await user.clear(input);
    await user.type(input, 'new form draft');

    pending.resolve(json(phase === 'action' ? { message: 'Saved once.' } : values));

    await waitFor(() => expect(oldButton).toBeEnabled());
    expect(screen.getByLabelText('Name')).toBe(input);
    expect(input).toHaveValue('new form draft');
    expect(screen.getByRole('status')).toBeEmptyDOMElement();
    expect(settingsRead).toHaveBeenCalledTimes(phase === 'action' ? 2 : 3);
  });

  it('does not send a second action on another submit while saving', async () => {
    await boot();
    const pending = deferred<Response>();
    save.mockReturnValueOnce(pending.promise);
    const button = submit();
    fireEvent.submit(button.closest('form')!);
    fireEvent.submit(button.closest('form')!);
    expect(save).toHaveBeenCalledTimes(1);
    pending.resolve(json({ message: 'Saved once.' }));
    await waitFor(() => expect(submit()).toBeEnabled());
    expect(save).toHaveBeenCalledTimes(1);
  });
});

describe('generated package navigation and errors', () => {
  it('focuses the route heading after hash navigation, not initial load', async () => {
    await boot('home');
    expect(screen.getByRole('heading', { level: 1 })).not.toHaveFocus();
    const heading = await navigate('operations');
    expect(heading).toHaveFocus();
    expect(heading).toHaveAttribute('tabindex', '-1');
    expect(screen.getByRole('link', { name: 'Operations' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'Home' })).not.toHaveAttribute('aria-current');
  });

  it.each([
    [409, { detail: 'stale_revision' }, 'This page version has changed. Reload from the archive entry.'],
    [503, { detail: 'frontend_unavailable' }, 'This page is temporarily unavailable. Try again later.'],
    [503, { detail: 'action_outcome_indeterminate' }, 'The action outcome is unknown. Check its status before deciding whether to retry.'],
    [503, { status: 'maintenance', route_state: 'modifying' }, 'Script maintenance is in progress. Try again later.'],
  ] as const)('explains host error %s %j without automatically retrying actions', async (status, body, message) => {
    await boot();
    save.mockResolvedValueOnce(json(body, status));
    await userEvent.setup().click(submit());
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(message));
    expect(save).toHaveBeenCalledTimes(1);
    expect(settingsRead).toHaveBeenCalledTimes(1);
    expect(submit()).toBeEnabled();
  });
});
