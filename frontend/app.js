// Small inline icons keep the planner usable offline.
const paths = {
  menu:'M3 6h18M3 12h18M3 18h18',
  panel:'M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM9 4v16',
  right:'m9 6 6 6-6 6', close:'m6 6 12 12M6 18 18 6',
  filter:'M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0M13 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
  help:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 4 2.8Q12 12.2 12 14m0 3h.01',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6',
  pie:'M10 3a9.2 9.2 0 1 0 11 11H10ZM14 2v8h8a10 10 0 0 0-8-8Z',
  file:'M6 2h8l5 5v13q0 2-2 2H6q-2 0-2-2V4q0-2 2-2ZM13 2v6h6M8 12h7m-7 4h5',
  database:'M4 5a8 3 0 1 0 16 0 8 3 0 1 0-16 0Zm0 0v14a8 3 0 0 0 16 0V5M4 12a8 3 0 0 0 16 0',
  activity:'M2 12h5l3-9 4 18 3-9h5',
  target:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0ZM12 12h.01',
  calendar:'M5 5h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V7q0-2 2-2ZM7 3v4M17 3v4M3 10h18',
  flag:'M5 22V4c6-5 9 5 16 0v10c-7 5-10-5-16 0',
  download:'M12 3v12m-5-5 5 5 5-5M4 15v4q0 2 2 2h12q2 0 2-2v-4',
  check:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM8 12l3 3 5-6',
  spark:'M10 3c1.5 7 2 8 9 9.5-7 1.5-7.5 2.5-9 9.5-1.5-7-2-8-9-9.5C8 11 8.5 10 10 3ZM19 2v6m-3-3h6',
  pin:'M20 10q0 5-8 12-8-7-8-12a8 8 0 1 1 16 0ZM15 10a3 3 0 1 0-6 0 3 3 0 1 0 6 0Z',
  bulb:'M9 18c0-4-4-4-4-9a7 7 0 1 1 14 0c0 5-4 5-4 9ZM10 22h4',
  refresh:'M4 5v5h5m11 9v-5h-5M4 10a8 8 0 0 1 15-2M20 14a8 8 0 0 1-15 2',
};
const icon = key => `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[key]}"/></svg>`;
const $ = selector => document.querySelector(selector);
document.querySelectorAll('[data-icon]').forEach(el => el.innerHTML = icon(el.dataset.icon));

// Escape all client text, including any quote returned by Qwen.
const esc = value => String(value ?? '—').replaceAll('&','&amp;').replaceAll('<','&lt;')
  .replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#39;');
const amount = n => n == null ? '—' : Number(n).toLocaleString('en-US', {maximumFractionDigits:2});
const money = n => n == null ? '—' : '$' + Number(n).toFixed(2).replace(/\.00$/, '');
const date = str => str ? new Date(str + 'T00:00:00').toLocaleDateString('en-US', {month:'short',day:'numeric',year:'numeric'}) : '—';
const label = s => esc(s?.replaceAll('_',' ')).replace(/^./, c => c.toUpperCase());
const ad = id => esc(id.replace(/^ad_/, 'Ad '));
const caseNum = id => esc(id.replace(/^case_/, '#'));
const objective = key => key === 'max_confirmed_outcomes' ? 'Maximize confirmed outcomes' : label(key);
const colors = ['#7054ed','#28bba7','#ee9e45','#599ae8','#ce699e'];
const swatch = color => `<i class="dot" style="background:${color}"></i>`;
const mobile = matchMedia('(max-width: 820px)');
let requests = [], current = null, result = null, page = 'plan', pending = null;
let budget = '', useQwen = false;

// All data comes from the same FastAPI server that serves this page.
async function api(url, options = {}) {
  let response;
  try {
    response = await fetch('/api/requests' + url, options);
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    $('#connection').textContent = 'Disconnected';
    throw new Error('The local server is unavailable. Restart the API and try again.');
  }
  $('#connection').innerHTML = '<i class="online"></i>API connected';
  const data = await response.json();
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? data.detail[0]?.msg : data.detail;
    throw new Error(detail || 'Could not load the request.');
  }
  return data;
}

