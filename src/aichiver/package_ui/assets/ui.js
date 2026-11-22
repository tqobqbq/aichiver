export const base = '__SITE_AI_FRONTEND_BASE__/';

async function request(url, options) {
  const response = await fetch(url, options);
  const content = await response.text();
  let value;
  try { value = JSON.parse(content); } catch { value = {message: content}; }
  if (!response.ok) {
    const error = new Error(value.error || value.detail || value.message ||
      (value.status === 'maintenance' ? 'maintenance' : `HTTP ${response.status}`));
    error.status = response.status;
    throw error;
  }
  return value;
}

export function read(path, query = {}) {
  const url = new URL(`${base}_read/${path}`, location.origin);
  url.search = new URLSearchParams(query).toString();
  return request(url);
}

export function action(name, payload) {
  return request(`${base}_action`, {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({action: name, payload})});
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = String(text);
  if (className) node.className = className;
  if (tag === 'h1') node.tabIndex = -1;
  return node;
}

function failure(error) {
  if (error.status === 409) return 'This page version has changed. Reload from the archive entry.';
  return ({
    maintenance: 'Script maintenance is in progress. Try again later.',
    frontend_unavailable: 'This page is temporarily unavailable. Try again later.',
    action_outcome_indeterminate: 'The action outcome is unknown. Check its status before deciding whether to retry.',
  })[error.message] || error.message;
}

async function start() {
  const page = document.querySelector('#page');
  let config;
  try { config = await read('_ui/config'); }
  catch (error) { page.replaceChildren(element('p', failure(error), 'error')); return; }
  document.title = config.title;
  document.querySelector('#brand').textContent = config.title;
  const nav = document.querySelector('#navigation');
  const links = [{label: 'Home', href: '#home'},
    ...(config.settings ? [{label: 'Settings', href: '#settings'}] : []),
    {label: 'Operations', href: '#operations'}, ...config.links];
  for (const item of links) {
    const link = element('a', item.label);
    link.href = item.href.startsWith('#') ? item.href : new URL(item.href, location.origin + base).href;
    nav.append(link);
  }
  let revision = 0;
  async function render(focus = false) {
    const mine = ++revision;
    const route = location.hash.slice(1) || 'home';
    const ownsPage = () => mine === revision && route === (location.hash.slice(1) || 'home');
    for (const link of nav.querySelectorAll('a')) {
      if (link.getAttribute('href') === '#' + route) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
    page.replaceChildren(element('p', 'Loading…'));
    try {
      if (route === 'operations') {
        const data = await read('_ui/operations');
        if (ownsPage()) page.replaceChildren(element('h1', 'Operations'), element('pre', data.text, 'operations'));
      } else if (route === 'settings' && config.settings) {
        const values = await read('_ui/settings');
        if (ownsPage()) settingsPage(values, mine);
      } else if (route === 'home') {
        const data = await read('_ui/home');
        if (ownsPage()) homePage(data);
      } else page.replaceChildren(element('h1', 'Page not found'));
      if (focus && ownsPage()) page.querySelector('h1')?.focus();
    } catch (error) {
      if (ownsPage()) page.replaceChildren(element('p', failure(error), 'error'));
    }
  }
  function homePage(data) {
    page.replaceChildren(element('h1', config.title));
    if (data.summary) page.append(element('p', data.summary, 'summary'));
    const metrics = element('div', undefined, 'metrics');
    for (const item of data.metrics || []) {
      const card = element('section', undefined, 'metric');
      card.append(element('strong', item.value), element('span', item.label));
      metrics.append(card);
    }
    page.append(metrics);
    for (const item of data.sections || []) {
      const section = element('section');
      section.append(element('h2', item.title), element('p', item.text));
      page.append(section);
    }
    const controls = element('div', undefined, 'controls');
    const status = element('p');
    status.setAttribute('role', 'status');
    for (const item of data.actions || []) {
      const button = element('button', item.label);
      button.type = 'button';
      button.onclick = async () => {
        button.disabled = true;
        try {
          const result = await action(item.action, item.payload ?? {});
          status.textContent = result?.message || 'Request accepted. Check the task status for completion.';
        } catch (error) { status.textContent = failure(error); }
        finally { button.disabled = false; }
      };
      controls.append(button);
    }
    page.append(controls, status);
  }
  function settingsPage(values, owner, notice = '') {
    page.replaceChildren(element('h1', 'Settings'), element('p', config.settings.description));
    const form = element('form');
    const ownsForm = () => owner === revision && location.hash === '#settings' && page.contains(form);
    let draft = 0;
    form.oninput = () => { draft += 1; };
    for (const field of config.settings.fields) {
      const label = element('label');
      const heading = element('span', field.label);
      heading.id = `field-label-${field.name}`;
      label.append(heading);
      let input;
      if (field.kind === 'lines') input = element('textarea');
      else if (field.kind === 'select') {
        input = element('select');
        for (const option of field.options) {
          const item = element('option', option.label); item.value = option.value; input.append(item);
        }
      } else {
        input = element('input');
        input.type = ({integer: 'number', number: 'number', boolean: 'checkbox'})[field.kind] || field.kind;
      }
      input.name = field.name;
      input.setAttribute('aria-labelledby', heading.id);
      // Required boolean means an explicit value, not that the value must be true.
      input.required = field.required && field.kind !== 'boolean';
      if (field.minimum !== null) input.min = String(field.minimum);
      if (field.maximum !== null) input.max = String(field.maximum);
      if (field.kind === 'number') input.step = 'any';
      if (field.kind === 'integer') input.step = '1';
      if (field.kind === 'boolean') input.checked = Boolean(values[field.name]);
      else input.value = field.kind === 'lines' ? (values[field.name] || []).join('\n') : (values[field.name] ?? '');
      label.append(input);
      if (field.help) {
        const help = element('small', field.help);
        help.id = `field-help-${field.name}`;
        input.setAttribute('aria-describedby', help.id);
        label.append(help);
      }
      form.append(label);
    }
    const button = element('button', 'Save settings'); button.type = 'submit';
    const status = element('p', notice); status.setAttribute('role', 'status');
    form.append(button, status);
    form.onsubmit = async event => {
      event.preventDefault();
      if (button.disabled) return;
      const submittedDraft = draft;
      const payload = {};
      for (const field of config.settings.fields) {
        const input = form.elements.namedItem(field.name);
        payload[field.name] = field.kind === 'boolean' ? input.checked :
          field.kind === 'lines' ? input.value.split(/\r?\n/).map(v => v.trim()).filter(Boolean) :
          ['integer', 'number'].includes(field.kind) ? (input.value === '' ? null : Number(input.value)) : input.value;
      }
      button.disabled = true;
      status.textContent = '';
      try {
        const result = await action(config.settings.save_action, payload);
        if (!ownsForm()) return;
        const saved = result?.message || 'Settings saved.';
        const newerEdits = () => draft === submittedDraft ? '' : ' Newer edits have not been saved.';
        status.textContent = saved + newerEdits();
        if (draft !== submittedDraft) return;
        try {
          const current = await read('_ui/settings');
          if (!ownsForm()) return;
          if (draft === submittedDraft) settingsPage(current, owner, saved);
          else status.textContent = saved + newerEdits();
        } catch (error) {
          if (ownsForm()) status.textContent = `${saved} Could not reload settings: ${failure(error)}${newerEdits()}`;
        }
      } catch (error) {
        if (ownsForm()) status.textContent = failure(error);
      } finally { button.disabled = false; }
    };
    page.append(form);
  }
  addEventListener('hashchange', () => void render(true));
  await render();
}

if (document.body.hasAttribute('data-package-ui')) start();
