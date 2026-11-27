const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));
const state = {
  data: null,
  seenTrades: new Set(),
  seeded: false,
  sound: localStorage.getItem('kmd.sound') !== '0',
  reduce: localStorage.getItem('kmd.reduce') === '1',
  compact: localStorage.getItem('kmd.compact') === '1',
  connection: 'connecting',
  settingsDirty: false,
  settingsBusy: false,
  stopBusy: false,
};

const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (ch) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[ch]));

const num = (value, digits = 2) => {
  if (value === null || value === undefined || value === '') return '—';
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  return n.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
};
const usd = (value, digits = 2) => {
  if (value === null || value === undefined || value === '') return '—';
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  return `${n < 0 ? '-' : ''}$${Math.abs(n).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
};
const pct = (value, digits = 2) => {
  if (value === null || value === undefined || value === '') return '—';
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  return `${n > 0 ? '+' : ''}${n.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}%`;
};
const shortTime = (ts) => (ts ? String(ts).slice(11, 19) : '—');
const shortDate = (ts) => (ts ? String(ts).slice(0, 16).replace('T', ' ') : '—');
const signClass = (value) => (Number(value) > 0 ? 'pos' : Number(value) < 0 ? 'neg' : 'neutral');
const ageLabel = (seconds) => {
  if (seconds === null || seconds === undefined) return '—';
  const n = Number(seconds);
  if (!Number.isFinite(n)) return '—';
  if (n < 60) return `${Math.round(n)}s`;
  if (n < 3600) return `${Math.round(n / 60)}m`;
  return `${Math.round(n / 3600)}h`;
};
const messageDecision = (message) => String((message?.payload?.decision) || message?.decision || '');
const messageAgent = (message) => String((message?.payload?.agent) || message?.sender || '');
const messageFindings = (message) => message?.payload?.findings || {};
const messageMarket = (message) => message?.payload?.market_data || {};

function setConnection(kind, label) {
  state.connection = kind;
  const el = $('#connection');
  el.className = `connection ${kind === 'online' ? 'online' : kind === 'offline' ? 'offline' : ''}`;
  el.querySelector('span').textContent = label;
  const detail = $('#connectionDetail');
  if (detail) {
    detail.innerHTML = `
      <b>Stream:</b> ${esc(kind === 'online' ? 'connected · Server-Sent Events' : kind === 'offline' ? 'reconnecting' : 'connecting')}<br />
      <b>Endpoints:</b> <code>/api/snapshot</code>, <code>/api/stream</code><br />
      <b>Account source:</b> shared PaperEngine + <code>data/kocelmemdesk.db</code><br />
      <b>Trade authority:</b> PAPER controls only · no live orders`;
  }
}

function setupNav() {
  $$('.nav-item').forEach((link) => {
    link.addEventListener('click', (event) => {
      event.preventDefault();
      const target = link.getAttribute('href').slice(1);
      $$('.nav-item').forEach((item) => item.classList.toggle('active', item === link));
      $$('.section').forEach((section) => section.classList.toggle('active-section', section.id === target));
      window.scrollTo({ top: 0, behavior: state.reduce ? 'auto' : 'smooth' });
    });
  });
}

function setupPreferences() {
  $('#soundSetting').checked = state.sound;
  $('#soundToggle').textContent = state.sound ? '🔊' : '🔇';
  $('#motionSetting').checked = state.reduce;
  $('#compactSetting').checked = state.compact;
  document.body.classList.toggle('reduce-motion', state.reduce);
  document.body.classList.toggle('compact-tables', state.compact);
  $('#soundSetting').addEventListener('change', (event) => {
    state.sound = event.target.checked;
    localStorage.setItem('kmd.sound', state.sound ? '1' : '0');
    $('#soundToggle').textContent = state.sound ? '🔊' : '🔇';
  });
  $('#soundToggle').addEventListener('click', () => {
    $('#soundSetting').checked = !$('#soundSetting').checked;
    $('#soundSetting').dispatchEvent(new Event('change'));
  });
  $('#motionSetting').addEventListener('change', (event) => {
    state.reduce = event.target.checked;
    localStorage.setItem('kmd.reduce', state.reduce ? '1' : '0');
    document.body.classList.toggle('reduce-motion', state.reduce);
  });
  $('#compactSetting').addEventListener('change', (event) => {
    state.compact = event.target.checked;
    localStorage.setItem('kmd.compact', state.compact ? '1' : '0');
    document.body.classList.toggle('compact-tables', state.compact);
  });
  $('#oppSearch').addEventListener('input', renderOpportunities);
  $('#oppStatus').addEventListener('change', renderOpportunities);
  $('#logType').addEventListener('change', renderActivity);
  $('#logSearch').addEventListener('input', renderActivity);
  setInterval(() => {
    $('#clock').textContent = `${new Date().toISOString().slice(11, 19)} UTC`;
  }, 1000);
}

function setKpi(key, text, value, changeKey) {
  const el = $(`[data-kpi="${key}"]`);
  if (!el) return;
  if (changeKey !== undefined) {
    const previous = el.dataset.raw;
    if (previous !== undefined && previous !== String(value)) {
      el.closest('.kpi').classList.remove('bump');
      void el.offsetWidth;
      el.closest('.kpi').classList.add('bump');
    }
    el.dataset.raw = String(value);
  }
  el.textContent = text;
  if (value !== undefined && Number.isFinite(Number(value))) {
    const card = el.closest('.kpi');
    card.classList.toggle('positive', Number(value) > 0);
    card.classList.toggle('negative', Number(value) < 0);
  }
}

function renderRuntime(data) {
  const runtime = data.runtime || {};
  $('#modePill').textContent = String(runtime.mode || 'PAPER').toUpperCase();
  $('#lockPill').textContent = `${String(runtime.live_trading || 'LOCKED').toUpperCase()} · NO LIVE ORDERS`;
  $('#schemaLabel').textContent = `schema ${runtime.schema_version || '—'} · stage ${runtime.stage || '—'}`;
  $('#sessionId').textContent = runtime.session_id || '—';
  const activeCycle = (data.workflow_messages || []).reduce((max, m) => Math.max(max, Number(m.cycle) || 0), 0);
  $('#cycleId').textContent = activeCycle ? `#${activeCycle}` : '—';
  $('#workflowTag').textContent = `${(runtime.workflow || []).length} steps`;
}