function renderList() {
  const query = $('#search').value.toLowerCase().trim();
  const objective = $('#objective').value;
  const rows = requests.filter(r => (!objective || r.objective === objective) &&
    `${r.client} ${r.case_id} ${caseNum(r.case_id)} ${r.question}`.toLowerCase().includes(query));
  $('#count').textContent = rows.length;
  $('#requests').innerHTML = rows.map(row => {
    const letters = row.client.split(/\s+/).filter(word => word !== '&').map(word => word[0]).join('').slice(0,2);
    const tone = [...row.client].reduce((total, ch) => total * 31 + ch.charCodeAt(0), 0) % 7;
    return `<a class="ticket" href="#${esc(row.case_id)}" ${row.case_id === current?.case_id ? 'aria-current="true"' : ''}>
      <span class="ticket-title"><span class="initial tone-${tone}">${esc(letters)}</span>
        <strong>${esc(row.client)}</strong><small>${caseNum(row.case_id)}</small>
        <b>${money(row.budget_usd)}</b></span>
      <span class="preview">${esc(row.question)}</span></a>`;
  }).join('') || '<p class="empty">No matching requests.</p><button class="text-button" id="clear">Clear filters</button>';
}

function renderHeading() {
  const r = current;
  const ready = result?.verdict === 'PASS' && result.plan;
  document.title = `${r.client} ${caseNum(r.case_id)} · MarketMind AI`;
  $('#heading').innerHTML = `<div class="line"><h1>${esc(r.client)} <small>Request ${caseNum(r.case_id)}</small></h1>
    <button class="secondary" id="export" aria-label="Export plan as JSON" title="Download JSON" ${ready ? '' : 'disabled'}>
      ${icon('download')}<span>Export plan</span></button></div>
    <div class="meta">
      <span>${icon('target')}${objective(r.objective)}</span>
      <span>${icon('calendar')}As of ${date(r.as_of)}</span>
      ${r.decision_deadline ? `<span>${icon('flag')}Due ${date(r.decision_deadline)}</span>` : ''}
    </div>`;
}

function settings() {
  return `<form class="card settings" id="settings">
    <div class="line"><h2>Plan settings</h2>${icon('filter')}</div>
    <div class="line"><label for="budget">Budget (USD)</label>
      <button type="button" class="text-button" id="reset">${icon('refresh')}Reset</button></div>
    <div class="input"><span>$</span><input type="number" id="budget" required step="0.01" min="0.01"
      max="${current.budget_usd}" value="${esc(budget)}" aria-describedby="limit"><span id="limit">Max ${money(current.budget_usd)}</span></div>
    <label class="switch-line"><span>Check with local Qwen3
      <small>Optional · May take several minutes</small></span>
      <input id="qwen" role="switch" type="checkbox" ${useQwen ? 'checked' : ''}></label>
    <button class="primary" ${pending ? 'disabled' : ''}>${icon('spark')}Run plan</button>
    <small id="draft-change" hidden>Run the plan to apply your changes.</small>
  </form>`;
}

// The chart includes money kept aside so the pieces always represent the full budget.
function allocation(plan) {
  const slices = plan.allocations.map((a, i) => ({
    name: esc(a.region) + (plan.allocations.some(b => a !== b && b.region === a.region) ? ` · ${ad(a.ad_id)}` : ''),
    value: a.allocation_usd, color: colors[i % colors.length],
  }));
  slices.push({name:'Unallocated', value:plan.unallocated_usd, color:'#e6e7f0'});
  let offset = 0;
  const arcs = slices.map(s => {
    const percent = 100 * s.value / plan.budget_usd;
    const gap = percent >= 99.999 ? 0 : Math.min(.65, percent * .15);
    const arc = `<circle r="43" cx="50" cy="50" pathLength="100" stroke="${s.color}"
      stroke-dasharray="${percent-gap} ${100-percent+gap}" stroke-dashoffset="${-offset}"/>`;
    offset += percent;
    return s.value ? arc : '';
  }).join('');
  const net = current.objective === 'net_value';
  const estimate = plan.allocations.reduce((n, a) => n + (net ? a.projected_net_usd : a.projected_results), 0);
  return `<section class="card allocation">
    <div class="line"><h2>Budget allocation</h2>
      <span class="verified">${icon('check')}Checks passed</span></div>
    <div class="chart">
      <div class="donut"><svg viewBox="0 0 100 100" fill="none" stroke-width="12" aria-hidden="true">${arcs}</svg>
        <span><strong>${money(plan.budget_usd)}</strong>Total budget</span></div>
      <div class="legend">${slices.map(s => `<div>${swatch(s.color)}<span>${s.name}</span><b>${money(s.value)}</b></div>`).join('')}</div>
    </div>
    <div class="totals">
      <div>Allocated <strong>${money(plan.allocated_usd)}</strong></div>
      <div>${net ? 'Est. net value' : 'Est. results'} <strong>${net ? money(estimate) : amount(estimate)}</strong></div>
    </div>
  </section>`;
}

