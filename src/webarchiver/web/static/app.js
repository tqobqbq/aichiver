const endpoints = {
  readiness: '/api/readiness',
  overview: '/api/overview',
  frontierSummary: '/api/frontier/summary',
  captures: '/api/captures',
  captureExecute: '/api/captures/execute',
  frontierRunNext: '/api/frontier/run-next',
  generatedScripts: '/api/generated-scripts',
  proxies: '/api/proxies',
  search: '/api/search',
  tables: '/api/tables',
};

const text = (id, value) => {
  const element = document.getElementById(id);
  if (element) {
    element.textContent = value;
  }
};

const setStatusClass = (id, status) => {
  const element = document.getElementById(id);
  if (!element) {
    return;
  }
  element.classList.remove('ok', 'warn', 'bad', 'info');
  if (status === 'ready' || status === 'configured') {
    element.classList.add('ok');
  } else if (status === 'needs_review' || status === 'not_ready') {
    element.classList.add('warn');
  } else if (status === 'error' || status === 'not_configured') {
    element.classList.add('bad');
  } else {
    element.classList.add('info');
  }
};

const fetchJson = async (url) => {
  const response = await fetch(url, { headers: { accept: 'application/json' } });
  if (!response.ok) {
    throw new Error(`${response.status} ${response.statusText}`);
  }
  return response.json();
};

const postJson = async (url, payload = {}) => {
  const response = await fetch(url, {
    method: 'POST',
    headers: {
      accept: 'application/json',
      'content-type': 'application/json',
    },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`${response.status} ${response.statusText}${detail ? `: ${detail}` : ''}`);
  }
  return response.json();
};

const deleteJson = async (url) => {
  const response = await fetch(url, {
    method: 'DELETE',
    headers: { accept: 'application/json' },
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`${response.status} ${response.statusText}${detail ? `: ${detail}` : ''}`);
  }
  return response.json();
};

const renderList = (id, rows, emptyLabel, formatRow) => {
  const list = document.getElementById(id);
  if (!list) {
    return;
  }
  list.replaceChildren();
  if (!rows.length) {
    const item = document.createElement('li');
    item.textContent = emptyLabel;
    list.appendChild(item);
    return;
  }
  for (const row of rows) {
    const item = document.createElement('li');
    const [primary, secondary] = formatRow(row);
    const primaryText = document.createElement('span');
    primaryText.textContent = primary;
    const secondaryText = document.createElement('span');
    secondaryText.textContent = secondary;
    item.append(primaryText, secondaryText);
    list.appendChild(item);
  }
};

const actionLink = (href, label) => {
  const link = document.createElement('a');
  link.href = href;
  link.target = '_blank';
  link.rel = 'noreferrer';
  link.textContent = label;
  return link;
};

const replayRenderHref = (captureKind, captureId) => `/api/replay/${captureKind}/${captureId}/render`;

const renderPreviewButton = (href, label = 'preview') => {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = label;
  button.addEventListener('click', () => {
    const frame = document.getElementById('render-frame');
    if (frame) {
      frame.src = href;
      text('render-preview-status', href);
    }
  });
  return button;
};

const renderActionResults = (rows) => {
  const list = document.getElementById('crawl-result-list');
  if (!list) {
    return;
  }
  list.replaceChildren();
  if (!rows.length) {
    const item = document.createElement('li');
    item.textContent = 'No action results yet';
    list.appendChild(item);
    return;
  }
  for (const row of rows) {
    const item = document.createElement('li');
    const primary = document.createElement('span');
    primary.textContent = row.primary;
    const secondary = document.createElement('span');
    secondary.textContent = row.secondary;
    if (row.renderHref) {
      secondary.append(' / ', actionLink(row.renderHref, 'render'));
      secondary.append(' / ', renderPreviewButton(row.renderHref));
    }
    item.append(primary, secondary);
    list.appendChild(item);
  }
};