function renderOverview(data) {
  const account = data.account || {};
  const analytics = data.analytics || {};
  setKpi('equity', usd(account.equity_usdt), account.equity_usdt, 'equity');
  setKpi('available', usd(account.available_balance_usdt), account.available_balance_usdt, 'available');
  setKpi('realized', usd(account.realized_pnl_usdt), account.realized_pnl_usdt, 'realized');
  setKpi('today', usd(account.daily_pnl_usdt ?? account.realized_daily_usdt), account.daily_pnl_usdt, 'today');
  setKpi('unrealized', usd(account.unrealized_pnl_usdt), account.unrealized_pnl_usdt, 'unrealized');
  setKpi('positions', `${account.open_position_count ?? 0} / ${data.runtime?.max_open_positions ?? 10}`, account.open_position_count, 'positions');
  setKpi('winrate', analytics.win_rate_pct === null || analytics.win_rate_pct === undefined ? '—' : `${num(analytics.win_rate_pct, 1)}%`, analytics.win_rate_pct, 'winrate');
  setKpi('return', pct(account.total_return_pct), account.total_return_pct, 'return');

  const deltaText = (value, suffix = '') => (Number(value) > 0 ? `▲ +${num(Math.abs(value))}${suffix}` : Number(value) < 0 ? `▼ -${num(Math.abs(value))}${suffix}` : 'flat');
  $('[data-delta="equity"]').textContent = `from ${usd(account.initial_capital_usdt, 0)} initial`;
  $('[data-delta="realized"]').textContent = deltaText(account.realized_pnl_usdt, ' USDT');
  $('[data-delta="today"]').textContent = deltaText(account.daily_pnl_usdt, ' USDT');
  $('[data-delta="positions"]').textContent = `${usd(account.deployed_capital_usdt)} deployed`;
  $('[data-delta="winrate"]').textContent = `${analytics.winning_trades ?? 0} wins · ${analytics.losing_trades ?? 0} losses`;
  $('[data-delta="return"]').textContent = `max DD ${num(account.maximum_drawdown_pct, 2)}%`;

  $('#initialCapital').textContent = usd(account.initial_capital_usdt);
  $('#reservedCapital').textContent = usd(account.reserved_capital_usdt);
  $('#deployedCapital').textContent = usd(account.deployed_capital_usdt);
  $('#drawdown').textContent = `${num(account.maximum_drawdown_pct, 2)}%`;
  $('#feesTotal').textContent = usd(analytics.fees_usdt ?? account.fees_usdt, 4);
  $('#slippageTotal').textContent = usd(analytics.slippage_usdt ?? account.slippage_usdt, 4);
  $('#closedTrades').textContent = analytics.closed_trades ?? 0;
  $('#winLoss').textContent = `${analytics.winning_trades ?? 0} / ${analytics.losing_trades ?? 0}`;

  const dailyLimit = data.runtime?.operational_daily_loss_usdt ?? 5;
  const hardLimit = data.runtime?.hard_daily_loss_usdt ?? 10;
  $('#riskStrip').innerHTML = `
    <span class="mini-pill">Risk / trade <b>${usd(data.runtime?.max_risk_per_trade_usdt, 2)}</b></span>
    <span class="mini-pill">Standard size <b>${usd(data.runtime?.standard_position_usdt, 2)}</b></span>
    <span class="mini-pill">Operational limit <b>${usd(dailyLimit, 2)}</b></span>
    <span class="mini-pill">Hard limit <b>${usd(hardLimit, 2)}</b></span>
    <span class="mini-pill">Score eligibility <b>${data.runtime?.score_threshold ?? 70}/100</b></span>
    <span class="mini-pill">Averaging down <b>DISABLED</b></span>`;

  const health = data.health || {};
  const rows = [
    ['Commander', health.commander],
    ['Shared engine', health.engine],
    ['Database', health.database?.status],
    ['Market data', health.market_data?.status],
    ['DexScreener', health.dexscreener?.status],
    ['Pump.fun', health.pumpfun?.status],
    ['Jupiter', health.jupiter?.status],
    ['Paper lock', data.runtime?.paper_lock ? 'OK' : 'BAD'],
  ];
  $('#healthStatus').textContent = data.runtime?.paper_lock ? 'PAPER · LOCKED' : 'CHECK SAFETY';
  $('#healthList').innerHTML = rows.map(([name, value]) => {
    const text = String(value ?? 'UNKNOWN').toUpperCase();
    const tone = ['OK', 'LOCKED'].includes(text) ? 'ok' : ['BAD', 'MISSING', 'DEGRADED'].includes(text) ? 'bad' : 'warn';
    return `<div class="health-row"><span class="name">${esc(name)}</span><span class="state"><i class="dot ${tone}"></i>${esc(text)}</span></div>`;
  }).join('');

  const messages = data.workflow_messages || [];
  const cycle = data.cycles?.[0] || {};
  const activeCycle = messages.reduce((max, message) => Math.max(max, Number(message.cycle) || 0), 0);
  const completedCycle = Number(cycle.cycle || 0);
  const serverTime = Date.parse(data.server_time || new Date().toISOString());

  if (activeCycle > completedCycle) {
    const live = messages.filter((message) => Number(message.cycle) === activeCycle);
    const first = live.reduce((min, message) => (!min || message.ts < min ? message.ts : min), '');
    const last = live.reduce((max, message) => (!max || message.ts > max ? message.ts : max), '');
    const recent = live.find((message) => message.ts === last) || live[live.length - 1] || {};
    const lastAge = last ? (serverTime - Date.parse(last)) / 1000 : null;

    const analystForwarded = live.filter((message) => messageDecision(message) === 'ANALYST_VERDICTS_FORWARDED');
    const analystRejects = analystForwarded.length
      ? analystForwarded.reduce((sum, message) => sum + Number(messageFindings(message).verdicts?.REJECT || 0), 0)
      : live.filter((message) => messageDecision(message) === 'ANALYST_REJECTED').length;
    const watchlist = analystForwarded.length
      ? analystForwarded.reduce((sum, message) => sum + Number(messageFindings(message).verdicts?.WATCH || 0), 0)
      : live.filter((message) => messageDecision(message) === 'WATCH').length;
    const screened = analystForwarded.length
      ? analystForwarded.reduce((sum, message) => sum + Number(messageMarket(message).candidates_scored || 0), 0)
      : live.filter((message) => messageDecision(message) === 'DISCOVERED').length;

    const riskForwarded = live.filter((message) => messageDecision(message) === 'RISK_DECISIONS_FORWARDED');
    const riskApproved = riskForwarded.length
      ? riskForwarded.reduce((sum, message) => sum + Number(messageFindings(message).decisions?.APPROVE || 0), 0)
      : live.filter((message) => messageDecision(message) === 'RISK_APPROVED').length;
    const riskRejected = riskForwarded.length
      ? riskForwarded.reduce((sum, message) => sum + Number(messageFindings(message).decisions?.REJECT || 0), 0)
      : live.filter((message) => messageDecision(message) === 'RISK_REJECTED').length;
    const entries = live.reduce((sum, message) => (
      messageDecision(message) === 'EXECUTIONS_REPORTED'
        ? sum + Number(messageFindings(message).opened || 0)
        : sum
    ), 0);

    let liveDecision = 'LIVE · bots working';
    if (entries > 0) liveDecision = `${entries} PAPER ENTRY · Risk approved`;
    else if (riskApproved > 0) liveDecision = 'LIVE · approved, awaiting Trader';
    else if (live.some((message) => messageDecision(message) === 'ROUTE_TO_RISK_MANAGER')) liveDecision = 'LIVE · Risk reviewing';
    else if (live.some((message) => messageDecision(message) === 'ROUTE_TO_ANALYST')) liveDecision = 'LIVE · Analyst reviewing';
    else if (live.some((message) => messageDecision(message) === 'INSTRUCT_SCANNER')) liveDecision = 'LIVE · Scanner instructed';
    if (lastAge !== null && lastAge > 600) liveDecision = 'LIVE · awaiting next bot message';

    const liveItems = [
      ['Cycle decision', liveDecision],
      ['Started', shortDate(first)],
      ['Elapsed', first ? ageLabel((serverTime - Date.parse(first)) / 1000) : '—'],
      ['Bot messages', live.length],
      ['Screened in', screened || '—'],
      ['Analyst rejects', analystRejects],
      ['Watchlist', watchlist],
      ['Risk rejects', riskRejected],
      ['Risk approved', riskApproved],
      ['Paper entries', entries],
      ['Last bot event', recent ? `${shortTime(recent.ts)} ${messageAgent(recent)} · ${messageDecision(recent)}` : '—'],
      ['Last completed', completedCycle ? `#${completedCycle}` : '—'],
    ];
    $('#cycleTag').textContent = `cycle #${activeCycle} · LIVE`;
    $('#cycleStrip').innerHTML = liveItems.map(([label, value]) => `<div class="cycle-stat"><span>${esc(label)}</span><b>${esc(value)}</b></div>`).join('');
  } else {
    const summary = typeof cycle.summary === 'string' ? JSON.parse(cycle.summary || '{}') : (cycle.summary || cycle);
    $('#cycleTag').textContent = cycle.cycle ? `cycle #${cycle.cycle}` : 'no cycles';
    const opened = Number(summary.entries_opened ?? 0);
    const qualified = Number(summary.qualified_signals ?? 0);
    const approved = Number((summary.risk_decisions || {}).APPROVE ?? 0);
    let cycleDecision = 'NO TRADE · all bots rejected';
    if (opened > 0) cycleDecision = `${opened} PAPER ENTRY · Risk approved`;
    else if (qualified > 0 && approved > 0) cycleDecision = 'NO TRADE · approved signal was stale';
    else if (qualified > 0) cycleDecision = 'NO TRADE · awaiting Risk decision';
    const cycleItems = [
      ['Cycle decision', cycleDecision],
      ['Started', shortDate(cycle.started_at)],
      ['Duration', `${num((cycle.duration_ms || 0) / 1000, 1)}s`],
      ['Discovery records', summary.discovery_records ?? '—'],
      ['Tokens seen', summary.tokens_seen ?? '—'],
      ['Screened in', summary.screened_in ?? '—'],
      ['Qualified signals', summary.qualified_signals ?? '—'],
      ['Watchlist', summary.watchlist_size ?? '—'],
      ['Errors', Array.isArray(summary.errors) ? summary.errors.length : (summary.errors ?? 0)],
    ];
    $('#cycleStrip').innerHTML = cycleItems.map(([label, value]) => `<div class="cycle-stat"><span>${esc(label)}</span><b>${esc(value)}</b></div>`).join('');
  }
}

