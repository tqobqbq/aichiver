import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';

interface RenderPreviewContextValue {
  previewHref: string | null;
  openPreview: (href: string) => void;
}

const RenderPreviewContext = createContext<RenderPreviewContextValue | null>(null);

export const RenderPreviewProvider = ({ children }: { children: ReactNode }) => {
  const [previewHref, setPreviewHref] = useState<string | null>(null);

  const openPreview = useCallback((href: string) => {
    setPreviewHref(href);
    document.getElementById('render-preview-panel')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }, []);

  const value = useMemo(() => ({ previewHref, openPreview }), [previewHref, openPreview]);

  return <RenderPreviewContext.Provider value={value}>{children}</RenderPreviewContext.Provider>;
};

export const useRenderPreview = (): RenderPreviewContextValue => {
  const context = useContext(RenderPreviewContext);
  if (!context) {
    throw new Error('useRenderPreview must be used within RenderPreviewProvider');
  }
  return context;
};
