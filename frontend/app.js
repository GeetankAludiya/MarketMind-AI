'use strict';

const el = id => document.getElementById(id);
const input = el('client');
const list = el('choices');
const submit = el('generate');
const currency = new Intl.NumberFormat('en-US', {style:'currency', currency:'USD'});
const money = n => n == null ? '—' : currency.format(n);
const label = row => row.client + '  ·  ' + row.case_id;
const readable = name => name.replaceAll('_', ' ');
const ad = id => 'Ad ' + id.replace(/^ad_/, '');
let requests = [], current = null, matches = [], cursor = -1, busy = false;

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function notice(text, error = false) {
  el('notice').textContent = text;
  el('notice').classList.toggle('error', error);
  el('notice').hidden = !text;
}

async function api(url, options) {
  const res = await fetch('/api/requests' + url, options);
  const data = await res.json();
  if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Request unavailable.');
  return data;
}

function closeList() {
  list.hidden = true;
  input.setAttribute('aria-expanded', 'false');
  input.removeAttribute('aria-activedescendant');
  cursor = -1;
}

function updateCursor(next) {
  if (!matches.length) return;
  if (cursor >= 0) list.children[cursor].setAttribute('aria-selected', 'false');
  cursor = (next + matches.length) % matches.length;
  const active = list.children[cursor];
  active.setAttribute('aria-selected', 'true');
  input.setAttribute('aria-activedescendant', active.id);
  active.scrollIntoView({block:'nearest'});
}

function showChoices() {
  if (busy || input.disabled) return;
  const query = current ? '' : input.value.trim().toLowerCase();
  matches = requests.filter(row => label(row).toLowerCase().includes(query));
  cursor = -1;
  input.removeAttribute('aria-activedescendant');
  list.replaceChildren();
  matches.forEach((row, i) => {
    const option = element('div', '', 'option');
    option.id = 'option-' + i;
    option.setAttribute('role', 'option');
    option.setAttribute('aria-selected', 'false');
    option.append(element('strong', row.client), element('code', row.case_id), element('span', money(row.budget_usd)));
    option.onclick = () => select(row);
    list.appendChild(option);
  });
  if (!matches.length) list.append(element('p', 'No matching request. Try another name or ID.'));
  list.hidden = false;
  list.scrollTop = 0;
  input.setAttribute('aria-expanded', 'true');
}

function select(row) {
  closeList();
  current = row;
  input.value = label(row);
  el('budget').textContent = money(row.budget_usd) + ' available';
  el('question').textContent = row.question;
  el('brief').hidden = false;
  el('hint').hidden = true;
  el('result').hidden = true;
  el('metrics').open = false;
  submit.disabled = false;
  notice('');
  document.title = label(row) + ' · MarketMind AI';
  history.replaceState(null, '', '#' + row.case_id);
}

input.addEventListener('click', () => {
  if (current) input.select();
  showChoices();
});
input.addEventListener('input', () => {
  current = null;
  el('brief').hidden = el('result').hidden = submit.disabled = true;
  el('hint').hidden = false;
  document.title = 'Campaign planner · MarketMind AI';
  history.replaceState(null, '', location.pathname);
  notice('');
  showChoices();
});
input.addEventListener('keydown', event => {
  if (event.key === 'Escape' || event.key === 'Tab') closeList();
  if (['ArrowDown','ArrowUp'].includes(event.key)) {
    event.preventDefault();
    if (list.hidden) showChoices();
    updateCursor(event.key === 'ArrowDown' ? cursor + 1 : cursor < 0 ? matches.length-1 : cursor - 1);
  }
  if (event.key === 'Enter' && !list.hidden && matches.length) {
    event.preventDefault();
    select(matches[Math.max(cursor, 0)]);
    submit.focus();
  }
});
el('toggle').onclick = () => {
  if (!list.hidden) return closeList();
  input.focus();
  input.select();
  showChoices();
};
document.addEventListener('pointerdown', e => { if (!e.target.closest('.picker')) closeList(); });

function display(answer) {
  el('case').textContent = answer.case_id;
  const allocations = el('allocations');
  allocations.replaceChildren();
  for (const a of answer.allocations_json) {
    const tr = allocations.insertRow();
    tr.append(element('td', ad(a.ad_id)), element('td', a.region), element('td', money(a.allocation_usd)));
  }
  if (!allocations.rows.length) {
    const cell = allocations.insertRow().insertCell();
    cell.colSpan = 3;
    cell.textContent = 'No placement recommended';
  }
  el('balance').textContent = money(answer.unallocated_budget_usd);
  el('explanation').textContent = answer.rationale;
  const metrics = answer.decision_metrics_json;
  const m = metrics[0];
  el('count').textContent = metrics.length;
  const primary = {cost_per_outcome:'Cost / result', projected_net:'Est. net at cap', outcomes_per_dollar:'Results / $'};
  const headings = ['Market', 'Ad variant', 'Past spend', 'Results', primary[m.primary_metric], 'Quality', 'Status'];
  el('columns').replaceChildren(...headings.map(h => element('th', h)));
  const rule = readable(m.secondary_metric) + ' ' + (m.operator === '<=' ? '≤' : '≥') + ' ' + m.limit + '%';
  el('limit').textContent = 'Quality rule · ' + rule;
  const historyRows = el('history');
  historyRows.replaceChildren();
  for (const row of metrics) {
    const tr = historyRows.insertRow();
    const selected = row.status === 'Selected';
    const status = selected ? 'win' : row.status === 'Eligible' ? 'ok' :
      ['Quality unknown','Pending results'].includes(row.status) ? 'pending' : 'excluded';
    if (selected) tr.classList.add('selected');
    const value = row.primary_unit === 'USD' ? money(row.primary_value) : row.primary_value ?? '—';
    const quality = row.secondary_value == null ? '—' : row.secondary_value + '%';
    [row.region, ad(row.ad_id), money(row.spend_usd), row.qualifying_outcomes ?? '—', value, quality, row.status]
      .forEach((v,i) => {
        const cell = tr.insertCell();
        cell.dataset.label = headings[i];
        cell.append(element('span', v, i === 6 ? 'status ' + status : ''));
      });
  }
  el('result').hidden = false;
}

submit.onclick = async () => {
  if (!current || busy) return;
  closeList();
  busy = submit.disabled = input.disabled = el('toggle').disabled = true;
  submit.querySelector('span').textContent = 'Generating…';
  el('result').hidden = true;
  notice('Checking the client request, past results and budget limits…');
  try {
    const answer = await api('/' + current.case_id + '/recommendation', {
      method:'POST', headers:{'X-MarketMind':'generate'}
    });
    if (answer.case_id !== current.case_id) throw new Error('The request changed. Please reload.');
    display(answer);
    notice('');
  } catch (error) {
    notice(error.message, true);
  } finally {
    busy = submit.disabled = input.disabled = el('toggle').disabled = false;
    submit.querySelector('span').textContent = 'Generate recommendation';
  }
};

async function init() {
  try {
    requests = await api('');
    input.disabled = el('toggle').disabled = false;
    input.placeholder = 'Search by client or request ID';
    const explicit = requests.find(r => r.case_id === location.hash.slice(1));
    if (explicit) select(explicit);
  } catch {
    input.placeholder = 'Requests unavailable';
    notice('Could not load client requests. Check the local server and reload.', true);
  }
}
init();
