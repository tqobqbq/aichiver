import { useEffect, useState } from 'react';

export type PanelTheme = 'light' | 'dark';

export interface MigagentPanelHandle {
  refresh?: () => Promise<void> | void;
  setTheme?: (theme: PanelTheme) => void;
  setRoute?: (route: string) => void;
  destroy?: () => void;
}

export interface MigagentPanelModule {
  mount: (
    element: HTMLElement,
    options?: Record<string, unknown>,
  ) => Promise<MigagentPanelHandle> | MigagentPanelHandle;
}

const currentTheme = (): PanelTheme =>
  typeof document !== 'undefined' && document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';

export const useDocumentTheme = (): PanelTheme => {
  const [theme, setTheme] = useState<PanelTheme>(currentTheme);
  useEffect(() => {
    if (typeof MutationObserver === 'undefined' || typeof document === 'undefined') return;
    const observer = new MutationObserver(() => setTheme(currentTheme()));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    return () => observer.disconnect();
  }, []);
  return theme;
};
