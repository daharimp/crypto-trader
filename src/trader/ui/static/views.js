/* Trader Desk account views (ADR-037): Overview, Positions, Trades and AI for the leverage
   paper accounts (main and degen, ADR-038; spot-perps, ADR-044) and the spot account. The
   top-10 account was retired (ADR-063). Read-only: every request is a GET to /api. */
(() => {
  'use strict';
  const { $, el, svg, usd, signed, pct, arrow, tone, digits, span, when, stat, meter, get, openSheet } = Desk;
  const D = { status: null, watch: [], quotes: {}, paper: null, degen: null, spotperps: null, errors: {} };
  const SIGNALS = { tsmom_30d: '1-month trend', sma_stance_20_50: 'moving-average trend', consensus_sma_tsmom: 'both trend rules agree' };
  const NEAR = 15; // Reason: display only; a position inside 15% of liquidation is drawn amber.
  let account = 'perps';
  const num = (x) => (x == null || x === '' || Number.isNaN(Number(x)) ? null : Number(x));
  // Reason: the watchlist covers the chart coins; the ten-coin account's other coins come from
  // /api/top10-prices (ADR-055).
  const priceOf = (instrument) => { const c = String(instrument).split(/[-/]/)[0]; return D.watch.find((w) => w.market === c)?.price ?? D.quotes[c] ?? null; };
  const card = (...kids) => { const c = el('section', 'card'); c.append(...kids); return c; };
  const heading = (text, right) => { const r = el('div', 'row'); r.append(el('h2', 'label', text)); if (right) r.append(right); return r; };

  // ---- one shape for both accounts ----
  // Reason: the degen account (ADR-038) has the same shape as the main leverage account.
  const PERPS = {
    perps: { key: 'paper', name: 'leverage paper account', service: 'perps' },
    degen: { key: 'degen', name: 'degen paper account', service: 'perps-degen' },
    spotperps: { key: 'spotperps', name: 'spot-perps paper account', service: 'perps-spot-perps' },
  };
  function settingsRows(st) {
    if (!st) return [];
    const off = (v, f) => (v == null ? 'off' : f(v));
    // Reason: with a size range (ADR-054) collateral_pct is the largest size, so show both ends.
    const coll = st.min_collateral_pct == null ? `${st.collateral_pct}%` : `${st.min_collateral_pct}–${st.collateral_pct}%`;
    return [['Collateral per trade', `${coll} of the account`],
      ['Liquidation buffer', off(st.buffer_daily_moves, (v) => `${v} typical daily moves`)],
      ['Stop', off(st.stop_pct_of_collateral, (v) => `at ${v}% of collateral lost`)],
      ['Bad-day stop', `after a ${st.daily_loss_limit_pct}% loss`], ['Leverage cap', `${st.max_leverage}x`], ['Settings version', `v${st.config_version}`]];
  }
  function perpsModel(which) {
    const cfg = PERPS[which], a = D[cfg.key];
    if (!a) return { error: D.errors[cfg.key] || 'Loading…' };
    if (!a.running) return { error: `The ${cfg.name} has not started. On the server: docker compose up -d ${cfg.service}` };
    const equity = num(a.equity_usd), start = num(a.start_equity_usd);
    const positions = a.positions.map((p) => {
      const size = num(p.size_usd), coll = num(p.collateral_usd), entry = num(p.entry_price), now = priceOf(p.market), liq = num(p.liquidation_price);
      // Reason: an estimate at the latest Kraken price, before closing fees and borrow; the
      // account itself marks at completed candles.
      const move = now == null || !entry ? null : (p.side === 'long' ? now / entry - 1 : 1 - now / entry);
      const dist = now == null || liq == null || liq <= 0 ? null : (p.side === 'long' ? (now - liq) / now : (liq - now) / now) * 100;
      return { coin: p.market, side: p.side, lev: num(p.leverage) ?? (coll ? size / coll : null), size, coll, entry, now, liq, dist,
        pnl: move == null ? null : move * size, opened: p.opened_at };
    });
    const trades = (a.trades || []).map((t) => ({ coin: t.market, side: t.side, lev: num(t.leverage), entry: num(t.entry), exit: num(t.exit),
      opened: t.opened_at, closed: t.closed_at, pnl: num(t.pnl_usd), liquidated: !!t.liquidated, reason: t.reason }));
    const points = (a.equity || []).map((e) => ({ t: Date.parse(e.at_utc), v: num(e.equity_usd) })).filter((p) => p.v != null && !Number.isNaN(p.t));
    const dayStart = points.length ? points[points.length - 1].v : null;
    if (equity != null) points.push({ t: Date.parse(a.last_cycle_utc) || Date.now(), v: equity });
    return {
      kind: 'perps', equity, start, points, positions, trades,
      ai: a.ai || [], aiSummary: a.ai_summary || null, fills: a.take_profit_fills || [],
      title: 'Account value · paper money', since: a.started_at,
      today: dayStart == null || equity == null ? null : equity - dayStart,
      stats: [['Largest drop so far', `${num(a.max_drawdown_pct)?.toFixed(2) ?? '—'}%`], ['Fees and borrow paid', usd(num(a.fees_paid_usd))]],
      health: [['Rule', SIGNALS[a.signal] || a.signal], ['Candles', a.timeframe], ['Candles processed', String(a.cycles)],
        ['Last check', a.last_cycle_utc ? `${span(Date.now() - Date.parse(a.last_cycle_utc))} ago` : '—'], ['Started', when(a.started_at)],
        ...(which !== 'perps' ? settingsRows(a.settings) : [])],
      note: 'Simulated money; it cannot place a real order. Account value is marked at the last completed candle; gain or loss per position uses the latest Kraken price, before closing fees and borrow. The liquidation price is the one recorded when the position opened. Results are not a forecast; profit is not guaranteed.',
    };
  }
  function spotModel() {
    const all = (D.status?.sessions || []).filter((s) => !s.error);
    const s = all.find((x) => x.environment === 'live') || all[0];
    if (!s) return { error: D.errors.status || 'No spot session has run on this server yet. On the server: docker compose up -d paper' };
    const live = s.environment === 'live', gate = D.status.live_gate;
    const positions = s.positions.map((p) => {
      const now = priceOf(p.instrument);
      return { coin: String(p.instrument).split(/[-/]/)[0], side: 'long', lev: null, qty: p.quantity, entry: p.entry, now, stop: p.stop,
        size: now == null ? null : now * p.quantity, pnl: now == null ? null : (now - p.entry) * p.quantity,
        room: now && p.stop ? (now - p.stop) / now * 100 : null };
    });
    const trades = [...s.trades].reverse().map((t) => ({ coin: String(t.instrument).split(/[-/]/)[0], side: 'long', lev: null, entry: t.entry, exit: t.exit,
      opened: t.opened_at, closed: t.closed_at, pnl: t.pnl_usd, liquidated: false, reason: null }));
    const health = [['Checks run', String(s.cycles)], ['Last check', s.last_cycle_utc ? `${span(Date.now() - Date.parse(s.last_cycle_utc))} ago` : '—'],
      ['Last candle', when(s.last_bar)], ['Loss breaker', s.breaker_open ? 'OPEN: paused' : 'closed (normal)'], ['Missed data cycles', String(s.stale_cycles)]];
    if (!live && gate?.min_paper_cycles) health.push(['Road to live', `${Math.min(s.cycles, gate.min_paper_cycles)} of ${gate.min_paper_cycles} paper cycles`]);
    return {
      kind: 'spot', equity: s.equity_usd, start: null, points: [], positions, trades, cash: s.cash_usd,
      watch: Object.entries(s.watch || {}).map(([k, v]) => [String(k).split(/[-/]/)[0], v]), strategy: s.strategy,
      title: `Account value · ${live ? 'live' : 'paper money'}`,
      today: s.day_start_usd == null ? null : s.equity_usd - s.day_start_usd,
      stats: [['Cash', usd(s.cash_usd)], ['Highest value', usd(s.high_water_usd)], ['Fees paid', usd(s.fees_usd)]],
      health,
      note: 'Account value is cash plus open positions at the price of the last completed 4-hour candle. Gain or loss per position uses the latest Kraken price and is before selling fees. Results are not a forecast; profit is not guaranteed.',
    };
  }
  // Every account in one view (owner, 2026-11-16): positions grouped by account, trades merged.
  const NAMES = { perps: 'Leverage · paper', degen: 'Degen · paper', spotperps: 'Spot-perps · paper', spot: 'Spot' };
  function allModel() {
    const parts = Object.keys(NAMES).map((k) => ({ k, m: k in PERPS ? perpsModel(k) : spotModel() }));
    const ok = parts.filter((x) => !x.m.error);
    const tag = (k, rows) => rows.map((r) => ({ ...r, acct: NAMES[k] }));
    const sum = (f) => ok.reduce((a, x) => a + (f(x.m) ?? 0), 0);
    const inUse = (x) => (x.kind === 'perps' ? x.positions.reduce((a, p) => a + (p.coll || 0), 0) : (x.equity ?? 0) - (x.cash ?? 0));
    return {
      kind: 'all', positions: ok.flatMap((x) => tag(x.k, x.m.positions)), points: [], start: null,
      trades: ok.flatMap((x) => tag(x.k, x.m.trades)).sort((a, b) => (Date.parse(b.closed) || 0) - (Date.parse(a.closed) || 0)),
      ai: newest(ok.flatMap((x) => tag(x.k, x.m.ai || []))), fills: newest(ok.flatMap((x) => tag(x.k, x.m.fills || []))),
      aiSummary: ok.reduce((acc, x) => { Object.entries(x.m.aiSummary || {}).forEach(([k, v]) => { acc[k] = (acc[k] || 0) + v; }); return acc; }, {}),
      equity: sum((x) => x.equity), today: ok.some((x) => x.m.today != null) ? sum((x) => x.today) : null, inUse: sum(inUse),
      title: 'All accounts · combined value',
      stats: ok.map((x) => [NAMES[x.k], usd(x.m.equity)]),
      health: parts.map((x) => [NAMES[x.k], x.m.error ? 'not running' : `${x.m.positions.length} open · ${x.m.trades.length} closed`]),
      note: 'Every account added together: the three leverage accounts are simulated money; Spot is the spot session (paper until live is approved). Each account keeps its own limits. Results are not a forecast; profit is not guaranteed.',
    };
  }
  const newest = (rows) => rows.sort((a, b) => (Date.parse(b.at_utc) || 0) - (Date.parse(a.at_utc) || 0));
  const model = () => (account === 'all' ? allModel() : account in PERPS ? perpsModel(account) : spotModel());

  // ---- account value over time ----
  function valueChart(points, start) {
    const W = 800, H = 200, vs = points.map((p) => p.v).concat(start == null ? [] : [start]);
    const lo = Math.min(...vs), hi = Math.max(...vs), pad = (hi - lo || 1) * 0.12;
    const t0 = points[0].t, t1 = points[points.length - 1].t;
    const x = (t) => ((t - t0) / (t1 - t0 || 1)) * W, y = (v) => H - ((v - (lo - pad)) / (hi - lo + 2 * pad)) * H;
    const path = points.map((p, i) => `${i ? 'L' : 'M'}${x(p.t).toFixed(1)} ${y(p.v).toFixed(1)}`).join(' ');
    const s = svg('svg', { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none', class: 'spark-big', role: 'img',
      'aria-label': `Account value from ${when(new Date(t0).toISOString())} to now, ${usd(points[0].v)} to ${usd(points[points.length - 1].v)}` });
    if (start != null) s.append(svg('line', { x1: 0, x2: W, y1: y(start), y2: y(start), stroke: 'currentColor', 'stroke-opacity': 0.45, 'stroke-dasharray': '4 5', 'vector-effect': 'non-scaling-stroke' }));
    s.append(svg('path', { d: `${path} L${W} ${H} L0 ${H} Z`, fill: 'currentColor', 'fill-opacity': 0.12 }),
      svg('path', { d: path, fill: 'none', stroke: 'currentColor', 'stroke-width': 2, 'vector-effect': 'non-scaling-stroke' }));
    return s;
  }

  // ---- Overview ----
  function drawOverview(m) {
    const box = $('overview'); box.replaceChildren();
    if (m.error) { box.append(card(el('p', 'empty', m.error))); return; }
    const hero = card(el('div', 'label', m.title), el('div', 'hero', usd(m.equity)));
    if (m.start != null) {
      const d = m.equity - m.start, line = el('div', `delta ${tone(d)}`, `${arrow(d)}${signed(d)} (${pct(m.start ? d / m.start * 100 : null, 2)}) `);
      line.append(el('span', null, `since ${when(m.since)} with ${usd(m.start)}`)); hero.append(line);
    } else if (m.today != null) {
      const line = el('div', `delta ${tone(m.today)}`, `${arrow(m.today)}${signed(m.today)} `); line.append(el('span', null, 'today')); hero.append(line);
    }
    if (m.points.length > 1) hero.append(valueChart(m.points, m.start), el('p', 'note', 'One point per day so far. The dashed line is the starting amount.'));
    const stats = el('div', 'stats');
    if (m.start != null && m.today != null) stats.append(stat('Today', signed(m.today), tone(m.today)));
    m.stats.forEach(([k, v]) => stats.append(stat(k, v)));
    hero.append(stats);

    const side = el('div', 'stack');
    const closest = m.positions.filter((p) => p.dist != null).sort((a, b) => a.dist - b.dist)[0];
    if (closest) {
      const r = el('div', 'risk');
      r.append(el('div', null, 'Closest to being liquidated'), el('div', 'big', `${closest.coin} ${closest.side} · ${closest.dist.toFixed(1)}% away`),
        el('div', null, `It is closed, and its ${usd(closest.coll)} lost, if ${closest.coin} ${closest.side === 'long' ? 'falls' : 'rises'} from ${usd(closest.now, digits(closest.coin))} to ${usd(closest.liq, digits(closest.coin))}.`));
      side.append(r);
    }
    const inUse = m.inUse ?? (m.kind === 'perps' ? m.positions.reduce((a, p) => a + (p.coll || 0), 0) : m.equity - m.cash);
    const share = m.equity > 0 ? Math.max(0, inUse / m.equity) : 0, use = card();
    const top = el('div', 'row'); top.append(el('span', 'muted', 'Your money in open positions'), el('span', 'num', `${Math.round(share * 100)}%`));
    use.append(top, meter(share, `${Math.round(share * 100)} percent of the account is in open positions`), el('div', 'num muted', `${usd(inUse)} of ${usd(m.equity)}`));
    const health = card(el('h2', 'label', 'Bot health')), grid = el('div', 'stats');
    m.health.forEach(([k, v]) => grid.append(stat(k, v)));
    health.append(grid);
    side.append(use, health);
    const grid2 = el('div', 'grid2'); grid2.append(hero, side);
    box.append(grid2, el('p', 'note', m.note));
  }

  // ---- Positions ----
  function positionSheet(p) {
    const head = el('div', 'row'), left = el('div', 'row');
    left.append(el('span', 'coin', p.coin), el('span', 'tag', `${p.side === 'short' ? '▼ short' : '▲ long'}${p.lev ? ` · ${p.lev.toFixed(1)}x` : ''}`));
    head.append(left, el('span', `num ${tone(p.pnl)}`, signed(p.pnl)));
    const d = digits(p.coin), kv = el('div', 'kv');
    const rows = p.lev != null
      ? [['Position size', usd(p.size)], ['Your money in it', usd(p.coll)], ['Entry price', usd(p.entry, d)], ['Price now', usd(p.now, d)],
        ['Liquidation price', usd(p.liq, d)], ['Distance to liquidation', p.dist == null ? '—' : `${p.dist.toFixed(1)}%`], ['Opened', when(p.opened)]]
      : [['Amount', String(p.qty)], ['Worth now', usd(p.size)], ['Bought at', usd(p.entry, d)], ['Price now', usd(p.now, d)],
        ['Stop price', usd(p.stop, d)], ['Distance to stop', p.room == null ? '—' : `${p.room.toFixed(1)}%`]];
    rows.forEach(([k, v]) => kv.append(stat(k, v)));
    const nodes = [head, kv];
    if (p.dist != null) {
      const r = el('div', 'risk');
      r.append(el('div', null, `${p.coin} would have to ${p.side === 'long' ? 'fall' : 'rise'} ${p.dist.toFixed(1)}% from here before this position is closed and its ${usd(p.coll)} is lost.`));
      nodes.push(r);
    }
    openSheet(`${p.coin} position${p.acct ? ` · ${p.acct}` : ''}`, ...nodes);
  }
  function drawPositions(m) {
    const box = $('positions'); box.replaceChildren();
    if (m.error) { box.append(card(el('p', 'empty', m.error))); return; }
    const total = m.positions.reduce((a, p) => a + (p.pnl || 0), 0);
    box.append(heading(`${m.positions.length} open position${m.positions.length === 1 ? '' : 's'}`,
      m.positions.length ? el('span', `num ${tone(total)}`, `${arrow(total)}${signed(total)}`) : null));
    if (m.watch?.length) drawWatch(box, m);
    if (!m.positions.length) { if (!m.watch?.length) box.append(card(el('p', 'empty', 'No open positions right now.'))); return; }
    const groups = m.kind === 'all' ? [...new Set(m.positions.map((p) => p.acct))] : [null];
    groups.forEach((g) => {
      const rows = m.positions.filter((p) => g == null || p.acct === g);
      if (g != null) {
        const sub = rows.reduce((a, p) => a + (p.pnl || 0), 0);
        box.append(heading(`${g} · ${rows.length}`, el('span', `num ${tone(sub)}`, `${arrow(sub)}${signed(sub)}`)));
      }
      box.append(positionCards(rows));
    });
    box.append(el('p', 'note', 'Tap a position for all its details. The bar fills as the price gets closer to liquidation, and turns amber inside 15%.'));
  }
  // What each coin is waiting for (ADR-043): the session writes one line per coin every check.
  function drawWatch(box, m) {
    const c = el('div', 'card');
    c.append(el('div', 'muted', `What it's waiting for${m.strategy ? ` · ${m.strategy}` : ''}`));
    m.watch.forEach(([coin, text]) => {
      const r = el('div', 'row'); r.append(el('span', 'coin', coin), el('span', null, text)); c.append(r);
    });
    box.append(c);
  }
  function positionCards(list) {
    const cards = el('div', 'cards');
    list.forEach((p) => {
      const b = el('button', 'card'), head = el('span', 'row'), left = el('span', 'row'), d = digits(p.coin);
      left.append(el('span', 'coin', p.coin), el('span', 'tag', `${p.side === 'short' ? '▼ short' : '▲ long'}${p.lev ? ` · ${p.lev.toFixed(1)}x` : ''}`));
      head.append(left, el('span', `num ${tone(p.pnl)}`, signed(p.pnl)));
      b.append(head, el('span', 'muted', p.lev != null ? `${usd(p.size, 0)} position on ${usd(p.coll)} of your money` : `${p.qty} bought at ${usd(p.entry, d)} · worth ${usd(p.size)}`));
      // Reason: the owner wants the details on the card itself, not only behind a tap.
      const detail = p.lev != null
        ? [`Entry ${usd(p.entry, d)} → now ${usd(p.now, d)}`, `Liquidation ${usd(p.liq, d)}${p.opened ? ` · opened ${when(p.opened)}` : ''}`]
        : [`Now ${usd(p.now, d)} · stop ${usd(p.stop, d)}`];
      detail.forEach((line) => b.append(el('span', 'muted', line)));
      const room = p.lev != null ? p.dist : p.room, word = p.lev != null ? 'to liquidation' : 'above its stop';
      if (room != null) {
        const near = p.lev != null && room < NEAR, line = el('span', 'row');
        const bar = meter(1 - Math.min(room, 50) / 50, `${room.toFixed(1)} percent ${word}`, near ? 'near' : 'far'); bar.style.flex = '1 1 0';
        line.append(bar, el('span', `num ${near ? 'warn' : 'muted'}`, `${room.toFixed(1)}% ${word}`));
        b.append(line);
      }
      b.addEventListener('click', () => positionSheet(p));
      cards.append(b);
    });
    return cards;
  }

  // ---- Trades ----
  function drawTrades(m) {
    const box = $('trades'); box.replaceChildren();
    if (m.error) { box.append(card(el('p', 'empty', m.error))); return; }
    const known = m.trades.filter((t) => t.pnl != null), net = known.reduce((a, t) => a + t.pnl, 0);
    box.append(heading(`${m.trades.length} closed trade${m.trades.length === 1 ? '' : 's'}`,
      known.length ? el('span', `num ${tone(net)}`, `${arrow(net)}${signed(net)}`) : null));
    if (!m.trades.length) { box.append(card(el('p', 'empty', 'No closed trades yet. A trade appears here once a position is closed.'))); return; }
    const sum = el('div', 'stats'); sum.style.borderTop = '0';
    sum.append(stat('Won', String(known.filter((t) => t.pnl > 0).length)), stat('Lost', String(known.filter((t) => t.pnl <= 0).length)),
      stat('Liquidated', String(m.trades.filter((t) => t.liquidated).length), m.trades.some((t) => t.liquidated) ? 'warn' : ''));
    const list = el('div', 'list');
    m.trades.slice(0, 100).forEach((t) => {
      const r = el('div', 'item'), left = el('span'), top = el('span');
      top.append(el('b', null, `${t.coin} `), el('span', 'num muted', `${t.side}${t.lev ? ` · ${t.lev.toFixed(1)}x` : ''}`));
      const held = t.opened && t.closed ? ` after ${span(Date.parse(t.closed) - Date.parse(t.opened))}` : '';
      const d = digits(t.coin), path = t.entry != null && t.exit != null ? ` · ${usd(t.entry, d)} → ${usd(t.exit, d)}` : '';
      left.append(top, el('span', `sub${t.liquidated ? ' warn' : ''}`, `${t.acct ? `${t.acct} · ` : ''}${when(t.closed)} · ${t.liquidated ? 'liquidated' : (t.reason || 'closed')}${held}${path}`));
      r.append(left, el('span', `num ${tone(t.pnl)}`, signed(t.pnl)));
      list.append(r);
    });
    box.append(card(sum), card(list), el('p', 'note', `Dollars won or lost are after fees${m.kind === 'spot' ? '' : ' and borrow; a liquidation loses the whole collateral'}. Past results are not a forecast.`));
  }

  // ---- AI (ADR-059 calls, ADR-060 grades, ADR-061 panel) ----
  const VERBS = { hold: 'hold', take_profit: 'bank part', tighten_stop: 'tighten stop', close: 'close', enter: 're-enter', skip: 'skip entry' };
  const GRADE = { right: 'ok', wrong: 'bad', neutral: 'muted' };
  function drawAi(m) {
    const box = $('ai'); box.replaceChildren();
    if (m.error) { box.append(card(el('p', 'empty', m.error))); return; }
    if (m.kind === 'spot') { box.append(card(el('p', 'empty', 'The AI step runs on the leverage paper accounts. Pick one of them, or All.'))); return; }
    const s = m.aiSummary || {}, graded = (s.right || 0) + (s.wrong || 0), banked = m.fills.reduce((a, f) => a + (num(f.net_usd) || 0), 0);
    box.append(heading(`${s.asked || 0} AI call${s.asked === 1 ? '' : 's'}`, m.fills.length ? el('span', `num ${tone(banked)}`, `${arrow(banked)}${signed(banked)} banked in partial take-profits`) : null));
    const sum = el('div', 'stats'); sum.style.borderTop = '0';
    sum.append(stat('Acted on', String(s.applied || 0)), stat('Refused by the rules', String(s.refused || 0)), stat('Not asked (budget or error)', String(s.skipped || 0), s.skipped ? 'warn' : ''),
      stat('Right · wrong · neutral', `${s.right || 0} · ${s.wrong || 0} · ${s.neutral || 0}`),
      stat('Hit rate (right of right + wrong)', graded ? `${Math.round((s.right || 0) / graded * 100)}%` : '—'));
    box.append(card(sum));
    const calls = el('div', 'list');
    m.ai.slice(0, 60).forEach((c) => {
      const r = el('div', 'item'), left = el('span'), top = el('span');
      top.append(el('b', null, `${c.market} `), el('span', 'num muted', `${VERBS[c.action] || c.action}${c.close_pct ? ` ${num(c.close_pct)}%` : ''}`));
      const what = c.refused ? `refused: ${c.refused}` : c.applied ? 'done' : 'no change';
      left.append(top, el('span', 'sub', `${c.acct ? `${c.acct} · ` : ''}${when(c.at_utc)} · ${what}`), el('span', 'sub muted', c.reason || ''));
      r.append(left, el('span', `num ${GRADE[c.verdict] || 'muted'}`, c.verdict ? `${c.verdict} ${c.move_after || ''}` : 'grading…'));
      calls.append(r);
    });
    box.append(heading('Latest calls'), card(m.ai.length ? calls : el('p', 'empty', 'No AI calls yet. It is asked once a position is 1R in profit, or an entry or re-entry is due.')));
    const fills = el('div', 'list');
    m.fills.slice(0, 60).forEach((f) => {
      const r = el('div', 'item'), left = el('span'), top = el('span');
      top.append(el('b', null, `${f.market} `), el('span', 'num muted', f.by === 'AI' ? 'AI took part' : `take-profit ${f.step}`));
      left.append(top, el('span', 'sub', `${f.acct ? `${f.acct} · ` : ''}${when(f.at_utc)} · at ${usd(num(f.exit), digits(f.market))}`));
      r.append(left, el('span', `num ${tone(num(f.net_usd))}`, signed(num(f.net_usd))));
      fills.append(r);
    });
    box.append(heading('Profit banked along the way'), card(m.fills.length ? fills : el('p', 'empty', 'No partial take-profits yet.')),
      el('p', 'note', 'Each call is graded 6 candles later: right or wrong when the price moved at least 0.25R, else neutral. Code applies only calls that lower risk; it never removes a stop or adds size. Banked amounts are after fees. Past results are not a forecast.'));
  }

  // ---- refresh ----
  function render() {
    const m = model(), ks = D.status?.kill_switch, on = ks?.state === 'engaged', pill = $('ks');
    pill.textContent = D.status ? `kill switch ${on ? 'ON' : 'off'}` : 'status unavailable';
    pill.className = `pill ${D.status ? (on ? 'bad' : 'ok') : 'warn'}`;
    $('sub').textContent = `Read-only · updated ${new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`;
    drawOverview(m); drawPositions(m); drawTrades(m); drawAi(m);
  }
  async function refresh() {
    // Reason: /api/top10-prices still quotes the coins beyond BTC/ETH/SOL (XRP, DOGE, ...).
    const [status, watch, paper, degen, spotperps, quotes] = await Promise.allSettled([get('/api/status'), get('/api/watch'), get('/api/perps-paper'), get('/api/perps-degen'), get('/api/perps-spot-perps'), get('/api/top10-prices')]);
    D.spotperps = spotperps.status === 'fulfilled' ? spotperps.value : null;
    D.errors.spotperps = spotperps.status === 'rejected' ? `Spot-perps paper account unavailable: ${spotperps.reason.message}` : null;
    // Reason: keep the last prices if this refresh failed, so positions keep a gain/loss.
    if (quotes.status === 'fulfilled') D.quotes = { ...D.quotes, ...quotes.value };
    D.paper = paper.status === 'fulfilled' ? paper.value : null;
    D.errors.paper = paper.status === 'rejected' ? `Leverage paper account unavailable: ${paper.reason.message}` : null;
    D.degen = degen.status === 'fulfilled' ? degen.value : null;
    D.errors.degen = degen.status === 'rejected' ? `Degen paper account unavailable: ${degen.reason.message}` : null;
    D.status = status.status === 'fulfilled' ? status.value : null;
    D.errors.status = status.status === 'rejected' ? `Status unavailable: ${status.reason.message}` : null;
    if (watch.status === 'fulfilled') D.watch = watch.value;
    D.errors.watch = watch.status === 'rejected' ? `Prices unavailable: ${watch.reason.message}` : null;
    render();
    window.Markets?.update(D.watch, D.errors.watch);
  }
  $('acct').querySelectorAll('button').forEach((b) => b.addEventListener('click', () => {
    account = b.dataset.v;
    $('acct').querySelectorAll('button').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
    render();
  }));
  Desk.start();
  refresh();
  setInterval(refresh, 60000);
})();