const captureResultRow = (payload) => {
  const captureKind = payload.capture_kind;
  const captureId = payload.capture_id;
  return {
    primary: payload.url || 'capture',
    secondary: captureKind && captureId
      ? `${captureKind} #${captureId} / script ${payload.script_id ?? 'unknown'}`
      : payload.status || payload.reason || 'submitted',
    renderHref: captureKind && captureId ? replayRenderHref(captureKind, captureId) : null,
  };
};

const frontierResultRow = (payload, index) => ({
  primary: payload?.url || payload?.selected_url || `frontier run ${index + 1}`,
  secondary: payload?.capture_kind && payload?.capture_id
    ? `${payload.capture_kind} #${payload.capture_id}`
    : payload?.status || payload?.reason || 'completed',
  renderHref: payload?.capture_kind && payload?.capture_id
    ? replayRenderHref(payload.capture_kind, payload.capture_id)
    : null,
});

const renderReadiness = (payload) => {
  const summary = payload.readiness_summary || {};
  const status = summary.status || 'unknown';
  text('readiness-status', status.replaceAll('_', ' '));
  setStatusClass('readiness-status', status);
  const reasons = Array.isArray(summary.reasons) ? summary.reasons : [];
  text('readiness-detail', reasons.length ? reasons[0] : 'No readiness reasons reported');

  const provider = payload.ai_provider || {};
  const providerStatus = provider.status || 'unknown';
  text('ai-provider-status', providerStatus.replaceAll('_', ' '));
  setStatusClass('ai-provider-status', providerStatus);
  text('ai-provider-detail', [provider.provider_name, provider.model].filter(Boolean).join(' / ') || 'Provider metadata unavailable');

  const search = payload.search || {};
  const searchableCaptures = search.capture_count ?? 0;
  const metadataVisible = search.metadata_search_visible !== false;
  const contentSearch = search.content_search_enabled === true ? 'content enabled' : 'metadata only';
  text('search-metadata-status', `${searchableCaptures} captures`);
  setStatusClass('search-metadata-status', metadataVisible ? (searchableCaptures > 0 ? 'ready' : 'info') : 'error');
  text(
    'search-metadata-detail',
    search.ranking_visible === false
      ? 'Ranking unavailable'
      : `${contentSearch} / ranked search visible`,
  );

  const governance = payload.governance || {};
  const activeRoutePackages = governance.active_route_package_count ?? 0;
  const routePackages = governance.route_package_count ?? 0;
  const routePackageStatuses = governance.route_package_status_counts || {};
  const trialRoutePackages = routePackageStatuses.trial ?? 0;
  text('route-package-status', `${activeRoutePackages} active`);
  setStatusClass('route-package-status', activeRoutePackages > 0 ? 'ready' : routePackages > 0 ? 'needs_review' : 'info');
  text('route-package-detail', `${routePackages} total / ${trialRoutePackages} trial`);
};

const renderCaptures = (payload) => {
  const captures = payload.items || [];
  text('recent-capture-count', `${captures.length} shown`);
  renderList('recent-capture-list', captures, 'No captures yet', (capture) => [
    `${capture.kind} #${capture.id}`,
    `${capture.http_status ?? 'no status'} / ${capture.final_url || 'unknown URL'}`,
  ]);
  const list = document.getElementById('recent-capture-list');
  if (!list) {
    return;
  }
  Array.from(list.children).forEach((item, index) => {
    const capture = captures[index];
    if (!capture) {
      return;
    }
    const secondary = item.lastElementChild;
    const renderHref = replayRenderHref(capture.kind, capture.id);
    secondary?.append(' / ', actionLink(renderHref, 'render'), ' / ', renderPreviewButton(renderHref));
  });
};

