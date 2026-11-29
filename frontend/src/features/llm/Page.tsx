import { useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { siteAiKeys } from '@/features/site_ai/api';
import {
  useDocumentTheme,
  type MigagentPanelHandle,
  type MigagentPanelModule,
} from '@/shared/lib/migagentPanel';
import { navigate, useLocation } from '@/shared/lib/navigation';
import { useToast } from '@/shared/lib/toast';

const PANEL_BASE_URL = '/api/site-ai/llm-config';

export type { MigagentPanelHandle, MigagentPanelModule };

export const conversationHref = (id?: number | null, packageId?: number | null) => {
  const path = id == null ? '/llm/conversations' : `/llm/conversations/${id}`;
  return packageId == null ? path : `${path}?package_id=${packageId}`;
};

export const defaultLoadLLMPanel = (baseUrl = PANEL_BASE_URL): Promise<MigagentPanelModule> =>
  import(/* @vite-ignore */ `${baseUrl}/panel.js`) as Promise<MigagentPanelModule>;

export const LLMPage = ({
  baseUrl = PANEL_BASE_URL,
  loadPanel = defaultLoadLLMPanel,
  loadConversationsPanel,
}: {
  baseUrl?: string;
  loadPanel?: (baseUrl: string) => Promise<MigagentPanelModule>;
  loadConversationsPanel?: (baseUrl: string) => Promise<MigagentPanelModule>;
}) => {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const handleRef = useRef<MigagentPanelHandle | null>(null);
  const location = useLocation();
  const route = `${location.pathname}${location.search}`;
  const routeRef = useRef(route);
  routeRef.current = route;
  const theme = useDocumentTheme();
  const themeRef = useRef(theme);
  themeRef.current = theme;
  const queryClient = useQueryClient();
  const { pushToast, pushError } = useToast();
  const callbacksRef = useRef({ pushToast, pushError, queryClient });
  callbacksRef.current = { pushToast, pushError, queryClient };
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const element = hostRef.current;
    if (!element) return;
    let active = true;
    setError(null);

    Promise.resolve(loadPanel(baseUrl))
      .then((mod) =>
        active
          ? mod.mount(element, {
              baseUrl,
              embedded: true,
              initialTab: 'conversations',
              theme: themeRef.current,
              routeBase: '/llm',
              route: routeRef.current,
              onNavigate: (href: string) => navigate(href),
              onToast: ({ kind, title, body }: { kind?: string; title: string; body?: string }) => {
                if (kind === 'error') {
                  callbacksRef.current.pushError(title, body ? new Error(body) : new Error(title));
                } else {
                  callbacksRef.current.pushToast({ kind: 'success', title, body });
                }
              },
              onMutate: () => {
                void callbacksRef.current.queryClient.invalidateQueries({ queryKey: siteAiKeys.jobs });
                void callbacksRef.current.queryClient.invalidateQueries({ queryKey: siteAiKeys.packages });
              },
              ...(loadConversationsPanel ? { loadConversationsPanel } : {}),
            })
          : null,
      )
      .then((mounted) => {
        if (!mounted) return;
        if (!active) {
          mounted.destroy?.();
        } else {
          handleRef.current = mounted;
          mounted.setTheme?.(themeRef.current);
          mounted.setRoute?.(routeRef.current);
        }
      })
      .catch((err: unknown) => {
        if (active) setError(err instanceof Error ? err.message : String(err));
      });

    return () => {
      active = false;
      handleRef.current?.destroy?.();
      handleRef.current = null;
    };
  }, [baseUrl, loadPanel, loadConversationsPanel]);

  useEffect(() => {
    handleRef.current?.setRoute?.(route);
  }, [route]);

  useEffect(() => {
    handleRef.current?.setTheme?.(theme);
  }, [theme]);

  return (
    <div lang="zh-CN">
      {error ? (
        <div role="alert" className="state-box error">
          无法加载 LLM 面板：{error}
        </div>
      ) : null}
      <div ref={hostRef} data-testid="migagent-panel-host" />
    </div>
  );
};
