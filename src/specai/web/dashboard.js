
'use strict';

const $ = id => document.getElementById(id);
const labels = { tab5: 'Tab5', todomvc: 'TodoMVC', nopcommerce: 'nopCommerce' };
const phases = { normal: 'Scenario', generated: 'Scenario', reference: 'Reference',
  'reference-fault': 'Reference fault probe', 'generated-fault': 'Scenario fault probe',
  fault: 'Fault probe', live: 'Hardware', replay: 'Replay' };
const date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const clock = new Intl.DateTimeFormat(undefined, { timeStyle: 'medium', hourCycle: 'h23' });
const state = { id: location.hash.slice(1), tab: 'Tests', offset: 0, case: null,
  runKey: '', detailKey: '', events: [], eventKey: '', generation: 0 };
const pageSize = 25;

function node(tag, cls, value) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (value !== undefined) el.textContent = value;
  return el;
}

function link(value, url, cls) {
  const el = node('a', cls, value);
  el.href = url;
  el.target = '_blank';
  el.rel = 'noopener';
  return el;
}

function elButton(value, cls, click) {
  const el = node('button', cls, value);
  el.type = 'button';
  el.addEventListener('click', click);
  return el;
}

function badge(status) {
  return node('span', 'badge ' + status.toLowerCase(), status);
}