const EDGE_POINTS = {
  COMMANDER: [500, 280],
  SCANNER: [200, 123],
  ANALYST: [800, 123],
  RISK_MANAGER: [200, 437],
  TRADER: [800, 437],
};

function renderCommandCentre(data) {
  const agents = data.agents || [];
  const messages = data.workflow_messages || [];
  const serverNow = Date.parse(data.server_time || new Date().toISOString());
  const latestCycle = messages.reduce((max, m) => Math.max(max, Number(m.cycle) || 0), 0);

  agents.forEach((agent) => {
    const node = $(`.agent-node[data-agent="${agent.key}"]`);
    if (!node) return;
    node.dataset.status = agent.status;
    node.querySelector('.agent-status').textContent = agent.status;
  });

  const active = agents.find((a) => ['WORKING', 'ANALYZING', 'APPROVING', 'EXECUTING'].includes(a.status));
  $('#currentAgent').textContent = active ? active.short : (agents.some((a) => a.status === 'ERROR') ? 'Error state' : 'Idle');
  $('#currentTask').textContent = active ? `${agentTokenLabel(active)} · ${active.task}` : 'No active task in the shared workflow';

  $('#agentCards').innerHTML = agents.map((agent) => `
    <div class="agent-card">
      <div class="agent-card-top"><b>${esc(agent.short)}</b><span class="status-chip">${esc(agent.status)}</span></div>
      <p><b>Task:</b> ${esc(agent.task)}</p>
      <p><b>Token:</b> ${esc(agent.token)} · <b>Last:</b> ${esc(agent.last_message)}</p>
      <p>${shortTime(agent.last_activity)} UTC · ${ageLabel(agent.last_activity_age_seconds)} ago · cycle ${esc(agent.cycle ?? '—')}</p>
    </div>`).join('');

  const pairs = [
    ['COMMANDER', 'SCANNER'], ['COMMANDER', 'ANALYST'],
    ['COMMANDER', 'RISK_MANAGER'], ['COMMANDER', 'TRADER'],
  ];
  const recent = messages.filter((m) => {
    const ts = Date.parse(m.ts || '');
    return Number.isFinite(ts) && serverNow - ts < 30000;
  });
  const svg = pairs.map(([from, to]) => {
    const [x1, y1] = EDGE_POINTS[from];
    const [x2, y2] = EDGE_POINTS[to];
    const flows = recent.filter((m) => m.sender === to && m.recipient === from);
    const reverse = recent.filter((m) => m.sender === from && m.recipient === to);
    const chosen = flows[0] || reverse[0];
    const [fx, fy, tx, ty] = reverse[0] && !flows[0] ? [x1, y1, x2, y2] : [x2, y2, x1, y1];
    return `<line class="edge-line" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" />
      <line class="edge-flow ${chosen ? 'live' : ''}" x1="${fx}" y1="${fy}" x2="${tx}" y2="${ty}" />`;
  }).join('');
  $('#edges').innerHTML = svg;

  const workflow = data.runtime?.workflow || [];
  $('#workflowTrack').innerHTML = workflow.map((step) => {
    const [from, to] = step.split('->');
    const done = messages.some((m) => Number(m.cycle) === latestCycle && m.sender === from && m.recipient === to);
    return `<span class="step ${done ? 'done' : ''}">${esc(step.replace('->', ' → '))}</span>`;
  }).join('');

  $('#messageCount').textContent = `${messages.length} messages`;
  $('#messageFeed').innerHTML = messages.slice(-60).reverse().map((m) => `
    <div class="feed-item">
      <time>${shortTime(m.ts)}</time>
      <div><div class="route">${esc(m.sender)} → ${esc(m.recipient)}</div><div class="summary">${esc(m.summary)}</div></div>
      <span class="badge">${esc(m.message_type)}</span>
    </div>`).join('') || '<div class="empty-state">No Commander messages yet.</div>';

  const legend = ['IDLE', 'WORKING', 'ANALYZING', 'APPROVING', 'EXECUTING', 'COMPLETED', 'ERROR'];
  $('#sceneLegend').innerHTML = legend.map((status) => `<span class="legend-item"><i class="dot ${status === 'ERROR' ? 'bad' : 'ok'}"></i>${status}</span>`).join('')
    + '<span class="legend-item"><i class="dot warn"></i>Live edges = real messages in last 30s</span>';

  const execution = messages.filter((m) => m.sender === 'TRADER' && m.message_type === 'RESPONSE' && String(m.summary || '').includes('EXECUTIONS_REPORTED')).slice(-1)[0];
  if (execution && Date.now() - Date.parse(data.server_time) < 5000 && !state.executionFlash) {
    state.executionFlash = true;
    $('#scene').animate(
      [{ filter: 'brightness(1)' }, { filter: 'brightness(1.5)' }, { filter: 'brightness(1)' }],
      { duration: 1200, easing: 'ease-out' },
    );
    setTimeout(() => { state.executionFlash = false; }, 2000);
  }
}

