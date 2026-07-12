const endpoints = {
  readiness: '/api/readiness',
  overview: '/api/overview',
  operator: '/api/overview/operator',
  frontierSummary: '/api/frontier/summary',
  captures: '/api/captures',
  captureExecute: '/api/captures/execute',
  frontierRunNext: '/api/frontier/run-next',
  generatedScripts: '/api/generated-scripts',
  siteAiPackages: '/api/site-ai/packages',
  search: '/api/search',
  tables: '/api/tables',
};

let selectedSiteAiPackageId = null;
let selectedSiteAiReview = null;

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
  if (status === 'ready' || status === 'configured' || status === 'healthy') {
    element.classList.add('ok');
  } else if (status === 'needs_review' || status === 'not_ready' || status === 'warning' || status === 'degraded' || status === 'needs_attention') {
    element.classList.add('warn');
  } else if (status === 'error' || status === 'not_configured' || status === 'unsupported') {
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
  const activeScripts = governance.active_script_count ?? 0;
  const statusCounts = governance.status_counts || {};
  const trialScripts = statusCounts.trial ?? 0;
  const validatedScripts = statusCounts.validated ?? 0;
  text('site-crawler-status', `${activeScripts} active`);
  setStatusClass('site-crawler-status', activeScripts > 0 ? 'ready' : validatedScripts > 0 ? 'needs_review' : 'info');
  text('site-crawler-detail', `${validatedScripts} validated / ${trialScripts} trial`);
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
  const reviewRows = recent.trials || [];
  const formatRow = (row) => [
    `Script ${row.script_id}`,
    row.self_validation_passed ? 'validated' : row.success ? 'captured' : 'needs review',
  ];
  text('review-count', `${reviewRows.length} recent`);
  renderList('review-list', reviewRows, 'No recent trials', formatRow);
};

const renderOperatorDashboard = (payload) => {
  const schema = payload.schema || {};
  const readiness = payload.readiness || {};
  const schemaStatus = schema.status || 'unknown';
  text('operator-schema-status', schemaStatus.replaceAll('_', ' '));
  setStatusClass('operator-schema-status', schemaStatus);
  renderList('operator-schema-list', [
    { primary: 'DB schema', secondary: [schema.revision, schema.expected_revision].filter(Boolean).join(' / ') || 'revision unavailable' },
    { primary: 'Gate', secondary: readiness.reasons?.[0] || readiness.status || 'no gate reason' },
  ], 'Schema status unavailable', (row) => [row.primary, row.secondary]);

  const runtime = payload.runtime || {};
  const runtimeStatus = runtime.status || 'unknown';
  text('operator-runtime-status', runtimeStatus.replaceAll('_', ' '));
  setStatusClass('operator-runtime-status', runtimeStatus);
  renderList('operator-runtime-list', runtime.items || [], 'Runtime status unavailable', (row) => [
    row.primary || 'Runtime check',
    `${row.status || 'unknown'} / ${row.secondary || 'status unavailable'}`,
  ]);

  const frontier = payload.frontier || {};
  const queue = frontier.queue || {};
  text('operator-frontier-status', `${queue.eligible ?? 0} ready`);
  setStatusClass('operator-frontier-status', (queue.eligible ?? 0) > 0 ? 'ready' : 'info');
  renderList('operator-frontier-list', [
    { primary: 'Total', secondary: `${queue.total ?? 0}` },
    { primary: 'Eligible', secondary: `${queue.eligible ?? 0}` },
    { primary: 'Suppressed', secondary: `${queue.suppressed ?? 0}` },
    { primary: 'Failed', secondary: `${queue.failed ?? 0}` },
  ], 'No frontier queue counts', (row) => [row.primary, row.secondary]);

  const sweep = frontier.runtime_queue || {};
  text('operator-sweep-status', `round ${sweep.round_number ?? 0}`);
  setStatusClass('operator-sweep-status', (sweep.queue_size ?? 0) > 0 ? 'ready' : 'info');
  renderList('operator-sweep-list', [
    { primary: 'Round', secondary: `${sweep.round_number ?? 0}` },
    { primary: 'Watermark', secondary: `${sweep.watermark ?? 0} / scan ${sweep.scan_id ?? 0}` },
    { primary: 'Queue size', secondary: `${sweep.queue_size ?? 0}` },
    { primary: 'Selected', secondary: `${sweep.selected_count ?? 0}` },
    { primary: 'Unflushed', secondary: `${sweep.unflushed_outcomes ?? 0}` },
  ], 'Sweep status unavailable', (row) => [row.primary, row.secondary]);

  const siteAi = payload.site_ai || {};
  text('operator-package-status', `${siteAi.total ?? 0} packages`);
  setStatusClass('operator-package-status', (siteAi.total ?? 0) > 0 ? 'ready' : 'info');
  const packageRows = (siteAi.packages || []).map((row) => ({
    primary: `${row.apex_hostname || 'apex'} #${row.id}`,
    secondary: `${row.status} / trial ${row.consecutive_successes ?? 0} / prod ${row.production_success_count ?? 0}`,
  }));
  renderList('operator-package-list', packageRows, 'No package items', (row) => [row.primary, row.secondary]);
};