const plainValue = /^[A-Za-z0-9_./:@?&=%+\-#]*$/;
const plainKey = /^[A-Za-z_][A-Za-z0-9_-]*$/;
const reservedValue = /^(true|false|null|yes|no|on|off|~)$/i;
const numberValue = /^-?\d+(\.\d+)?$/;

function plainScalar(value) {
  if (value === '' || value.startsWith('-') || reservedValue.test(value) || numberValue.test(value)) {
    return JSON.stringify(value);
  }
  return plainValue.test(value) ? value : JSON.stringify(value);
}

function formatDetail(value, indent = 0) {
  const pad = ' '.repeat(indent);
  if (value === null || value === undefined) return 'null';
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : JSON.stringify(value);
  if (typeof value === 'string') {
    if (!value.includes('\n')) return plainScalar(value);
    const lines = value.split('\n');
    if (lines[lines.length - 1] === '') lines.pop();
    return '|\n' + lines.map(line => pad + '  ' + line).join('\n');
  }
  if (Array.isArray(value)) {
    if (!value.length) return '[]';
    const childPad = ' '.repeat(indent + 2);
    return value.map(item => {
      const lines = formatDetail(item, indent + 2).split('\n');
      const first = lines[0].startsWith(childPad)
        ? pad + '- ' + lines[0].slice(childPad.length)
        : pad + '- ' + lines[0];
      return [first, ...lines.slice(1)].join('\n');
    }).join('\n');
  }
  if (typeof value === 'object') {
    const keys = Object.keys(value);
    if (!keys.length) return '{}';
    return keys.map(key => {
      const name = plainKey.test(key) ? key : JSON.stringify(key);
      const rendered = formatDetail(value[key], indent + 2);
      if (rendered.includes('\n') && !rendered.startsWith('|')) return pad + name + ':\n' + rendered;
      return pad + name + ': ' + rendered;
    }).join('\n');
  }
  return JSON.stringify(value);
}

function runName(run, tag, cls) {
  const name = run.name || labels[run.target] || run.target;
  if (!run.fault) return node(tag, cls, name);
  const fault = 'Faulty (' + run.fault + ')';
  const separator = ' \u00b7 ';
  const suffix = separator + fault;
  const title = node(tag, cls);
  const targetName = name.endsWith(suffix) ? name.slice(0, -suffix.length) : name;
  title.append(node('span', 'run-fault', fault), document.createTextNode(separator + targetName));
  return title;
}

function duration(start, end) {
  const seconds = Math.max(0, Math.round(((end ? Date.parse(end) : Date.now()) - Date.parse(start)) / 1000));
  if (seconds < 60) return seconds + 's';
  if (seconds < 3600) return Math.floor(seconds / 60) + 'm ' + (seconds % 60) + 's';
  return Math.floor(seconds / 3600) + 'h ' + (Math.floor(seconds / 60) % 60) + 'm';
}

function artifactUrl(id, path) {
  return '/api/runs/' + id + '/files/' + path.split('/').map(encodeURIComponent).join('/');
}

function caseUrl(id, resource, item, after) {
  const params = new URLSearchParams({ phase: item.phase, case: item.case_id });
  if (after) params.set('after', after);
  return '/api/runs/' + id + '/' + resource + '?' + params;
}

function select(id) {
  if (state.id === id) return;
  state.id = id;
  state.tab = 'Tests';
  state.case = null;
  state.events = [];
  state.eventKey = '';
  state.detailKey = '';
  history.replaceState(null, '', id ? '#' + id : '/');
}

function renderRunList(result) {
  const selectTarget = $('target');
  const listed = new Set([...selectTarget.options].map(option => option.value));
  for (const target of result.targets || []) {
    if (!listed.has(target)) {
      const option = node('option', '', labels[target] || target);
      option.value = target;
      selectTarget.append(option);
    }
  }
  const key = JSON.stringify([state.id, result]);
  if (state.runKey === key) return;
  state.runKey = key;
  $('run-count').textContent = result.total + (result.total === 1 ? ' run' : ' runs');
  const rows = result.runs.map(run => {
    const row = elButton('', 'run-row' + (run.id === state.id ? ' active' : ''), () => {
      select(run.id);
      refresh();
    });
    if (run.id === state.id) row.setAttribute('aria-current', 'true');
    const heading = node('span', 'run-head');
    heading.append(runName(run, 'span', 'run-name'), badge(run.status));
    row.append(heading, node('span', 'metadata', [
      date.format(new Date(run.started_at)), run.command + ' / ' + run.mode, run.id.slice(0, 8),
    ].join(' · ')));
    return row;
  });
  $('runs').replaceChildren(...(rows.length ? rows : [node('p', 'blank', 'No matching runs.')]));
  $('pager').hidden = result.total <= pageSize && !state.offset;
  $('back').disabled = state.offset === 0;
  $('next').disabled = state.offset + result.runs.length >= result.total;
}

function renderEvent(event) {
  const row = node('article', 'event');
  const head = node('div', 'event-head');
  const timestamp = node('time', '', clock.format(new Date(event.at)));
  timestamp.dateTime = event.at;
  head.append(timestamp, node('span', '', event.message));
  row.append(head);
  if (event.phase || Object.keys(event.detail).length) {
    const details = node('details');
    details.dataset.event = event.id;
    details.append(node('summary', '', phases[event.phase] || event.phase || 'Details'),
      node('pre', '', formatDetail(event.detail)));
    row.append(details);
  }
  return row;
}

function renderCase(item, id, cases) {
  const row = node('article', 'case-row');
  const head = node('div', 'case-head');
  const title = node('div', 'case-title');
  const name = item.detail.fault || item.case_id;
  const sub = [phases[item.phase] || item.phase];
  if (name !== item.requirement) sub.push(item.requirement);
  if (item.ended_at) sub.push(duration(item.started_at, item.ended_at));
  title.append(node('h3', '', name), node('span', 'metadata', sub.join(' · ')));
  if (item.status === 'NOT_RUN') title.append(node('p', 'metadata', notRunExplanation(item, cases || [])));
  else if (item.detail.description) title.append(node('p', 'metadata', item.detail.description));
  const actions = node('div', 'case-actions');
  const open = state.case?.case_id === item.case_id && state.case?.phase === item.phase;
  const toggle = elButton(open ? 'Hide log' : 'View log', 'button', () => {
    state.case = open ? null : item;
    state.events = [];
    state.eventKey = '';
    refresh();
  });
  toggle.setAttribute('aria-expanded', String(open));
  actions.append(badge(item.status), toggle);
  head.append(title, actions);
  row.append(head);
  for (const failure of item.failures || []) {
    const explanation = node('details', 'case-log');
    if (failure.event_id) explanation.dataset.event = failure.event_id;
    const step = Number.isInteger(failure.step) ? 'Step ' + failure.step + ' · ' : '';
    explanation.append(node('summary', '', step + failure.headline));
    if (failure.event_id) explanation.append(node('p', 'metadata', 'Event ' + failure.event_id));
    if (failure.evidence && failure.evidence !== failure.headline) {
      explanation.append(node('pre', '', failure.evidence));
    }
    if (failure.expected != null || failure.observed != null) {
      explanation.append(node('pre', '', formatDetail({
        match: failure.match, expected: failure.expected, observed: failure.observed,
      })));
    }
    row.append(explanation);
  }
  if (open) {
    const log = node('section', 'case-log');
    const links = node('div', 'run-actions');
    links.append(link('Raw execution log ↗', caseUrl(id, 'case-log', item), 'button'));
    if (item.detail.screenshot) {
      links.append(link('Screenshot ↗', artifactUrl(id, item.detail.screenshot), 'button'));
    }
    for (const evidence of item.detail.evidence || []) {
      links.append(link(evidence.direction + ' ↗', artifactUrl(id, 'tab5-run/' + evidence.path), 'button'));
    }
    log.append(links, ...state.events.map(renderEvent));
    if (!state.events.length) log.append(node('p', 'blank', 'Waiting for test events…'));
    row.append(log);
  }
  return row;
}

function did(item) {
  const steps = item.detail?.test?.steps || [];
  return steps.slice(0, 2).map(step => {
    const args = step.args || {};
    if (step.tool === 'run_process') {
      const command = Array.isArray(args.args) ? args.args.join(' ') : '';
      return command ? 'Run the product as ' + command : 'Run the product';
    }
    if (step.tool === 'read_file') return 'Read ' + (args.path || 'a file');
    if (step.tool === 'http_request') return 'Send ' + (args.method || 'GET') + ' ' + (args.url || '');
    return step.tool || '';
  }).filter(Boolean).join('. ');
}

function refusalSentence(reason) {
  const raw = String(reason || '').replace(/\s+/g, ' ').trim();
  const quoted = raw.match(/expected value ['"](.+?)['"] appears nowhere/i);
  if (quoted) return 'It expected ' + quoted[1] + ', and the requirement does not state that text.';
  if (raw.includes('final line break')) return 'The expected text was the converted fixture apart from its final line break.';
  if (raw.includes('is not a line number')) return 'A line to read was not given as a line number, so the draft could not be read.';
  if (raw.includes('quote must be an exact')) return 'A quote in the draft is not a continuous span of the requirement.';
  if (!raw || raw === 'no test was produced') return 'No usable test was produced.';
  const stop = raw.search(/[.!?] /);
  return stop >= 20 ? raw.slice(0, stop + 1) : raw;
}

function names(ids) {
  if (ids.length === 1) return ids[0];
  return ids.slice(0, -1).join(', ') + ' and ' + ids.at(-1);
}

function notRunExplanation(item, cases) {
  const specific = refusalSentence(item.detail?.reason || '');
  const own = cases.filter(other => other.requirement === item.requirement && other.case_id !== item.case_id);
  const passed = own.filter(other => other.status === 'PASS').map(other => other.case_id);
  const ran = own.filter(other => other.status === 'FAIL' || other.status === 'ERROR').map(other => other.case_id);
  let cover = 'No draft for this requirement was accepted, so the requirement was not tested.';
  if (passed.length) {
    cover = names(passed) + (passed.length === 1 ? ' was' : ' were') + ' accepted and passed, so this requirement was still tested.';
  } else if (ran.length) {
    cover = names(ran) + ' ran for this requirement and recorded its own result.';
  }
  return 'Not run. The draft was refused, so it never became part of the plan. ' + specific + ' ' + cover;
}

function outcome(item, cases) {
  if (item.status === 'NOT_RUN') return notRunExplanation(item, cases || []);
  const title = item.detail?.title || '';
  let text = item.detail?.description || '';
  if (title && text.startsWith(title + '. ')) text = text.slice(title.length + 2);
  if (text) return text;
  return { PASS: 'Passed.', FAIL: 'Failed.', ERROR: 'Stopped because the run itself failed.' }[item.status] || item.status;
}

function passRate(passed, ran) {
  if (!ran) return 'No test ran.';
  const noun = ran === 1 ? 'test' : 'tests';
  if (passed === ran) return 'All ' + ran + ' ' + noun + ' that ran passed.';
  if (!passed) return 'Of the ' + ran + ' ' + noun + ' that ran, none passed.';
  return passed + ' of ' + ran + ' that ran passed (' + Math.round(100 * passed / ran) + '%).';
}

function renderEnvironment(env) {
  if (!env || !(env.roles || []).length) return null;
  const section = node('section', 'env');
  section.append(node('h3', '', 'Environment'));
  const table = document.createElement('table');
  const add = (label, value) => {
    if (!value) return;
    const row = document.createElement('tr');
    row.append(node('th', '', label), node('td', '', value));
    table.append(row);
  };
  const runtime = [env.runtime, env.runtime_version].filter(Boolean).join(' · ');
  add('Runtime', runtime);
  if (env.context) {
    add('Context', env.context + ' tokens' + (env.threads ? ' · ' + env.threads + ' threads' : ''));
  }
  for (const role of env.roles) {
    const parts = [role.file];
    if (role.size) parts.push(role.size);
    if (role.calls === 0) parts.push('not called');
    else if (role.calls) parts.push(role.calls + (role.calls === 1 ? ' call' : ' calls'));
    add(role.label, parts.join(' · '));
  }
  const workspace = env.workspace || {};
  if (workspace.timeout_seconds) {
    const network = workspace.network ? 'Network allowed' : 'Network off';
    let text = network + ' · command timeout ' + workspace.timeout_seconds + 's';
    if (workspace.install_timeout_seconds) text += ' · install timeout ' + workspace.install_timeout_seconds + 's';
    add('Workspace', text);
  }
  add('Host memory', env.memory_total);
  section.append(table);
  return section;
}

function renderResults(cases) {
  if (!cases.length) return null;
  const statuses = cases.map(item => item.status);
  const passed = statuses.filter(status => status === 'PASS').length;
  const failed = statuses.filter(status => status === 'FAIL').length;
  const skipped = statuses.filter(status => status === 'NOT_RUN').length;
  const errored = statuses.filter(status => status === 'ERROR').length;
  const running = statuses.filter(status => status === 'RUNNING').length;
  const ran = passed + failed + errored;
  const tally = node('div', 'tally');
  const chips = [
    [String(cases.length) + (cases.length === 1 ? ' test' : ' tests'), ''],
    [passed + ' passed', 'pass'],
    [failed + ' failed', 'fail'],
    [skipped + ' did not run', 'warn'],
  ];
  if (errored) chips.push([errored + ' stopped', 'fail']);
  if (running) chips.push([running + ' running', '']);
  chips.push([passRate(passed, ran), '']);
  for (const [text, cls] of chips) tally.append(node('span', cls, text));
  const rank = { FAIL: 0, ERROR: 1, PASS: 2, NOT_RUN: 3, RUNNING: 4 };
  const ordered = cases.map((item, index) => [rank[item.status] ?? 5, index, item])
    .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const table = document.createElement('table');
  const head = document.createElement('tr');
  for (const label of ['Result', 'Test', 'Requirement', 'What it did', 'Outcome']) {
    head.append(node('th', '', label));
  }
  table.append(head);
  for (const [, , item] of ordered) {
    const row = document.createElement('tr');
    const result = document.createElement('td');
    result.append(badge(item.status));
    const test = document.createElement('td');
    test.append(node('div', '', item.case_id));
    if (item.detail?.title) test.append(node('div', 'metadata', item.detail.title));
    row.append(result, test, node('td', '', item.requirement || ''), node('td', '', did(item)), node('td', '', outcome(item, cases)));
    table.append(row);
  }
  const section = node('section', 'results');
  section.append(node('h3', '', 'Results'), tally, table);
  return section;
}

function renderComparison(comparison) {
  const intro = node('div', 'run-actions');
  const reference = link('Hand-built baseline ↗', '/#' + comparison.baseline_run_id, 'button');
  intro.append(reference, badge(comparison.execution_parity ? 'PARITY' : 'DIFFERENCE'));
  const rows = [intro];
  for (const [name, outcome] of Object.entries({ ...comparison.requirements, ...comparison.faults })) {
    const row = node('article', 'case-row');
    const title = node('div', 'case-head');
    title.append(node('h3', '', name), badge(outcome.generated));
    row.append(title, node('p', 'metadata', 'Baseline ' + outcome.baseline +
      (outcome.reviewed === true ? ' · Coverage reviewed' :
        outcome.reviewed === false ? ' · Coverage gaps found' : '')));
    rows.push(row);
  }
  return rows;
}

function renderDetail(detail) {
  const root = $('detail');
  if (!detail) {
    root.replaceChildren(node('p', 'blank', 'Select a run to view its results.'));
    return;
  }
  const expanded = new Set([...root.querySelectorAll('details[open]')].map(el => el.dataset.event));
  const { run, cases, artifacts, decisions, activity, failure } = detail;
  const execution = run.summary?.execution;
  const comparison = run.summary?.comparison;
  const exercised = cases.filter(item => ['normal', 'generated', 'live', 'replay'].includes(item.phase));
  const header = node('header', 'run-header');
  const heading = node('div', 'run-title');
  heading.append(runName(run, 'h2', ''), badge(run.status));
  const meta = node('p', 'metadata', [
    run.command + ' / ' + run.mode, date.format(new Date(run.started_at)), duration(run.started_at, run.ended_at),
    run.id.slice(0, 8),
  ].join(' · '));
  const actions = node('div', 'run-actions');
  if (artifacts.some(item => item.path === 'run-report.html')) {
    actions.append(link('Run report ↗', artifactUrl(run.id, 'run-report.html'), 'button primary'));
  } else if (artifacts.some(item => item.path === 'report.html')) {
    actions.append(link('Run report ↗', artifactUrl(run.id, 'report.html'), 'button primary'));
  }
  const logName = artifacts.some(item => item.path === 'run.log') ? 'run.log' : 'run.jsonl';
  actions.append(link('Run log ↗', artifactUrl(run.id, logName), 'button'));
  if (artifacts.some(item => item.path === 'log.html')) {
    actions.append(link('Overview ↗', artifactUrl(run.id, 'log.html'), 'button'));
  }
  const count = execution?.passed ?? exercised.filter(item => item.status === 'PASS').length;
  const system = run.summary?.system || {};
  const pair = (series, unit) => {
    if (!series || series.avg == null) return null;
    return series.max == null ? series.avg + unit : series.avg + unit + ' / ' + series.max + unit;
  };
  const metrics = [
    [execution?.scenarios ? 'Requirements passed' : 'Scenarios passed', count],
    ['Fault probes detected', execution?.faults_total ? execution.faults_detected + '/' + execution.faults_total : '—'],
    ['Decisions', decisions.length],
  ];
  if (execution?.scenarios) {
    metrics.pop();
    metrics.splice(1, 0, ['Planned scenarios passed', execution.scenarios.passed + '/' + execution.scenarios.planned]);
  }
  const cpu = pair(system.cpu_percent, '%');
  const mem = pair(system.memory_percent, '%');
  const modelRss = pair(system.model_rss_mb, ' MB');
  if (cpu) metrics.push(['CPU avg / max', cpu]);
  if (mem) metrics.push(['Memory avg / max', mem]);
  if (modelRss) metrics.push(['Model RSS avg / max', modelRss]);
  const stats = node('div', 'stats');
  for (const [name, value] of metrics) {
    const stat = node('div', 'stat');
    stat.append(node('strong', 'stat-value', value), node('span', 'muted', name));
    stats.append(stat);
  }
  header.append(heading, meta, actions, stats);
  const environment = renderEnvironment(detail.environment);
  if (environment) header.append(environment);
  const results = renderResults(cases);
  if (results) header.append(results);
  if (failure?.reasons.length) {
    const reasons = node('section', 'alert');
    reasons.append(node('h3', '', run.status === 'CANCELLED' ? 'Why the run stopped' : 'Why the run failed'));
    const list = node('ul');
    for (const reason of failure.reasons) {
      const row = node('li', '', reason.category + ' · ' + reason.headline);
      if (reason.cases?.length) {
        row.append(node('p', 'metadata', reason.cases.map(item => item.case_id + ' (' + item.phase + ')').join(', ')));
      } else if (reason.event_id) {
        row.append(node('p', 'metadata', 'Event ' + reason.event_id));
      }
      list.append(row);
    }
    reasons.append(list);
    header.append(reasons);
  }
  if (failure?.analysis) {
    const analysis = node('section', 'case-row');
    analysis.append(node('h3', '', 'Local model analysis'),
      node('p', '', failure.analysis.assessment), node('p', '', 'Next check · ' + failure.analysis.next_check),
      node('p', 'metadata', failure.analysis.model + ' · Evidence events ' + failure.analysis.event_ids.join(', ')));
    header.append(analysis);
  }

  const tabs = node('nav', 'tabs');
  tabs.setAttribute('aria-label', 'Run detail sections');
  const sections = [['Tests', cases.length], ['Decisions', decisions.length],
    ['Activity', null], ['Artifacts', artifacts.length]];
  if (comparison) sections.splice(1, 0, ['Baseline', null]);
  for (const [tab, count] of sections) {
    const button = elButton(count === null ? tab : tab + ' · ' + count,
      'tab' + (tab === state.tab ? ' active' : ''), () => {
        state.tab = tab;
        state.detailKey = '';
        renderDetail(detail);
        root.querySelector('.tab.active')?.focus();
      });
    button.setAttribute('aria-pressed', String(tab === state.tab));
    tabs.append(button);
  }
  const content = node('div', 'tab-content');
  const rows = {
    Tests: () => cases.map(item => renderCase(item, run.id, cases)),
    Decisions: () => decisions.map(renderEvent),
    Baseline: () => comparison ? renderComparison(comparison) : [],
    Activity: () => activity.slice().reverse().map(renderEvent),
    Artifacts: () => artifacts.map(item => {
      const row = node('div', 'artifact');
      row.append(link(item.path, artifactUrl(run.id, item.path)), node('span', 'muted', size(item.size)));
      return row;
    }),
  }[state.tab]();
  const empty = { Tests: 'No test executions recorded.', Decisions: 'No decisions recorded.',
    Activity: 'No activity recorded.', Artifacts: 'Artifacts are indexed when the run finishes.' };
  content.append(...(rows.length ? rows : [node('p', 'blank', empty[state.tab])]));
  root.replaceChildren(header, tabs, content);
  root.querySelectorAll('details[data-event]').forEach(el => { el.open = expanded.has(el.dataset.event); });
}

function size(bytes) {
  return bytes < 1024 ? bytes + ' B' : (bytes / 1024).toFixed(1) + ' KB';
}

async function json(url) {
  const result = await fetch(url, { cache: 'no-store' });
  if (!result.ok) throw new Error('HTTP ' + result.status);
  return result.json();
}

async function loadEvents(id, item) {
  const events = [...state.events];
  let batch;
  do {
    const response = await json(caseUrl(id, 'events', item, events.at(-1)?.id));
    batch = response.events;
    events.push(...batch);
  } while (batch.length === 500);
  return events;
}

async function refresh() {
  const ticket = ++state.generation;
  const filters = new URLSearchParams({ target: $('target').value, status: $('status').value,
    limit: pageSize, offset: state.offset });
  try {
    const list = await json('/api/runs?' + filters);
    if (ticket !== state.generation) return;
    if (!state.id && list.runs.length) select(list.runs[0].id);
    renderRunList(list);
    if (state.id) {
      const id = state.id;
      const item = state.case;
      const [detail, log] = await Promise.all([
        json('/api/runs/' + id),
        item && state.tab === 'Tests' ? loadEvents(id, item) : null,
      ]);
      if (ticket !== state.generation) return;
      if (log) state.events = log;
      state.eventKey = item ? item.phase + '/' + item.case_id : '';
      const key = JSON.stringify([detail, state.tab, state.eventKey, state.events]);
      if (key !== state.detailKey) {
        state.detailKey = key;
        renderDetail(detail);
      }
    } else {
      renderDetail(null);
    }
    $('connection').textContent = 'Local database connected';
    $('connection').classList.remove('offline');
  } catch (error) {
    if (ticket !== state.generation) return;
    $('connection').textContent = 'Results unavailable · ' + error.message;
    $('connection').classList.add('offline');
    if (!$('runs').childElementCount) $('runs').append(node('p', 'blank', 'Could not load run history.'));
  }
}

for (const filter of [$('target'), $('status')]) {
  filter.addEventListener('change', () => {
    state.offset = 0;
    select('');
    refresh();
  });
}
$('refresh').addEventListener('click', refresh);
$('back').addEventListener('click', () => { state.offset -= pageSize; refresh(); });
$('next').addEventListener('click', () => { state.offset += pageSize; refresh(); });
const syncHash = () => {
  const id = location.hash.slice(1);
  select(/^[a-f0-9]{32}$/.test(id) ? id : '');
  refresh();
};
window.addEventListener('hashchange', syncHash);
if (!/^[a-f0-9]{32}$/.test(state.id)) state.id = '';
syncHash();
setInterval(() => { if (!document.hidden) refresh(); }, 2000);