function placements(plan) {
  const net = current.objective === 'net_value';
  if (plan.status === 'Hold') return `<section class="card">
    <h2>Keep ${money(plan.unallocated_usd)} unspent</h2>
    <p>No placement qualifies at this budget. See Evidence for each decision.</p></section>`;
  const rows = plan.allocations.map((a, i) => {
    const row = plan.evidence.find(e => e.delivery_id === a.delivery_id);
    return `<tr><th scope="row">${swatch(colors[i % colors.length])}${ad(a.ad_id)}</th>
      <td data-title="Market">${esc(a.region)}</td><td data-title="Platform">${esc(row.platform)}</td>
      <td data-title="Past cost / result">${money(row.cpa_usd)}</td><td data-title="Est. results">${amount(a.projected_results)}</td>
      ${net ? `<td data-title="Est. net">${money(a.projected_net_usd)}</td>` : ''}
      <td class="spend">${money(a.allocation_usd)}</td></tr>`;
  }).join('');
  return `<section class="card table-card">
    <div class="line"><h2>Recommended placements <span class="count">${plan.allocations.length}</span></h2>
      <button class="text-button" data-page="evidence">View evidence ${icon('right')}</button></div>
    <div class="table-scroll" tabindex="0"><table>
      <thead><tr><th>Ad</th><th>Market</th><th>Platform</th><th>Past cost / result</th>
      <th>Est. results</th>${net ? '<th>Est. net</th>' : ''}<th>Allocation</th></tr></thead>
      <tbody>${rows}</tbody></table></div>
    <div class="estimate">${icon('target')}<span>${esc(current.qualifying_outcome).replace(/\.$/,'')}. Estimates assume past performance continues.</span></div>
  </section>`;
}

function explanation(plan) {
  // Explain only comparisons supported by the returned evidence for this request.
  const messages = [];
  const funded = plan.evidence.filter(row => row.allocation_usd > 0);
  for (const row of funded) {
    const placement = `${ad(row.ad_id)} in ${esc(row.region)}`;
    if (current.objective === 'net_value') {
      messages.push(`${placement} has an estimated net contribution of ${money(row.projected_net_usd)} after spending ${money(row.allocation_usd)}.`);
      continue;
    }
    const alternative = plan.evidence.find(other => other.scope_id === row.scope_id &&
      other.ad_id !== row.ad_id && other.cpa_usd > row.cpa_usd &&
      ['Shared scope limit reached', 'Request budget used'].includes(other.decision_reason));
    if (alternative) {
      messages.push(`In ${esc(row.region)}, ${ad(row.ad_id)} cost ${money(row.cpa_usd)} per confirmed result, compared with ${money(alternative.cpa_usd)} for ${ad(alternative.ad_id)}.`);
    }
    if (row.allocation_usd === row.scope_cap_usd) {
      messages.push(`${placement} uses the full ${money(row.scope_cap_usd)} available for that placement across all ads.`);
    } else if (row.allocation_usd === row.ad_cap_usd) {
      messages.push(`${placement} reaches its ${money(row.ad_cap_usd)} ad limit.`);
    }
  }
  if (funded.length && plan.unallocated_usd) {
    messages.push(`Keep ${money(plan.unallocated_usd)} unspent.`);
  }
  return messages;
}