const renderFrontierSummary = (payload) => {
  const eligible = payload.eligible_count ?? 0;
  const failed = payload.failed_count ?? 0;
  const suppressed = payload.suppressed_count ?? 0;
  const total = payload.total_count ?? 0;
  const sweep = payload.sweep || {};
  text('frontier-status', `${eligible} ready`);
  setStatusClass('frontier-status', eligible > 0 ? 'ready' : failed > 0 ? 'needs_review' : 'info');
  const round = ` / sweep round ${sweep.round_number ?? 0}`;
  text('frontier-detail', `${total} total / ${failed} failed / ${suppressed} suppressed${round}`);
};

const renderGeneratedScripts = (payload) => {
  const files = payload.files || [];
  text('generated-count', `${files.length} files`);
  renderList('generated-list', files, 'No generated scripts', (file) => [
    file,
    'generated',
  ]);
};

const renderSiteAiPackages = (payload) => {
  const packages = payload.items || [];
  text('site-ai-count', `${packages.length} packages`);
  const list = document.getElementById('site-ai-package-list');
  list?.replaceChildren();
  if (!packages.length) {
    const item = document.createElement('li');
    item.textContent = 'No Site AI packages';
    list?.appendChild(item);
    return;
  }
  for (const row of packages) {
    const item = document.createElement('li');
    const primary = document.createElement('span');
    primary.textContent = `${row.apex_hostname || 'apex'} #${row.id}`;
    const secondary = document.createElement('span');
    secondary.textContent = `${row.status} / ${row.consecutive_successes ?? 0}/10 trial / ${row.production_success_count ?? 0} production`;
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = 'review';
    button.addEventListener('click', () => loadSiteAiReview(row.id));
    secondary.append(' ', button);
    item.append(primary, secondary);
    list?.appendChild(item);
  }
  if (!selectedSiteAiPackageId && packages[0]) {
    loadSiteAiReview(packages[0].id);
  }
};

const loadSiteAiReview = async (packageId) => {
  selectedSiteAiPackageId = packageId;
  selectedSiteAiReview = await fetchJson(`${endpoints.siteAiPackages}/${packageId}`);
  renderSiteAiReview(selectedSiteAiReview);
};

