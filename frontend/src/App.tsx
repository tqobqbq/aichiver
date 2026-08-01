import { useEffect, useMemo, useState } from 'react';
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
import { BrowserRouter, Navigate, NavLink, Outlet, Route, Routes, useLocation } from 'react-router-dom';
import { ArchivePage } from './pages/ArchivePage';
import { CrawlPage } from './pages/CrawlPage';
import { DataPage } from './pages/DataPage';
import { OverviewPage } from './pages/OverviewPage';
import { ReviewPage } from './pages/ReviewPage';
import { ScriptsPage } from './pages/ScriptsPage';
import { SettingsPage } from './pages/SettingsPage';
import { RenderPreviewProvider } from './lib/renderPreview';
import { useTheme } from './lib/theme';

const AUTO_REFRESH_MS = 30_000;
const NAV_ITEMS = [
  { path: '/overview', label: 'Overview', icon: Gauge, queries: ['readiness', 'operator', 'overview', 'executions', 'frontier-summary'] },
  { path: '/archive', label: 'Archive', icon: Archive, queries: ['archive'] },
  { path: '/crawl', label: 'Crawl', icon: Bot, queries: ['frontier', 'domains', 'executions', 'crawl-plans'] },
  { path: '/scripts', label: 'Scripts', icon: Braces, queries: ['files', 'llm-jobs', 'site-ai'] },
  { path: '/data', label: 'Data', icon: Database, queries: ['tables', 'table'] },
  { path: '/review', label: 'Review', icon: CheckSquare, queries: ['review', 'topic-review', 'human-label'] },
  { path: '/settings', label: 'Settings', icon: Settings, queries: ['settings'] },
] as const;

const AppShell = () => {
  const location = useLocation();
  const queryClient = useQueryClient();
  const { theme, toggleTheme } = useTheme();
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [updatedAt, setUpdatedAt] = useState(() => new Date());
  const current = useMemo(
    () => NAV_ITEMS.find((item) => location.pathname.startsWith(item.path)) ?? NAV_ITEMS[0],
    [location.pathname],
  );
  const isFetching = useIsFetching({ predicate: (query) => current.queries.includes(String(query.queryKey[0]) as never) });

  const refreshCurrent = () =>
    queryClient.invalidateQueries({ predicate: (query) => current.queries.includes(String(query.queryKey[0]) as never) });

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
        <div className="brand"><BarChart3 size={19} aria-hidden="true" /><span>WebArchiver</span></div>
        <nav aria-label="Primary navigation">
          {NAV_ITEMS.map(({ path, label, icon: Icon }) => (
            <NavLink key={path} to={path} className={({ isActive }) => (isActive ? 'active' : '')}>
              <Icon size={18} aria-hidden="true" /><span>{label}</span>
            </NavLink>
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
        <main className="page"><Outlet /></main>
      </div>
    </div>
  );
};

export const App = () => (
  <BrowserRouter>
    <RenderPreviewProvider>
      <Routes>
        <Route element={<AppShell />}>
          <Route index element={<Navigate to="/overview" replace />} />
          <Route path="overview" element={<OverviewPage />} />
          <Route path="archive" element={<ArchivePage />} />
          <Route path="crawl" element={<CrawlPage />} />
          <Route path="scripts" element={<ScriptsPage />} />
          <Route path="data" element={<DataPage />} />
          <Route path="review" element={<ReviewPage />} />
          <Route path="settings" element={<SettingsPage />} />
          <Route path="*" element={<Navigate to="/overview" replace />} />
        </Route>
      </Routes>
    </RenderPreviewProvider>
  </BrowserRouter>
);
