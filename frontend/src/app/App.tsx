import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { useIsFetching, useQueryClient } from '@tanstack/react-query';
import {
  Archive,
  BarChart3,
  Bot,
  Braces,
  CheckSquare,
  Database,
  Gauge,
  Moon,
  RefreshCw,
  Settings,
  Sun,
} from 'lucide-react';
import { ArchivePage } from '@/features/archive/Page';
import { archiveKeys } from '@/features/archive/api';
import { CrawlPage } from '@/features/crawl/Page';
import { crawlKeys } from '@/features/crawl/api';
import { DataPage } from '@/features/data/Page';
import { dataKeys } from '@/features/data/api';
import { OverviewPage } from '@/features/overview/Page';
import { overviewKeys } from '@/features/overview/api';
import { ReviewPage } from '@/features/review/Page';
import { reviewKeys } from '@/features/review/api';
import { SiteAiPage } from '@/features/site_ai/Page';
import { siteAiKeys } from '@/features/site_ai/api';
import { SettingsPage } from '@/features/settings/Page';
import { settingsKeys } from '@/features/settings/api';
import { navigate, SpaLink, usePathname } from '@/shared/lib/navigation';
import { useTheme } from '@/shared/lib/theme';

const AUTO_REFRESH_MS = 30_000;
const NAV_ITEMS = [
  { path: '/overview', label: 'Overview', icon: Gauge, queryRoot: overviewKeys.all[0] },
  { path: '/archive', label: 'Archive', icon: Archive, queryRoot: archiveKeys.all[0] },
  { path: '/crawl', label: 'Crawl', icon: Bot, queryRoot: crawlKeys.all[0] },
  { path: '/site-ai', label: 'Site AI', icon: Braces, queryRoot: siteAiKeys.all[0] },
  { path: '/data', label: 'Data', icon: Database, queryRoot: dataKeys.all[0] },
  { path: '/review', label: 'Review', icon: CheckSquare, queryRoot: reviewKeys.all[0] },
  { path: '/settings', label: 'Settings', icon: Settings, queryRoot: settingsKeys.all[0] },
] as const;

const AppShell = ({ pathname, children }: { pathname: string; children: ReactNode }) => {
  const queryClient = useQueryClient();
  const { theme, toggleTheme } = useTheme();
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [updatedAt, setUpdatedAt] = useState(() => new Date());
  const current = useMemo(
    () => NAV_ITEMS.find((item) => pathname.startsWith(item.path)) ?? NAV_ITEMS[0],
    [pathname],
  );
  const isFetching = useIsFetching({ predicate: (query) => query.queryKey[0] === current.queryRoot });

  const refreshCurrent = () =>
    queryClient.invalidateQueries({ predicate: (query) => query.queryKey[0] === current.queryRoot });

  useEffect(() => {
    if (!autoRefresh) return;
    const timer = window.setInterval(() => void refreshCurrent(), AUTO_REFRESH_MS);
    return () => window.clearInterval(timer);
    // Current route is the refresh boundary.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoRefresh, current.path]);

  useEffect(() => {
    if (!isFetching) setUpdatedAt(new Date());
  }, [isFetching]);

  return (
    <div className="app-frame">
      <aside className="sidebar">
        <div className="brand"><BarChart3 size={19} aria-hidden="true" /><span>Aichiver</span></div>
        <nav aria-label="Primary navigation">
          {NAV_ITEMS.map(({ path, label, icon: Icon }) => (
            <SpaLink key={path} href={path} className={pathname.startsWith(path) ? 'active' : ''}>
              <Icon size={18} aria-hidden="true" /><span>{label}</span>
            </SpaLink>
          ))}
        </nav>
      </aside>
      <div className="app-main">
        <header className="app-header">
          <div><p className="eyebrow">Operator Console</p><h1>{current.label}</h1></div>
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

const PAGES: Record<string, ReactNode> = {
  '/overview': <OverviewPage />,
  '/archive': <ArchivePage />,
  '/crawl': <CrawlPage />,
  '/site-ai': <SiteAiPage />,
  '/data': <DataPage />,
  '/review': <ReviewPage />,
  '/settings': <SettingsPage />,
};

const RoutedApp = () => {
  const pathname = usePathname();
  const route = NAV_ITEMS.find((item) => pathname.startsWith(item.path))?.path ?? '/overview';
  useEffect(() => {
    if (!(pathname in PAGES)) navigate(route, { replace: true });
  }, [pathname, route]);
  return <AppShell pathname={route}>{PAGES[route]}</AppShell>;
};

export const App = () => <RoutedApp />;
