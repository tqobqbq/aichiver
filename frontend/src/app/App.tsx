import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { useIsFetching, useQueryClient, type Query } from '@tanstack/react-query';
import {
  Archive,
  BarChart3,
  Bot,
  Braces,
  CheckSquare,
  Gauge,
  Moon,
  RefreshCw,
  Sun,
  Settings2,
} from 'lucide-react';
import { ArchivePage } from '@/features/archive/Page';
import { archiveKeys } from '@/features/archive/api';
import { CrawlPage } from '@/features/crawl/Page';
import { crawlKeys } from '@/features/crawl/api';
import { OverviewPage } from '@/features/overview/Page';
import { overviewKeys } from '@/features/overview/api';
import { ReviewPage } from '@/features/review/Page';
import { reviewKeys } from '@/features/review/api';
import { SiteAiPage } from '@/features/site_ai/Page';
import { LLMConfigurationPage } from '@/features/llm_config/Page';
import { llmConfigKey } from '@/features/llm_config/api';
import { siteAiKeys } from '@/features/site_ai/api';
import { domainKeys } from '@/shared/api/domains';
import { isLiveQuery, queryRecompute } from '@/shared/api/refresh';
import { navigate, SpaLink, usePathname } from '@/shared/lib/navigation';
import { useTheme } from '@/shared/lib/theme';

const AUTO_REFRESH_MS = 30_000;
const ROUTES = [
  { path: '/overview', label: 'Overview', icon: Gauge, queryRoots: [overviewKeys.all[0]], page: <OverviewPage /> },
  { path: '/archive', label: 'Archive', icon: Archive, queryRoots: [archiveKeys.all[0]], page: <ArchivePage /> },
  { path: '/crawl', label: 'Crawl', icon: Bot, queryRoots: [crawlKeys.all[0], domainKeys.all[0]], page: <CrawlPage /> },
  { path: '/site-ai', label: 'Site AI', icon: Braces, queryRoots: [siteAiKeys.all[0], domainKeys.all[0]], page: <SiteAiPage /> },
  { path: '/review', label: 'Review', icon: CheckSquare, queryRoots: [reviewKeys.all[0]], page: <ReviewPage /> },
  { path: '/llm-config', label: 'LLM 配置', icon: Settings2, queryRoots: [llmConfigKey[0]], page: <LLMConfigurationPage /> },
] as const;

type AppRoute = (typeof ROUTES)[number];

const routeForPath = (pathname: string): AppRoute => (
  ROUTES.find((route) => pathname.startsWith(route.path)) ?? ROUTES[0]
);

const AppShell = ({ route, children }: { route: AppRoute; children: ReactNode }) => {
  const queryClient = useQueryClient();
  const { theme, toggleTheme } = useTheme();
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [fetchedAt, setFetchedAt] = useState(() => new Date());
  // Neither refresh reaches content pinned to a commit OID: those bytes are
  // final for that OID, so re-reading them would only repeat work.
  const refreshable = useCallback(
    (query: Query) => route.queryRoots.some((queryRoot) => queryRoot === query.queryKey[0])
      && isLiveQuery(query),
    [route.queryRoots],
  );
  const isFetching = useIsFetching({ predicate: refreshable });

  // On a timer only live facts are re-read; counts keep the value the backend
  // measured, which travels with its own timestamp.
  const refreshLive = useCallback(
    () => queryClient.invalidateQueries({ predicate: refreshable }),
    [queryClient, refreshable],
  );
  // A manual refresh means the operator wants the newest numbers, so queries
  // carrying display counts run their recompute instead of a plain refetch.
  const refreshNow = useCallback(() => Promise.all([
    queryClient.invalidateQueries({
      predicate: (query) => refreshable(query) && queryRecompute(query) === null,
    }),
    ...queryClient.getQueryCache().findAll({ predicate: refreshable }).flatMap((query) => {
      const recompute = queryRecompute(query);
      return recompute ? [recompute()] : [];
    }),
  ]), [queryClient, refreshable]);

  useEffect(() => {
    if (!autoRefresh) return;
    const timer = window.setInterval(() => void refreshLive(), AUTO_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [autoRefresh, refreshLive]);

  useEffect(() => {
    if (!isFetching) setFetchedAt(new Date());
  }, [isFetching]);

  return (
    <div className="app-frame">
      <aside className="sidebar">
        <div className="brand"><BarChart3 size={19} aria-hidden="true" /><span>Aichiver</span></div>
        <nav aria-label="Primary navigation">
          {ROUTES.map(({ path, label, icon: Icon }) => (
            <SpaLink key={path} href={path} className={route.path === path ? 'active' : ''}>
              <Icon size={18} aria-hidden="true" /><span>{label}</span>
            </SpaLink>
          ))}
        </nav>
      </aside>
      <div className="app-main">
        <header className="app-header">
          <div><p className="eyebrow">Operator Console</p><h1>{route.label}</h1></div>
          <div className="header-tools">
            <span className="timestamp" aria-live="polite" title="Live facts last read; counts show when the backend measured them">{isFetching ? 'Refreshing' : `Live ${fetchedAt.toLocaleTimeString()}`}</span>
            <label className="toggle compact" title="Re-read live facts every 30 seconds"><input type="checkbox" checked={autoRefresh} onChange={(event) => setAutoRefresh(event.target.checked)} /><span>Auto refresh</span></label>
            <button className="icon-button secondary" type="button" onClick={() => void refreshNow()} title="Re-read live facts and recompute counts" aria-label="Refresh live facts and recompute counts"><RefreshCw size={17} /></button>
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

const RoutedApp = () => {
  const pathname = usePathname();
  const route = routeForPath(pathname);
  useEffect(() => {
    if (pathname !== route.path) navigate(route.path, { replace: true });
  }, [pathname, route.path]);
  return <AppShell route={route}>{route.page}</AppShell>;
};

export const App = () => <RoutedApp />;