function agentTokenLabel(agent) {
  return agent.token && agent.token !== '—' ? `$${agent.token}` : 'no token';
}

function opportunityRows(data) {
  const opportunities = (data.opportunities || []).map((o) => ({
    symbol: o.symbol,
    mint: o.mint,
    price: o.payload?.market_data?.price_usd,
    liquidity: o.payload?.market_data?.liquidity_usd,
    volume: o.payload?.market_data?.volume_m5_usd,
    change: o.payload?.market_data?.change_m5_pct,
    age: o.payload?.market_data?.age_seconds,
    score: o.payload?.entry_score ?? o.payload?.screen?.metrics?.score,
    risk: o.payload?.risk_decision || o.payload?.status || (o.payload?.qualified_paper_signal ? 'APPROVED' : '—'),
    status: o.display_status,
    rawStatus: o.status,
    updated: o.updated_at,
  }));
  const seen = new Set(opportunities.map((o) => o.mint));
  const signals = (data.signals || []).filter((s) => !seen.has(s.mint)).map((s) => ({
    symbol: s.symbol,
    mint: s.mint,
    price: s.payload?.snapshot?.price_usd,
    liquidity: s.payload?.snapshot?.liquidity_usd,
    volume: s.payload?.snapshot?.volume_m5_usd,
    change: s.payload?.snapshot?.change_m5_pct,
    age: s.payload?.snapshot?.age_seconds,
    score: s.payload?.score,
    risk: s.payload?.risk?.verdict || '—',
    status: String(s.payload?.status || s.status || 'DISCOVERED').replace('_', ' '),
    rawStatus: s.status,
    updated: s.updated_at,
  }));
  return [...opportunities, ...signals].sort((a, b) => String(b.updated || '').localeCompare(String(a.updated || '')));
}