const renderSiteAiReview = (payload) => {
  const pkg = payload.package || {};
  text('site-ai-status', `${pkg.status || 'unknown'} #${pkg.id || ''}`.trim());
  const detail = document.getElementById('site-ai-detail');
  detail?.replaceChildren();
  if (!detail) {
    return;
  }
  const preview = document.createElement('iframe');
  preview.title = 'Site AI render preview';
  preview.sandbox = '';
  preview.srcdoc = payload.render_preview?.html || '<main><p>No preview</p></main>';
  if (payload.refusal) {
    const refusal = document.createElement('div');
    refusal.className = 'status needs_review';
    refusal.textContent = `REFUSED / ${payload.refusal.reason || 'no reason'} / ${payload.refusal.recommended_action || 'keep_default_capture'}`;
    detail.append(refusal);
  }
  const summary = document.createElement('pre');
  summary.textContent = JSON.stringify({
    package: pkg,
    trial: payload.trial,
    refusal: payload.refusal,
    behavior: payload.script_behavior_summary,
    autonomy_resource_plan: payload.autonomy_resource_plan,
    git: payload.git,
    change_plan: payload.change_plan,
    failure_summary: payload.failure_summary,
    records: payload.records,
  }, null, 2);
  detail.append(preview, summary);
  syncSiteAiAssetEditor('local_prompt');
};

const selectedAssetText = (key) => {
  if (!selectedSiteAiReview) {
    return '';
  }
  if (key === 'global_prompt' || key === 'global_notes') {
    return selectedSiteAiReview.global_assets?.[key] || '';
  }
  return selectedSiteAiReview.notes?.[key] || '';
};

const syncSiteAiAssetEditor = (key = document.getElementById('site-ai-asset-key')?.value || 'local_prompt') => {
  const input = document.getElementById('site-ai-asset-content');
  if (input) {
    input.value = selectedAssetText(key);
  }
};

const runSiteAiCommand = async () => {
  if (!selectedSiteAiPackageId) {
    throw new Error('Select a Site AI package');
  }
  const command = document.getElementById('site-ai-command')?.value || 'instruction';
  const note = document.getElementById('site-ai-command-text')?.value || '';
  const base = `${endpoints.siteAiPackages}/${selectedSiteAiPackageId}`;
  if (command === 'instruction') {
    await postJson(`${base}/instructions`, { instruction: note || 'rewrite script', reviewer: 'operator' });
  } else if (command === 'rewrite') {
    const result = await postJson(`${base}/rewrite`, { instruction: note });
    selectedSiteAiPackageId = result.site_package_id || selectedSiteAiPackageId;
  } else if (command === 'approve') {
    await postJson(`${base}/approve`, { review_note: note });
  } else if (command === 'reject') {
    await postJson(`${base}/reject`, { review_note: note });
  } else if (command === 'production_continue') {
    await postJson(`${base}/production-review`, { decision: 'continue', note, reviewer: 'operator' });
  } else if (command === 'production_freeze') {
    await postJson(`${base}/production-review`, { decision: 'freeze_and_rewrite', note, reviewer: 'operator' });
  } else if (command === 'autonomy_storage_check') {
    await postJson(`${base}/autonomy/check-storage`, {});
  }
  await loadSiteAiReview(selectedSiteAiPackageId);
  renderSiteAiPackages(await fetchJson(endpoints.siteAiPackages));
};

const saveSiteAiAsset = async () => {
  const key = document.getElementById('site-ai-asset-key')?.value || 'local_prompt';
  const content = document.getElementById('site-ai-asset-content')?.value || '';
  if (key === 'global_prompt' || key === 'global_notes') {
    await postJson(`/api/site-ai/assets/${encodeURIComponent(key)}`, { content });
  } else {
    if (!selectedSiteAiPackageId) {
      throw new Error('Select a Site AI package');
    }
    await postJson(`${endpoints.siteAiPackages}/${selectedSiteAiPackageId}/assets/${encodeURIComponent(key)}`, { content });
  }
  await loadSiteAiReview(selectedSiteAiPackageId);
};

