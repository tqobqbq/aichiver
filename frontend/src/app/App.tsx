import { lazy, Suspense, useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { useIsFetching, useQueryClient } from '@tanstack/react-query';
import { Archive, BarChart3, Bot, Braces, CheckSquare, Gauge, MessageSquare, Moon, RefreshCw, Sun, Settings2 } from 'lucide-react';
import { ArchivePage } from '@/features/archive/Page';
import { CrawlPage } from '@/features/crawl/Page';
import { OperatorDashboard } from '@/features/overview/OperatorDashboard';
import { ReviewPage } from '@/features/review/Page';
import { SiteAiWorkspace } from '@/features/site_ai/Workspace';
import { LLMConfigurationPage } from '@/features/llm_config/Page';
import '@/shared/api/refresh';
import { navigate, SpaLink, usePathname } from '@/shared/lib/navigation';
import { useTheme } from '@/shared/lib/theme';

const AUTO_REFRESH_MS = 30_000;
const ConversationsPage = lazy(() => import('@/features/conversations/Page').then(module => ({ default: module.ConversationsPage })));
const ROUTES = [
  { path: '/overview', label: 'Overview', icon: Gauge, page: <OperatorDashboard /> },
  { path: '/archive', label: 'Archive', icon: Archive, page: <ArchivePage /> },
  { path: '/crawl', label: 'Crawl', icon: Bot, page: <CrawlPage /> },
  { path: '/site-ai', label: 'Site AI', icon: Braces, page: <SiteAiWorkspace /> },
  { path: '/conversations', label: 'LLM 对话', icon: MessageSquare, page: <ConversationsPage /> },
  { path: '/review', label: 'Review', icon: CheckSquare, page: <ReviewPage /> },
  { path: '/llm-config', label: 'LLM 配置', icon: Settings2, page: <LLMConfigurationPage /> },
] as const;

type AppRoute = (typeof ROUTES)[number];

const routeForPath = (pathname: string): AppRoute => (
  ROUTES.find((route) => pathname === route.path || pathname.startsWith(`${route.path}/`)) ?? ROUTES[0]
);

const AppShell = ({ route, children }: { route: AppRoute; children: ReactNode }) => {
  const queryClient = useQueryClient();
  const { theme, toggleTheme } = useTheme();
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [fetchedAt, setFetchedAt] = useState<{ path: string; time: Date } | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const refreshPending = useRef(false);
  const isFetching = useIsFetching({ type: 'active', predicate: (query) => !query.isStatic() });

  const refreshLive = useCallback(async (automatic = false) => {
    if (refreshPending.current) return;
    refreshPending.current = true;
    setRefreshing(true);
    const path = window.location.pathname;
    const queries = queryClient.getQueryCache().findAll({
      type: 'active',
      predicate: (query) => !query.isStatic() && !query.isDisabled()
        && (!automatic || query.meta?.autoRefresh !== false),
    });
    const updates = new Map(queries.map((query) => [query, query.state.dataUpdateCount]));
    try {
      // Refetch waits for all reads, including failures, without invalidating other pages.
      await queryClient.refetchQueries({ predicate: (query) => queries.includes(query) }, { cancelRefetch: false });
      if (queries.length && window.location.pathname === path
        && queries.every((query) => query.state.status === 'success'
          && query.state.fetchStatus === 'idle' && query.state.dataUpdateCount > updates.get(query)!)) {
        setFetchedAt({ path, time: new Date() });
      }
    } finally {
      refreshPending.current = false;
      setRefreshing(false);
    }
  }, [queryClient]);

  useEffect(() => {
    if (!autoRefresh) return;
    const timer = window.setInterval(() => void refreshLive(true), AUTO_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [autoRefresh, refreshLive]);

  return (
    <div className="app-frame">
      <aside className="sidebar">
        <div className="brand"><BarChart3 size={19} aria-hidden="true" /><span>Aichiver</span></div>
        <nav aria-label="Primary navigation">
          {ROUTES.map(({ path, label, icon: Icon }) => (
            <SpaLink key={path} href={path} aria-current={route.path === path ? 'page' : undefined}>
              <Icon size={18} aria-hidden="true" /><span lang={path === '/llm-config' || path === '/conversations' ? 'zh-CN' : undefined}>{label}</span>
            </SpaLink>
          ))}
        </nav>
      </aside>
      <div className="app-main">
        <header className="app-header">
          <div><p className="eyebrow">Operator Console</p><h1 tabIndex={-1} lang={route.path === '/llm-config' || route.path === '/conversations' ? 'zh-CN' : undefined}>{route.label}</h1></div>
          <div className="header-tools">
            <span className="timestamp" title="Last successful live refresh; counts show when the backend measured them">{isFetching ? 'Refreshing' : fetchedAt?.path === window.location.pathname ? `Live ${fetchedAt.time.toLocaleTimeString()}` : 'Live not refreshed'}</span>
            <label className="toggle compact" title="Re-read live facts every 30 seconds"><input type="checkbox" checked={autoRefresh} onChange={(event) => setAutoRefresh(event.target.checked)} /><span>Auto refresh</span></label>
            <button className="icon-button secondary" type="button" disabled={refreshing} aria-busy={refreshing} onClick={() => void refreshLive()} title="Re-read live facts" aria-label="Refresh live facts"><RefreshCw size={17} /></button>
            <button className="icon-button secondary" type="button" onClick={toggleTheme} title={`Use ${theme === 'light' ? 'dark' : 'light'} theme`} aria-label="Toggle theme">
              {theme === 'light' ? <Moon size={17} /> : <Sun size={17} />}
            </button>
          </div>
        </header>
        <main className="page">{children}</main>
      </div>
    </div>
  );
};

export const App = () => {
  const pathname = usePathname();
  const route = routeForPath(pathname);
  useEffect(() => {
    if (pathname !== route.path && route.path !== '/conversations') navigate(route.path, { replace: true });
    document.title = `${route.label} · Aichiver`;
  }, [pathname, route.path, route.label]);
  return <AppShell route={route}><Suspense fallback={<div className="state">Loading</div>}>{route.page}</Suspense></AppShell>;
};