function planView(plan) {
  const reasons = plan ? [...explanation(plan), ...plan.notes] : [];
  let summary;
  if (pending) {
    summary = `<div class="card centered"><div class="loader"></div><h2>Checking the plan…</h2>
      <p>${useQwen ? 'Waiting for the local model and the three agents.' : 'Comparing placements and checking spending limits.'}</p>
      <button class="text-button" id="cancel">Stop waiting</button></div>`;
  } else if (!plan) {
    const title = result?.verdict === 'REVIEW' ? 'Needs human review' : 'No plan available';
    const messages = result?.checks.flatMap(c => [...c.errors, ...c.review]) || [];
    summary = `<article class="card"><h2>${title}</h2><p>No spending recommendation was released.</p>
      ${messages.map(text => `<p>${esc(text)}</p>`).join('')}
      ${result ? '<button class="text-button" data-page="activity">View agent activity</button>' : ''}</article>`;
  } else {
    summary = allocation(plan);
  }
  return `<div class="grid">${summary}${settings()}</div>` + (plan ? `
    ${placements(plan)}
    <section class="card reasoning">
      <h2>${icon('bulb')}Why this plan?</h2>
      <p>${esc(plan.policy)}</p>
      ${reasons.length ? `<ul>${reasons.map(note => `<li>${esc(note)}</li>`).join('')}</ul>` : ''}
    </section>` : '');
}

function facts(items) {
  return `<dl>${items.map(([key,value]) => `<div><dt>${key}</dt><dd>${value}</dd></div>`).join('')}</dl>`;
}

function requestView(plan) {
  const r = current;
  const rules = plan?.requirements.rules || [];
  return `<section class="card"><h2>Client question</h2><blockquote>${esc(r.question)}</blockquote>
    ${facts([['Original budget',money(r.budget_usd)], ['Campaign',esc(r.campaign_id)],
      ['Use reports through', date(r.as_of)], ['Decision due',date(r.decision_deadline)]])}</section>
    <section class="card"><h2>What counts as success?</h2>
    ${facts([['Campaign goal',esc(r.goal)],['Qualifying result',esc(r.qualifying_outcome)],
      ['Primary metric',esc(r.primary_metric)],
      ['Quality requirement',`${label(r.secondary_metric)} must be ${r.secondary_operator === '<=' ? 'at most' : 'at least'} ${amount(r.secondary_limit_pct)}%`]])}</section>
    ${rules.length ? `<section class="card"><h2>Instructions from the question</h2>
      ${rules.map(rule => `<blockquote>${esc(rule.quote)}</blockquote><p>${esc(rule.instruction)}</p>`).join('')}</section>` : ''}`;
}

function evidenceView(plan) {
  if (!plan) return '<div class="card">Evidence is available once a plan passes evaluation.</div>';
  return `<section class="card"><h2>Placement evidence <span class="count">${plan.evidence.length}</span></h2>
    <p>Open a placement to see its historical results, spending limits and source records. Reports after ${date(current.as_of)} are excluded.</p>
    ${plan.evidence.map(row => `<details>
      <summary>
        ${icon('right')}<strong>${ad(row.ad_id)} · ${esc(row.region)}</strong>
        <span>${esc(row.platform)}</span>
        <span class="${row.allocation_usd ? 'verified' : 'reason'}">${row.allocation_usd ? money(row.allocation_usd) + ' proposed' : esc(row.decision_reason === 'Shared scope limit reached' ? 'Other ads used the shared limit' : row.decision_reason)}</span>
      </summary>
      ${facts([
        ['Channel',label(row.channel)],['Audience',esc(row.audience)],
        ['Delivery date',date(row.delivery_date)],['Historical spend',money(row.spend_usd)],
        ['Confirmed results',amount(row.outcomes)],['Past cost per result',money(row.cpa_usd)],
        [label(current.secondary_metric),row.quality_pct == null ? 'Unknown' : `${amount(row.quality_pct)}%`],
        ['Quality rule',`${current.secondary_operator === '<=' ? 'At most' : 'At least'} ${amount(current.secondary_limit_pct)}%`],
        ['Shared placement limit', row.scope_cap_usd == null ? 'Not specified' : money(row.scope_cap_usd)],
        ['Ad limit',row.ad_cap_usd == null ? 'Not specified' : money(row.ad_cap_usd)],
        ...(current.objective === 'net_value' ? [['Unit contribution',money(row.unit_net_usd)],['Required booking',money(row.required_booking_usd)]] : []),
        ['Delivery ID',esc(row.delivery_id)], ['Placement ID',esc(row.scope_id)],
        ['Outcome report',esc(row.outcome_report)],['Quality report',esc(row.secondary_report)],
        ['Limit record',esc(row.limit_id)],['Limit reason',esc(row.reason)],
      ])}
    </details>`).join('')}</section>`;
}