function renderOpportunities() {
  const data = state.data;
  if (!data) return;
  const query = ($('#oppSearch').value || '').toLowerCase().trim();
  const status = $('#oppStatus').value;
  const rows = opportunityRows(data);
  const statuses = [...new Set(rows.map((r) => r.status))].sort();
  const select = $('#oppStatus');
  const current = select.value;
  select.innerHTML = '<option value="">All statuses</option>' + statuses.map((s) => `<option value="${esc(s)}">${esc(s)}</option>`).join('');
  select.value = statuses.includes(current) ? current : '';
  const filtered = rows.filter((r) => {
    const matchStatus = !select.value || r.status === select.value;
    const haystack = `${r.symbol || ''} ${r.mint || ''}`.toLowerCase();
    return matchStatus && (!query || haystack.includes(query));
  });
  $('#opportunityTable tbody').innerHTML = filtered.map((r) => `
    <tr>
      <td><div class="token-cell"><b>${esc(r.symbol || '—')}</b><code title="${esc(r.mint)}">${esc(r.mint || '')}</code></div></td>
      <td>${r.price ? `$${Number(r.price).toPrecision(5)}` : '—'}</td>
      <td>${r.liquidity ? usd(r.liquidity, 0) : '—'}</td>
      <td>${r.volume ? usd(r.volume, 0) : '—'}</td>
      <td class="${signClass(r.change)}">${pct(r.change, 2)}</td>
      <td>${ageLabel(r.age)}</td>
      <td>${r.score ?? '—'}</td>
      <td>${esc(r.risk)}</td>
      <td><span class="status-cell">${esc(r.status)}</span></td>
      <td>${shortTime(r.updated)}</td>
    </tr>`).join('');
  $('#oppEmpty').hidden = filtered.length > 0;
}

function renderPositions(data) {
  const rows = data.positions || [];
  $('#positionTable tbody').innerHTML = rows.map((p) => {
    const pnl = Number(p.unrealized_net_usdt || 0);
    const change = p.entry_price ? ((Number(p.current_price_usd || p.entry_price) / Number(p.entry_price) - 1) * 100) : 0;
    return `
      <tr>
        <td><div class="token-cell"><b>${esc(p.symbol || '—')}</b><code>${esc(p.mint || '')}</code></div></td>
        <td>$${Number(p.entry_price || 0).toPrecision(5)}</td>
        <td>${p.current_price_usd ? `$${Number(p.current_price_usd).toPrecision(5)}` : '—'}</td>
        <td>${usd(p.notional_usdt)}</td>
        <td>${usd(p.current_value_usd)}</td>
        <td class="${signClass(pnl)}">${usd(pnl)} <small>${pct(change, 2)}</small></td>
        <td>${Number(p.stop_price || 0).toPrecision(4)} / ${Number(p.target_price || 0).toPrecision(4)}</td>
        <td>${shortDate(p.entry_time)}</td>
        <td><span class="status-cell">${esc(p.status)}${p.data_stale ? ' · STALE' : ''}</span></td>
      </tr>`;
  }).join('');
  $('#positionEmpty').hidden = rows.length > 0;
}

function renderTrades(data) {
  const rows = (data.trades || []).slice().sort((a, b) => String(b.exit_time || b.entry_time).localeCompare(String(a.exit_time || a.entry_time)));
  $('#tradeTable tbody').innerHTML = rows.map((t) => {
    const pnl = Number(t.net_pnl_usdt || 0);
    const ret = Number(t.position_size_usdt) ? (pnl / Number(t.position_size_usdt)) * 100 : 0;
    return `
      <tr data-trade="${esc(t.trade_id)}">
        <td><code>${esc(t.trade_id)}</code></td>
        <td><div class="token-cell"><b>${esc(t.symbol || '—')}</b><code>${esc(t.mint || '')}</code></div></td>
        <td>${Number(t.entry_price || 0).toPrecision(4)} → ${Number(t.exit_price || 0).toPrecision(4)}</td>
        <td>${usd(t.position_size_usdt)}</td>
        <td>${usd(t.gross_pnl_usdt)}</td>
        <td>${usd(t.fees_usdt, 4)}</td>
        <td>${usd(t.slippage_usdt, 4)}</td>
        <td class="${signClass(pnl)}">${usd(pnl)} <small>${pct(ret, 2)}</small></td>
        <td>${esc(t.exit_type || t.status)}</td>
        <td>${shortDate(t.exit_time || t.entry_time)}</td>
      </tr>`;
  }).join('');
  $('#tradeEmpty').hidden = rows.length > 0;
}

