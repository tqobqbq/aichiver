import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { useIsFetching, useQueryClient } from '@tanstack/react-query';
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
import { siteAiKeys } from '@/features/site_ai/api';
import { domainKeys } from '@/shared/api/domains';
import { navigate, SpaLink, usePathname } from '@/shared/lib/navigation';
import { useTheme } from '@/shared/lib/theme';

const AUTO_REFRESH_MS = 30_000;
const ROUTES = [
  { path: '/overview', label: 'Overview', icon: Gauge, queryRoots: [overviewKeys.all[0]], page: <OverviewPage /> },
  { path: '/archive', label: 'Archive', icon: Archive, queryRoots: [archiveKeys.all[0]], page: <ArchivePage /> },
  { path: '/crawl', label: 'Crawl', icon: Bot, queryRoots: [crawlKeys.all[0], domainKeys.all[0]], page: <CrawlPage /> },
  { path: '/site-ai', label: 'Site AI', icon: Braces, queryRoots: [siteAiKeys.all[0], domainKeys.all[0]], page: <SiteAiPage /> },
  { path: '/review', label: 'Review', icon: CheckSquare, queryRoots: [reviewKeys.all[0]], page: <ReviewPage /> },
] as const;

type AppRoute = (typeof ROUTES)[number];

const routeForPath = (pathname: string): AppRoute => (
  ROUTES.find((route) => pathname.startsWith(route.path)) ?? ROUTES[0]
);

const AppShell = ({ route, children }: { route: AppRoute; children: ReactNode }) => {
  const queryClient = useQueryClient();
  const { theme, toggleTheme } = useTheme();
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [updatedAt, setUpdatedAt] = useState(() => new Date());
  const ownsQuery = useCallback(
    (root: unknown) => route.queryRoots.some((queryRoot) => queryRoot === root),
    [route.queryRoots],
  );
  const isFetching = useIsFetching({ predicate: (query) => ownsQuery(query.queryKey[0]) });

  const refreshCurrent = useCallback(
    () => queryClient.invalidateQueries({ predicate: (query) => ownsQuery(query.queryKey[0]) }),
    [ownsQuery, queryClient],
  );

  useEffect(() => {
    if (!autoRefresh) return;
    const timer = window.setInterval(() => void refreshCurrent(), AUTO_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [autoRefresh, refreshCurrent]);

  useEffect(() => {
    if (!isFetching) setUpdatedAt(new Date());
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
            <span className="timestamp" aria-live="polite">{isFetching ? 'Refreshing' : updatedAt.toLocaleTimeString()}</span>
            <label className="toggle compact"><input type="checkbox" checked={autoRefresh} onChange={(event) => setAutoRefresh(event.target.checked)} /><span>Auto refresh</span></label>
            <button className="icon-button secondary" type="button" onClick={() => void refreshCurrent()} title="Refresh page" aria-label="Refresh page"><RefreshCw size={17} /></button>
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