function activityView(plan) {
  if (!result) return '<div class="card">Run a plan to see the steps the agents took.</div>';
  const {model, steps, checks} = result;
  const mode = model.mode === 'qwen' ? 'Python rules and local Qwen3' : 'Python rules';
  const stages = [
    ['Requirement Agent',`${mode} · ${objective(current.objective)} · ${money(result.budget_usd)} budget`],
    ['Decision Agent',plan?.policy || 'Prepared a draft for evaluation.'],
    ['Evaluator Agent',`Checked the request, evidence, spending limits and totals. Final verdict is ${esc(result.verdict)}.`],
  ];
  return `<section class="card"><h2>Agent activity</h2>
    ${stages.map(([name,text],i) => `<div class="stage"><b>${i+1}</b><div><strong>${name}</strong><p>${text}</p>
      ${!i && model.selection ? `<blockquote>${esc(model.selection.quote)}</blockquote>` : ''}
      ${!i && model.warning ? `<p>${esc(model.warning)}</p>` : ''}</div></div>`).join('')}</section>
    <section class="card"><h2>Evaluation history</h2>
      <p>${steps.map(esc).join(' → ')}</p>
      ${checks.map((check,i) => `<h3>Check ${i+1} · ${esc(check.verdict)}</h3>
        ${[...check.errors,...check.review].map(text => `<p>${esc(text)}</p>`).join('')}`).join('')}
    </section>`;
}

function display() {
  $('#tabs').hidden = false;
  document.querySelectorAll('#tabs button').forEach(button => {
    button.setAttribute('aria-current', String(button.dataset.page === page));
  });
  const views = {plan:planView,request:requestView,evidence:evidenceView,activity:activityView};
  $('#view').innerHTML = views[page](result?.verdict === 'PASS' ? result.plan : null);
  if (page === 'plan') {
    $('#settings').onsubmit = event => {
      event.preventDefault();
      if (!pending) {
        $('#main').scrollTop = 0;
        runPlan();
      }
    };
    $('#budget').oninput = () => { budget = $('#budget').value; showChanges(); };
    $('#qwen').onchange = () => { useQwen = $('#qwen').checked; showChanges(); };
    $('#reset').onclick = () => {
      budget = String(current.budget_usd);
      $('#budget').value = budget;
      showChanges();
    };
    if (pending) {
      $('#settings').querySelectorAll('input,button').forEach(el => el.disabled = true);
      $('#cancel').onclick = () => {
        pending.abort();
        pending = null;
        notify('Stopped waiting for this plan. A local model already running may take time to finish.');
        display();
      };
    } else showChanges();
  }
}

function showChanges() {
  const changed = result && (Number(budget) !== result.budget_usd || useQwen !== (result.model.mode !== 'rules'));
  $('#draft-change').hidden = !changed;
  $('#export').disabled = !!changed || !result?.plan || result.verdict !== 'PASS';
}

function notify(message = '', retry = false) {
  $('#message').innerHTML = message ? `<div class="notice">${esc(message)}
    ${retry ? '<button id="retry" class="text-button">Try again</button>' : ''}</div>` : '';
}