const renderOverview = (payload) => {
  const recent = payload.recent || {};
  const routePackageTrials = recent.route_package_trial_runs || [];
  const scriptTrials = recent.trials || [];
  const reviewRows = routePackageTrials.length ? routePackageTrials : scriptTrials;
  const formatRow = routePackageTrials.length ? (row) => [
    `Package ${row.package_id} trial ${row.id}`,
    `${row.status || 'unknown'} / ${row.acceptance_status || 'not evaluated'} / ${row.successful_url_count ?? 0}/${row.executed_url_count ?? 0} ok`,
  ] : (row) => [
    `Script ${row.script_id}`,
    row.self_validation_passed ? 'validated' : row.success ? 'captured' : 'needs review',
  ];
  text('review-count', `${reviewRows.length} recent`);
  renderList('review-list', reviewRows, 'No recent trials', formatRow);
};

const renderFrontierSummary = (payload) => {
  const eligible = payload.eligible_count ?? 0;
  const blocked = payload.blocked_count ?? 0;
  const suppressed = payload.suppressed_count ?? 0;
  const total = payload.total_count ?? 0;
  text('frontier-status', `${eligible} ready`);
  setStatusClass('frontier-status', eligible > 0 ? 'ready' : blocked > 0 ? 'needs_review' : 'info');
  const release = payload.next_eligible_at ? ` / next ${new Date(payload.next_eligible_at).toLocaleString()}` : '';
  text('frontier-detail', `${total} total / ${blocked} blocked / ${suppressed} suppressed${release}`);
};

const renderGeneratedScripts = (payload) => {
  const files = payload.files || [];
  text('generated-count', `${files.length} files`);
  renderList('generated-list', files, 'No generated scripts', (file) => [
    file,
    'generated',
  ]);
};

const renderProxies = (payload) => {
  const proxies = payload.items || [];
  text('proxy-count', `${proxies.length} proxy${proxies.length === 1 ? '' : 'ies'}`);
  const select = document.getElementById('crawl-proxy');
  if (select) {
    const selected = select.value;
    select.replaceChildren();
    const direct = document.createElement('option');
    direct.value = '';
    direct.textContent = 'Direct connection';
    select.appendChild(direct);
    for (const proxy of proxies.filter((row) => row.is_active !== false)) {
      const option = document.createElement('option');
      option.value = String(proxy.id);
      option.textContent = `${proxy.label} (${proxy.proxy_url_masked})`;
      select.appendChild(option);
    }
    select.value = Array.from(select.options).some((option) => option.value === selected) ? selected : '';
  }
  const list = document.getElementById('proxy-list');
  if (!list) {
    return;
  }
  list.replaceChildren();
  if (!proxies.length) {
    const item = document.createElement('li');
    item.textContent = 'No proxies configured';
    list.appendChild(item);
    return;
  }
  for (const proxy of proxies) {
    const item = document.createElement('li');
    const primary = document.createElement('span');
    primary.textContent = proxy.label;
    const secondary = document.createElement('span');
    secondary.textContent = proxy.proxy_url_masked;
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.textContent = 'Delete';
    remove.addEventListener('click', async () => {
      await deleteJson(`${endpoints.proxies}/${proxy.id}`);
      await loadProxies();
    });
    secondary.append(' / ', remove);
    item.append(primary, secondary);
    list.appendChild(item);
  }
};

const renderTables = (payload) => {
  const tables = payload.items || [];
  text('table-browser-count', `${tables.length} tables`);
  const select = document.getElementById('table-browser-name');
  if (!select) {
    return;
  }
  const selected = select.value;
  select.replaceChildren();
  for (const table of tables) {
    const option = document.createElement('option');
    option.value = table.name;
    option.textContent = table.label || table.name;
    select.appendChild(option);
  }
  select.value = Array.from(select.options).some((option) => option.value === selected) ? selected : select.value;
};