function chartDefs() {
  return `<defs>
    <linearGradient id="lineGradient" x1="0" y1="0" x2="1" y2="0"><stop offset="0%" stop-color="#a855f7"/><stop offset="100%" stop-color="#22d3ee"/></linearGradient>
    <linearGradient id="areaGradient" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#a855f7" stop-opacity=".34"/><stop offset="100%" stop-color="#a855f7" stop-opacity="0"/></linearGradient>
  </defs>`;
}

function lineChart(points, valueFormat) {
  if (!points || points.length < 2) return '<div class="chart-empty">No historical data in the shared ledger yet.</div>';
  const w = 720, h = 180, pad = 24;
  const values = points.map((p) => Number(p.v) || 0);
  const min = Math.min(...values), max = Math.max(...values);
  const span = max - min || 1;
  const coords = points.map((p, i) => {
    const x = pad + (i / (points.length - 1 || 1)) * (w - pad * 2);
    const y = h - pad - ((Number(p.v) - min) / span) * (h - pad * 2);
    return [x, y];
  });
  const path = coords.map(([x, y], i) => `${i ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`).join(' ');
  const area = `${path} L${coords[coords.length - 1][0].toFixed(1)},${h - pad} L${coords[0][0].toFixed(1)},${h - pad} Z`;
  return `<svg class="chart-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">
    ${chartDefs()}
    <line class="axis-line" x1="${pad}" y1="${h - pad}" x2="${w - pad}" y2="${h - pad}" />
    <path class="chart-area" d="${area}" />
    <path class="chart-path" d="${path}" />
    <text class="chart-label" x="${pad}" y="${h - 6}">${esc(valueFormat(points[0].v))}</text>
    <text class="chart-label" x="${pad}" y="14">${esc(valueFormat(max))}</text>
    <text class="chart-label" x="${w - pad}" y="${h - 6}" text-anchor="end">${esc(String(points[points.length - 1].t).slice(5, 16))}</text>
  </svg>`;
}

function barChart(points, diverging = false) {
  if (!points || !points.length) return '<div class="chart-empty">No closed trades yet.</div>';
  const w = 720, h = 180, pad = 24;
  const values = points.map((p) => Number(p.v) || 0);
  const max = Math.max(...values.map(Math.abs), diverging ? Math.max(...values.map(Math.abs)) : 1) || 1;
  const zero = diverging ? h / 2 : h - pad;
  const barW = Math.max(2, (w - pad * 2) / points.length * 0.72);
  const bars = points.map((p, i) => {
    const value = Number(p.v) || 0;
    const x = pad + (i / points.length) * (w - pad * 2);
    const height = Math.max(1, (Math.abs(value) / max) * (h / 2 - pad));
    const y = diverging ? (value >= 0 ? zero - height : zero) : zero - height;
    return `<rect class="${value >= 0 ? 'bar-pos' : 'bar-neg'}" x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${height.toFixed(1)}" rx="2"><title>${esc(p.t)}: ${esc(p.v)}</title></rect>`;
  }).join('');
  return `<svg class="chart-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">
    <line class="axis-line" x1="${pad}" y1="${zero}" x2="${w - pad}" y2="${zero}" />${bars}
    <text class="chart-label" x="${pad}" y="${diverging ? 13 : h - 5}">${esc(String(points[0].t).slice(5, 16))}</text>
    <text class="chart-label" x="${w - pad}" y="${diverging ? 13 : h - 5}" text-anchor="end">${esc(String(points[points.length - 1].t).slice(5, 16))}</text>
  </svg>`;
}

function renderAnalytics(data) {
  const series = data.series || {};
  const analytics = data.analytics || {};
  const winLoss = series.win_loss || { wins: 0, losses: 0 };
  const cards = [
    ['Account equity curve', usd(data.account?.equity_usdt), lineChart(series.equity_curve, (v) => usd(v, 0))],
    ['Cumulative realized P/L', usd(analytics.realized_net_profit_usdt), lineChart(series.cumulative_realized_pnl, (v) => usd(v, 2))],
    ['Daily realized P/L', `${(series.daily_pnl || []).length} trading days`, barChart(series.daily_pnl, true)],
    ['Winning vs losing trades', `${winLoss.wins} wins · ${winLoss.losses} losses`, (winLoss.wins || winLoss.losses)
      ? barChart([{ t: 'Wins', v: winLoss.wins }, { t: 'Losses', v: -winLoss.losses }], true)
      : '<div class="chart-empty">No closed trades yet.</div>'],
    ['Profit per trade', `${(series.profit_per_trade || []).length} closed trades`, barChart(series.profit_per_trade, true)],
    ['Trade frequency', `${analytics.trades_per_day ?? 0} per day`, barChart(series.trade_frequency)],
    ['Open positions over time', `${data.account?.open_position_count ?? 0} open now`, lineChart(series.open_positions_over_time, (v) => `${v} pos`)],
    ['Agent activity & response time', 'Messages and mean instruction-to-response seconds', barChart(
      (series.agent_activity || []).map((a) => ({ t: a.agent, v: a.avg_response_seconds ?? a.messages })),
    )],
  ];
  $('#chartGrid').innerHTML = cards.map(([title, note, chart]) => `
    <article class="panel glass chart-card"><h3>${esc(title)}</h3><p class="chart-note">${esc(note)}</p>${chart}</article>
  `).join('');
}