const requestSiteAiGeneration = async () => {
  const apex = document.getElementById('site-ai-generate-apex')?.value || '';
  if (!apex.trim()) {
    throw new Error('Enter an apex hostname');
  }
  const result = await postJson('/api/site-ai/generate', { apex_hostname: apex.trim() });
  if (result.site_package_id) {
    selectedSiteAiPackageId = result.site_package_id;
  }
  renderSiteAiPackages(await fetchJson(endpoints.siteAiPackages));
  if (selectedSiteAiPackageId) {
    await loadSiteAiReview(selectedSiteAiPackageId);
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
  const [readiness, overview, operator, frontierSummary, captures, generatedScripts, siteAiPackages] = await Promise.allSettled([
    fetchJson(endpoints.readiness),
    fetchJson(endpoints.overview),
    fetchJson(endpoints.operator),
    fetchJson(endpoints.frontierSummary),
    fetchJson(endpoints.captures),
    fetchJson(endpoints.generatedScripts),
    fetchJson(endpoints.siteAiPackages),
  ]);

  if (readiness.status === 'fulfilled') {
    renderReadiness(readiness.value);
  } else {
    renderError('readiness', readiness.reason);
    renderError('ai-provider', readiness.reason);
    renderError('search-metadata', readiness.reason);
    renderError('site-crawler', readiness.reason);
  }

  if (overview.status === 'fulfilled') {
    renderOverview(overview.value);
  } else {
    text('review-count', 'Unavailable');
    renderList('review-list', [], 'Review data unavailable', () => ['', '']);
  }

  if (operator.status === 'fulfilled') {
    renderOperatorDashboard(operator.value);
  } else {
    text('operator-schema-status', 'Unavailable');
    setStatusClass('operator-schema-status', 'error');
    renderList('operator-schema-list', [], 'Schema data unavailable', () => ['', '']);
    text('operator-runtime-status', 'Unavailable');
    setStatusClass('operator-runtime-status', 'error');
    renderList('operator-runtime-list', [], 'Runtime data unavailable', () => ['', '']);
    text('operator-frontier-status', 'Unavailable');
    setStatusClass('operator-frontier-status', 'error');
    renderList('operator-frontier-list', [], 'Frontier data unavailable', () => ['', '']);
    text('operator-sweep-status', 'Unavailable');
    setStatusClass('operator-sweep-status', 'error');
    renderList('operator-sweep-list', [], 'Sweep data unavailable', () => ['', '']);
    text('operator-package-status', 'Unavailable');
    setStatusClass('operator-package-status', 'error');
    renderList('operator-package-list', [], 'Package data unavailable', () => ['', '']);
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

  if (siteAiPackages.status === 'fulfilled') {
    renderSiteAiPackages(siteAiPackages.value);
  } else {
    text('site-ai-count', 'Unavailable');
    renderList('site-ai-package-list', [], 'Site AI data unavailable', () => ['', '']);
  }

  const [tables] = await Promise.allSettled([fetchJson(endpoints.tables)]);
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
  const proxyUrl = document.getElementById('crawl-proxy-url')?.value || null;
  for (const url of urls) {
    results.push(captureResultRow(await postJson(endpoints.captureExecute, { url, proxy_url: proxyUrl })));
  }
  return results;
};

const runFrontier = async (count = boundedFrontierRunCount()) => {
  const results = [];
  const proxyUrl = document.getElementById('crawl-proxy-url')?.value || null;
  for (let index = 0; index < count; index += 1) {
    try {
      results.push(frontierResultRow(await postJson(endpoints.frontierRunNext, { proxy_url: proxyUrl }), index));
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

document.getElementById('site-ai-command-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  text('site-ai-status', 'Working');
  try {
    await runSiteAiCommand();
  } catch (error) {
    text('site-ai-status', error.message);
  }
});

document.getElementById('site-ai-generate-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  text('site-ai-count', 'Generating');
  try {
    await requestSiteAiGeneration();
  } catch (error) {
    text('site-ai-count', error.message);
  }
});

document.getElementById('site-ai-asset-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  text('site-ai-status', 'Saving');
  try {
    await saveSiteAiAsset();
  } catch (error) {
    text('site-ai-status', error.message);
  }
});

document.getElementById('site-ai-asset-key')?.addEventListener('change', (event) => {
  syncSiteAiAssetEditor(event.target.value);
});

boot();