const renderTableRows = (payload) => {
  const rows = payload.items || [];
  text('table-browser-count', `${rows.length} rows`);
  const output = document.getElementById('table-browser-output');
  if (!output) {
    return;
  }
  output.replaceChildren();
  if (!rows.length) {
    output.textContent = 'No rows';
    return;
  }
  const columns = Array.from(rows.reduce((keys, row) => {
    Object.keys(row).forEach((key) => keys.add(key));
    return keys;
  }, new Set()));
  const table = document.createElement('table');
  const head = document.createElement('thead');
  const headRow = document.createElement('tr');
  for (const column of columns) {
    const th = document.createElement('th');
    th.textContent = column;
    headRow.appendChild(th);
  }
  head.appendChild(headRow);
  const body = document.createElement('tbody');
  for (const row of rows) {
    const tr = document.createElement('tr');
    for (const column of columns) {
      const td = document.createElement('td');
      const value = row[column];
      td.textContent = typeof value === 'object' && value !== null ? JSON.stringify(value) : String(value ?? '');
      tr.appendChild(td);
    }
    body.appendChild(tr);
  }
  table.append(head, body);
  output.appendChild(table);
};

const loadProxies = async () => {
  renderProxies(await fetchJson(endpoints.proxies));
};

const loadTables = async () => {
  renderTables(await fetchJson(endpoints.tables));
};

const renderError = (label, error) => {
  text(`${label}-status`, 'unavailable');
  setStatusClass(`${label}-status`, 'error');
  text(`${label}-detail`, error.message);
};

const boot = async () => {
  text('last-updated', new Date().toLocaleString());
  const [readiness, overview, frontierSummary, captures, generatedScripts] = await Promise.allSettled([
    fetchJson(endpoints.readiness),
    fetchJson(endpoints.overview),
    fetchJson(endpoints.frontierSummary),
    fetchJson(endpoints.captures),
    fetchJson(endpoints.generatedScripts),
  ]);

  if (readiness.status === 'fulfilled') {
    renderReadiness(readiness.value);
  } else {
    renderError('readiness', readiness.reason);
    renderError('ai-provider', readiness.reason);
    renderError('search-metadata', readiness.reason);
    renderError('route-package', readiness.reason);
  }

  if (overview.status === 'fulfilled') {
    renderOverview(overview.value);
  } else {
    text('review-count', 'Unavailable');
    renderList('review-list', [], 'Review data unavailable', () => ['', '']);
  }

  if (frontierSummary.status === 'fulfilled') {
    renderFrontierSummary(frontierSummary.value);
  } else {
    renderError('frontier', frontierSummary.reason);
  }

  if (captures.status === 'fulfilled') {
    renderCaptures(captures.value);
  } else {
    text('recent-capture-count', 'Unavailable');
    renderList('recent-capture-list', [], 'Recent captures unavailable', () => ['', '']);
  }

  if (generatedScripts.status === 'fulfilled') {
    renderGeneratedScripts(generatedScripts.value);
  } else {
    text('generated-count', 'Unavailable');
    renderList('generated-list', [], 'Generated script data unavailable', () => ['', '']);
  }

  const [proxies, tables] = await Promise.allSettled([
    fetchJson(endpoints.proxies),
    fetchJson(endpoints.tables),
  ]);
  if (proxies.status === 'fulfilled') {
    renderProxies(proxies.value);
  } else {
    text('proxy-count', 'Unavailable');
    renderList('proxy-list', [], 'Proxy data unavailable', () => ['', '']);
  }
  if (tables.status === 'fulfilled') {
    renderTables(tables.value);
  } else {
    text('table-browser-count', 'Unavailable');
  }
};

const parseUrls = () => {
  const raw = document.getElementById('crawl-urls')?.value || '';
  return raw
    .split(/\s+/)
    .map((value) => value.trim())
    .filter(Boolean);
};

const boundedFrontierRunCount = () => {
  const value = Number.parseInt(document.getElementById('frontier-run-count')?.value || '1', 10);
  if (Number.isNaN(value)) {
    return 1;
  }
  return Math.min(Math.max(value, 1), 25);
};

const setCrawlBusy = (busy) => {
  const submit = document.getElementById('crawl-submit');
  const runNext = document.getElementById('frontier-run-next');
  if (submit) {
    submit.disabled = busy;
  }
  if (runNext) {
    runNext.disabled = busy;
  }
};