async function runPlan() {
  const controller = new AbortController();
  pending = controller;
  result = null;
  notify();
  renderHeading();
  display();
  try {
    const data = await api(`/${current.case_id}/plan`, {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({budget_usd:budget, use_qwen:useQwen}), signal:controller.signal
    });
    if (controller !== pending) return;
    if (data.case_id !== current.case_id || data.budget_usd !== Number(budget)) {
      throw new Error('The response does not match this request and budget. Please run again.');
    }
    result = data;
    if (result.model.warning) notify(result.model.warning);
  } catch (error) {
    if (controller === pending) notify(error.message, true);
  } finally {
    if (controller === pending) {
      pending = null;
      renderHeading();
      display();
    }
  }
}

// Ignore late responses after switching cases, including slow local model calls.
async function selectCase() {
  pending?.abort();
  const controller = new AbortController();
  pending = controller;
  page = 'plan';
  result = null;
  useQwen = false;
  const id = location.hash.slice(1) || 'case_37';
  current = requests.find(r => r.case_id === id);
  renderList();
  $('#requests [aria-current]')?.scrollIntoView({block:'nearest'});
  $('#main').scrollTop = 0;
  $('#tabs').hidden = true;
  $('#heading').innerHTML = '';
  $('#view').innerHTML = '';
  notify();
  if (!current) {
    pending = null;
    notify('This request is outside the shortlist. Choose a supported request from the list.');
    return;
  }
  renderHeading();
  try {
    const details = await api('/' + current.case_id, {signal:controller.signal});
    if (controller !== pending) return;
    current = details;
    budget = String(current.budget_usd);
    await runPlan();
  } catch (error) {
    if (pending === controller) {
      pending = null;
      notify(error.message, true);
    }
  }
}

async function init() {
  try {
    requests = await api('');
    await selectCase();
  } catch (error) {
    $('#connection').textContent = 'Connection error';
    notify('Could not load the requests. Check the local API and try again.',true);
  }
}

function drawer(open) {
  document.body.classList.toggle('drawer', open);
  $('#sidebar').inert = mobile.matches && !open;
  $('#main').inert = $('.topbar').inert = mobile.matches && open;
  if (mobile.matches) (open ? $('#close-list') : $('#open-list')).focus();
}
$('#toggle-list').onclick = () => {
  const hidden = document.body.classList.toggle('collapsed');
  $('#toggle-list').setAttribute('aria-expanded',String(!hidden));
};
$('#open-list').onclick = () => drawer(true);
$('#close-list').onclick = $('#shade').onclick = () => drawer(false);
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && document.body.classList.contains('drawer')) drawer(false);
});
mobile.onchange = () => {
  document.body.classList.remove('drawer');
  $('#main').inert = $('.topbar').inert = false;
  $('#sidebar').inert = mobile.matches;
};
$('#sidebar').inert = mobile.matches;
$('#help').onclick = () => $('#guide').showModal();
$('#dismiss').onclick = () => $('#guide').close();
$('#search').oninput = renderList;
$('#objective').onchange = renderList;
$('#filter').onclick = () => {
  const open = $('#objectives').hidden;
  $('#objectives').hidden = !open;
  $('#filter').setAttribute('aria-expanded',String(open));
  if (!open) {
    $('#objective').value = '';
    renderList();
  }
};
$('#requests').onclick = e => {
  if (e.target.closest('.ticket') && mobile.matches) drawer(false);
  if (e.target.closest('#clear')) {
    $('#search').value = $('#objective').value = '';
    renderList();
  }
};
$('#main').onclick = e => {
  const tab = e.target.closest('[data-page]');
  if (tab) {
    page = tab.dataset.page;
    display();
    $('#main').scrollTop = 0;
  }
  if (e.target.closest('#retry')) {
    if (!requests.length) init();
    else if ($('#tabs').hidden) selectCase();
    else runPlan();
  }
  if (e.target.closest('#export') && result?.verdict === 'PASS' && result.plan) {
    const file = new Blob([JSON.stringify(result,null,2)],{type:'application/json'});
    const link = document.createElement('a');
    link.href = URL.createObjectURL(file);
    link.download = `MarketMind-${result.case_id}-${result.budget_usd}USD.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  }
};
window.addEventListener('hashchange',selectCase);
init();
