const endpoints = {
  readiness: '/api/readiness',
  overview: '/api/overview',
  frontierSummary: '/api/frontier/summary',
  generatedScripts: '/api/generated-scripts',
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
  const indexDocuments = search.index_document_count ?? 0;
  const unindexedCaptures = search.unindexed_capture_count ?? 0;
  text('search-index-status', `${indexDocuments} docs`);
  setStatusClass('search-index-status', search.index_visible === false ? 'error' : indexDocuments > 0 ? 'ready' : 'info');
  text(
    'search-index-detail',
    search.ranking_visible === false
      ? 'Ranking unavailable'
      : `${unindexedCaptures} unindexed / ranked search visible`,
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

const renderError = (label, error) => {
  text(`${label}-status`, 'unavailable');
  setStatusClass(`${label}-status`, 'error');
  text(`${label}-detail`, error.message);
};

const boot = async () => {
  text('last-updated', new Date().toLocaleString());
  const [readiness, overview, frontierSummary, generatedScripts] = await Promise.allSettled([
    fetchJson(endpoints.readiness),
    fetchJson(endpoints.overview),
    fetchJson(endpoints.frontierSummary),
    fetchJson(endpoints.generatedScripts),
  ]);

  if (readiness.status === 'fulfilled') {
    renderReadiness(readiness.value);
  } else {
    renderError('readiness', readiness.reason);
    renderError('ai-provider', readiness.reason);
    renderError('search-index', readiness.reason);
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

  if (generatedScripts.status === 'fulfilled') {
    renderGeneratedScripts(generatedScripts.value);
  } else {
    text('generated-count', 'Unavailable');
    renderList('generated-list', [], 'Generated script data unavailable', () => ['', '']);
  }
};

boot();