const runCaptureUrls = async () => {
  const urls = parseUrls();
  if (!urls.length) {
    throw new Error('Enter at least one URL');
  }
  const results = [];
  const proxyId = document.getElementById('crawl-proxy')?.value || null;
  for (const url of urls) {
    results.push(captureResultRow(await postJson(endpoints.captureExecute, { url, proxy_id: proxyId })));
  }
  return results;
};

const runFrontier = async (count = boundedFrontierRunCount()) => {
  const results = [];
  const proxyId = document.getElementById('crawl-proxy')?.value || null;
  for (let index = 0; index < count; index += 1) {
    try {
      results.push(frontierResultRow(await postJson(endpoints.frontierRunNext, { proxy_id: proxyId }), index));
    } catch (error) {
      results.push({
        primary: `frontier run ${index + 1}`,
        secondary: error.message,
        renderHref: null,
      });
      break;
    }
  }
  return results;
};

const runCrawlAction = async (mode) => {
  setCrawlBusy(true);
  text('crawl-status', 'Running');
  try {
    const results = mode === 'frontier' ? await runFrontier() : await runCaptureUrls();
    renderActionResults(results);
    text('crawl-status', `${results.length} result${results.length === 1 ? '' : 's'}`);
    const firstRender = results.find((row) => row.renderHref)?.renderHref;
    if (firstRender && document.getElementById('render-first-capture')?.checked) {
      window.open(firstRender, '_blank', 'noreferrer');
    }
    if (document.getElementById('refresh-after-crawl')?.checked) {
      await boot();
    }
  } catch (error) {
    renderActionResults([{ primary: 'Action failed', secondary: error.message, renderHref: null }]);
    text('crawl-status', 'Failed');
  } finally {
    setCrawlBusy(false);
  }
};

document.getElementById('crawl-form')?.addEventListener('submit', (event) => {
  event.preventDefault();
  runCrawlAction(document.getElementById('crawl-mode')?.value || 'capture');
});

document.getElementById('frontier-run-next')?.addEventListener('click', () => {
  runCrawlAction('frontier');
});

document.getElementById('refresh-dashboard')?.addEventListener('click', () => {
  boot();
});

document.getElementById('proxy-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  const label = document.getElementById('proxy-label')?.value || '';
  const proxyUrl = document.getElementById('proxy-url')?.value || '';
  await postJson(endpoints.proxies, { label, proxy_url: proxyUrl });
  document.getElementById('proxy-label').value = '';
  document.getElementById('proxy-url').value = '';
  await loadProxies();
});

document.getElementById('archive-search-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  const query = document.getElementById('archive-search-query')?.value || '';
  const payload = await fetchJson(`${endpoints.search}?q=${encodeURIComponent(query)}`);
  const rows = payload.items || [];
  text('archive-search-count', `${rows.length} result${rows.length === 1 ? '' : 's'}`);
  const list = document.getElementById('archive-search-results');
  list?.replaceChildren();
  for (const row of rows) {
    const item = document.createElement('li');
    const primary = document.createElement('span');
    primary.textContent = row.final_url || row.original_url || `${row.capture_kind} #${row.capture_id}`;
    const secondary = document.createElement('span');
    const renderHref = replayRenderHref(row.capture_kind, row.capture_id);
    secondary.append(actionLink(renderHref, 'render'), ' / ', renderPreviewButton(renderHref));
    const snippet = document.createElement('small');
    snippet.textContent = row.snippet || `${row.http_status ?? 'no status'} / ${row.captured_at || 'no timestamp'}`;
    item.append(primary, secondary, snippet);
    list?.appendChild(item);
  }
});

document.getElementById('table-browser-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  const tableName = document.getElementById('table-browser-name')?.value || 'captures';
  const limit = document.getElementById('table-browser-limit')?.value || '50';
  renderTableRows(await fetchJson(`${endpoints.tables}/${encodeURIComponent(tableName)}?limit=${encodeURIComponent(limit)}`));
});

boot();