function renderActivity(data) {
  const type = $('#logType').value;
  const query = ($('#logSearch').value || '').toLowerCase().trim();
  const events = [];
  (data.workflow_messages || []).forEach((m) => events.push({
    ts: m.ts, source: `${m.sender}→${m.recipient}`, text: `${m.message_type} · ${m.summary} · cycle ${m.cycle}`, kind: 'message',
  }));
  (data.decisions || []).forEach((d) => events.push({
    ts: d.created_at, source: d.stage, text: `${d.verdict} · ${JSON.stringify(d.payload || {}).slice(0, 160)}`, kind: 'decision',
  }));
  (data.engine_events || []).forEach((e) => events.push({
    ts: e.ts, source: e.component, text: `${e.event} · ${e.message}`, kind: 'engine',
  }));
  (data.logs || []).forEach((l) => events.push({
    ts: l.ts, source: l.level, text: l.message, kind: 'log',
  }));
  events.sort((a, b) => String(b.ts || '').localeCompare(String(a.ts || '')));
  const filtered = events.filter((e) => (type === 'all' || e.kind === type) && (!query || `${e.source} ${e.text}`.toLowerCase().includes(query))).slice(0, 500);
  $('#logList').innerHTML = filtered.map((e) => `
    <div class="log-row"><time>${shortTime(e.ts)}</time><span class="source">${esc(e.source)}</span><span class="text">${esc(e.text)}</span></div>
  `).join('') || '<div class="empty-state">No matching activity.</div>';
}

const SETTING_INPUTS = ['#startingCapital', '#scanInterval', '#scoreThreshold', '#standardPosition', '#maxDeployed', '#reserve'];

function setStatus(selector, message, tone = '') {
  const el = $(selector);
  if (!el) return;
  el.textContent = message || '';
  el.className = `status-note${tone ? ` ${tone}` : ''}`;
}

function setupControls() {
  SETTING_INPUTS.forEach((selector) => {
    $(selector)?.addEventListener('input', () => { state.settingsDirty = true; });
  });
  $('#capitalConfirm')?.addEventListener('change', () => { state.settingsDirty = true; });
  $('#saveSettings')?.addEventListener('click', saveBackendSettings);
  $('#stopPositions')?.addEventListener('click', stopAllPositions);
}

async function saveBackendSettings() {
  if (state.settingsBusy) return;
  const fields = {
    starting_capital_usdt: $('#startingCapital'),
    scan_interval_seconds: $('#scanInterval'),
    score_threshold: $('#scoreThreshold'),
    standard_position_usdt: $('#standardPosition'),
    max_deployed_usdt: $('#maxDeployed'),
    reserve_usdt: $('#reserve'),
  };
  const payload = {};
  for (const [key, element] of Object.entries(fields)) {
    const value = Number(element?.value);
    if (!Number.isFinite(value)) {
      setStatus('#settingsStatus', `${key.replaceAll('_', ' ')} must be a number.`, 'bad');
      return;
    }
    payload[key] = value;
  }
  const current = Number(state.data?.account?.initial_capital_usdt ?? 100);
  if (Math.abs(payload.starting_capital_usdt - current) > 1e-6 && !$('#capitalConfirm')?.checked) {
    setStatus('#settingsStatus', 'Tick the starting-capital confirmation before rebasing it.', 'bad');
    return;
  }

  const button = $('#saveSettings');
  state.settingsBusy = true;
  if (button) button.disabled = true;
  setStatus('#settingsStatus', 'Saving to the shared backend…');
  try {
    const response = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (!response.ok || !result.ok) throw new Error(result.reason || `HTTP ${response.status}`);
    state.settingsDirty = false;
    if ($('#capitalConfirm')) $('#capitalConfirm').checked = false;
    setStatus('#settingsStatus', 'Saved. The desk and every cycle now use these values.', 'ok');
    applySnapshot(await fetchSnapshot());
  } catch (error) {
    setStatus('#settingsStatus', error.message || 'Save failed.', 'bad');
  } finally {
    state.settingsBusy = false;
    if (button) button.disabled = false;
  }
}

async function stopAllPositions() {
  if (state.stopBusy) return;
  const open = (state.data?.positions || []).filter((p) => p.status === 'OPEN');
  if (!open.length) {
    setStatus('#stopStatus', 'No open paper positions to stop.', 'ok');
    return;
  }
  if (!window.confirm(`Stop and close all ${open.length} open paper position(s)?`)) return;

  const button = $('#stopPositions');
  state.stopBusy = true;
  if (button) button.disabled = true;
  setStatus('#stopStatus', 'Closing open paper positions through the shared engine…');
  try {
    const response = await fetch('/api/positions/stop-all', { method: 'POST' });
    const result = await response.json();
    if (!response.ok && !result.results) throw new Error(result.reason || `HTTP ${response.status}`);
    if (result.ok) {
      setStatus('#stopStatus', `Closed ${result.closed}/${result.requested} paper position(s).`, 'ok');
    } else {
      const firstFailure = (result.results || []).find((item) => !item.ok);
      setStatus('#stopStatus', `Closed ${result.closed}/${result.requested}; ${firstFailure?.reason || 'some positions need fresh prices'}.`, 'bad');
    }
    applySnapshot(await fetchSnapshot());
  } catch (error) {
    setStatus('#stopStatus', error.message || 'Stop-all failed.', 'bad');
  } finally {
    state.stopBusy = false;
    if (button) button.disabled = false;
  }
}

function renderSettings(data) {
  const runtime = data.runtime || {};
  if (!state.settingsDirty) {
    const values = {
      '#startingCapital': data.account?.initial_capital_usdt ?? runtime.virtual_capital_usdt ?? 100,
      '#scanInterval': runtime.scan_interval_seconds ?? 60,
      '#scoreThreshold': runtime.score_threshold ?? 70,
      '#standardPosition': runtime.standard_position_usdt ?? 5,
      '#maxDeployed': runtime.max_deployed_usdt ?? 50,
      '#reserve': runtime.reserve_usdt ?? 50,
    };
    Object.entries(values).forEach(([selector, value]) => {
      const element = $(selector);
      if (element) element.value = value;
    });
  }
  const items = [
    ['Chain', 'Solana'],
    ['Mode', String(runtime.mode || 'PAPER')],
    ['Live trading', String(runtime.live_trading || 'LOCKED')],
    ['Scan interval', `${runtime.scan_interval_seconds ?? 60}s`],
    ['Score eligibility', `${runtime.score_threshold ?? 70}/100`],
    ['Standard position', usd(runtime.standard_position_usdt)],
    ['Max deployed', usd(runtime.max_deployed_usdt)],
    ['Reserve', usd(runtime.reserve_usdt)],
  ];
  $('#settingsGrid').innerHTML = items.map(([label, value]) => `<div><span>${esc(label)}</span><b>${esc(value)}</b></div>`).join('');
}

function beep(win) {
  if (!state.sound) return;
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = 'sine';
    osc.frequency.setValueAtTime(win ? 880 : 320, ctx.currentTime);
    osc.frequency.exponentialRampToValueAtTime(win ? 1320 : 180, ctx.currentTime + 0.18);
    gain.gain.setValueAtTime(0.0001, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.12, ctx.currentTime + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.3);
    osc.connect(gain).connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.32);
    setTimeout(() => ctx.close(), 500);
  } catch (_) { /* audio is optional */ }
}

function showTradeToast(trade) {
  const pnl = Number(trade.net_pnl_usdt || 0);
  const win = pnl > 0;
  const ret = Number(trade.position_size_usdt) ? (pnl / Number(trade.position_size_usdt)) * 100 : 0;
  const toast = document.createElement('div');
  toast.className = `toast ${win ? 'win' : 'loss'}`;
  toast.innerHTML = `
    <button class="toast-close" type="button" aria-label="Dismiss notification">×</button>
    <div class="title">${win ? '✓ TRADE CLOSED — PROFIT' : '✕ TRADE CLOSED — LOSS'}</div>
    <div class="body">Token: <b>$${esc(trade.symbol || trade.mint || '—')}</b> · Net ${win ? 'profit' : 'loss'}: <b>${usd(pnl)}</b></div>
    <div class="meta">${pct(ret, 2)} · ${esc(trade.exit_type || trade.status)} · ${esc(trade.trade_id)} · click for history</div>`;
  const dismiss = (event) => {
    if (event) event.stopPropagation();
    toast.classList.add('leaving');
    setTimeout(() => toast.remove(), 400);
  };
  toast.querySelector('.toast-close').addEventListener('click', dismiss);
  toast.addEventListener('click', () => {
    $$('.nav-item').forEach((item) => item.classList.toggle('active', item.getAttribute('href') === '#history'));
    $$('.section').forEach((section) => section.classList.toggle('active-section', section.id === 'history'));
    const row = $(`[data-trade="${trade.trade_id}"]`);
    if (row) row.scrollIntoView({ behavior: 'smooth', block: 'center' });
    dismiss();
  });
  $('#toastStack').prepend(toast);
  beep(win);
  setTimeout(() => {
    toast.classList.add('leaving');
    setTimeout(() => toast.remove(), 400);
  }, 8500);
}

function applySnapshot(data, initial = false) {
  if (!data || data.error) {
    $('#errorBanner').hidden = false;
    $('#errorBanner').textContent = data?.error ? `Backend error: ${data.error}` : 'No snapshot received.';
    return;
  }
  $('#errorBanner').hidden = true;
  state.data = data;
  document.body.classList.add('ready');
  $('#boot').classList.add('hidden');
  setConnection('online', 'LIVE');

  const closedTrades = (data.trades || []).filter((t) => t.status === 'CLOSED' && t.exit_time);
  if (!state.seeded) {
    closedTrades.forEach((t) => state.seenTrades.add(t.trade_id));
    state.seeded = true;
  } else {
    closedTrades.forEach((t) => {
      if (!state.seenTrades.has(t.trade_id)) {
        state.seenTrades.add(t.trade_id);
        showTradeToast(t);
      }
    });
  }

  renderRuntime(data);
  renderOverview(data);
  renderCommandCentre(data);
  renderOpportunities();
  renderPositions(data);
  renderTrades(data);
  renderAnalytics(data);
  renderActivity(data);
  renderSettings(data);
}

async function fetchSnapshot() {
  const response = await fetch('/api/snapshot', { cache: 'no-store' });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

async function boot() {
  setupNav();
  setupPreferences();
  setupControls();
  setConnection('connecting', 'CONNECTING');
  try {
    applySnapshot(await fetchSnapshot(), true);
  } catch (error) {
    $('#boot').querySelector('p').textContent = `Waiting for backend: ${error.message}`;
  }

  const source = new EventSource('/api/stream');
  source.addEventListener('open', () => setConnection('online', 'LIVE'));
  source.addEventListener('snapshot', (event) => {
    try { applySnapshot(JSON.parse(event.data)); } catch (_) { setConnection('offline', 'BAD DATA'); }
  });
  source.addEventListener('error', (event) => {
    if (event.data) {
      try {
        const payload = JSON.parse(event.data);
        $('#errorBanner').hidden = false;
        $('#errorBanner').textContent = `Stream error: ${payload.error}`;
      } catch (_) { /* browser will reconnect */ }
    }
    setConnection('offline', 'RECONNECTING');
  });
}

boot();
