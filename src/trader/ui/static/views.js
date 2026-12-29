/* Trader Desk account views (ADR-037, ADR-067): the data model of every account, and the
   Positions, Trades and AI sections, for the leverage paper accounts (main and degen,
   ADR-038; spot-perps, ADR-044) and Moonbot, the meme coin paper bot (ADR-069). The top-10
   account was retired (ADR-063); the spot account left the page at the owner's request
   (ADR-067). Read-only: every request is a GET to /api. */
(() => {
  'use strict';
  const { $, el, css, usd, signed, pct, arrow, tone, digits, span, when, stat, tile, meter, get, openSheet, timeChart, dropChart } = Desk;
  const D = { status: null, watch: [], quotes: {}, paper: null, degen: null, spotperps: null, moon: null, errors: {} };
  const SIGNALS = { tsmom_30d: '1-month trend', sma_stance_20_50: 'moving-average trend', consensus_sma_tsmom: 'both trend rules agree', trend_50_200_range_10_30: '50/200 trend, 10/30 range' };
  const NEAR = 15; // Reason: display only; a position inside 15% of liquidation is drawn amber.
  let account = 'perps', lastAccount = null;
  const ui = { posSort: 'pnl', posSide: 'all', posView: 'cards', trWho: 'all', trCoin: 'all', aiAction: 'all' };
  const num = (x) => (x == null || x === '' || Number.isNaN(Number(x)) ? null : Number(x));
  // Reason: the watchlist covers the chart coins; the other coins come from /api/top10-prices.
  const priceOf = (instrument) => { const c = String(instrument).split(/[-/]/)[0]; return D.watch.find((w) => w.market === c)?.price ?? D.quotes[c] ?? null; };
  const card = (...kids) => { const c = el('section', 'card'); c.append(...kids); return c; };
  const heading = (text, right) => { const r = el('div', 'row'); r.append(el('h2', 'label', text)); if (right) r.append(right); return r; };
  const chipGroup = (label, opts, value, onPick) => {
    const g = el('div', 'chips'); g.setAttribute('role', 'group'); g.setAttribute('aria-label', label);
    opts.forEach(([v, name]) => { const b = el('button', null, name); b.setAttribute('aria-pressed', String(v === value)); b.addEventListener('click', () => { onPick(v); render(); }); g.append(b); });
    return g;
  };

  // ---- one shape for every account ----
  const PERPS = {
    perps: { key: 'paper', name: 'leverage paper account', service: 'perps', color: '--s1' },
    degen: { key: 'degen', name: 'degen paper account', service: 'perps-degen', color: '--s2' },
    spotperps: { key: 'spotperps', name: 'spot-perps paper account', service: 'perps-spot-perps', color: '--s3' },
    // ADR-075: the $500 small-account twins, read from /api/twin/<name>.
    main500: { key: 'main500', name: '$500 leverage twin', service: 'perps-main-500', color: '--s1', api: '/api/twin/main-500' },
    degen500: { key: 'degen500', name: '$500 degen twin', service: 'perps-degen-500', color: '--s2', api: '/api/twin/degen-500' },
    spotperps500: { key: 'spotperps500', name: '$500 spot-perps twin', service: 'perps-spot-perps-500', color: '--s3', api: '/api/twin/spot-perps-500' },
  };
  // Reason: the twins stay out of "All accounts" so its total still reads as the $10k runs.
  // ADR-079: the account names the server's trade chart and live stream use.
  const SERVER = { perps: 'main', degen: 'degen', spotperps: 'spot-perps', main500: 'main-500', degen500: 'degen-500', spotperps500: 'spot-perps-500' };
  const TWINS = { main500: '$500 · leverage', degen500: '$500 · degen', spotperps500: '$500 · spot-perps', moon500: '$500 · Moonbot (stopped)' };
  const winTiles = (trades) => {
    const k = trades.filter((t) => t.pnl != null), won = k.filter((t) => t.pnl > 0).length, net = k.reduce((a, t) => a + t.pnl, 0);
    return [['Win rate', k.length ? `${Math.round(won / k.length * 100)}%` : '—', '', `${won} of ${k.length} closed trades`], ['Closed-trade result', signed(net), tone(net), 'after fees']];
  };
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
      const stop = num(p.stop_price), stopDist = now == null || stop == null ? null : (p.side === 'long' ? (now - stop) / now : (stop - now) / now) * 100;
      return { coin: p.market, side: p.side, lev: num(p.leverage) ?? (coll ? size / coll : null), size, coll, entry, now, liq, dist, stop, stopDist,
        tps: p.tps_hit ?? null, perBar: which === 'spotperps' || which === 'spotperps500',
        pnl: move == null ? null : move * size, ret: move == null ? null : move * 100, opened: p.opened_at, aid: SERVER[which] };
    });
    const trades = (a.trades || []).map((t) => ({ coin: t.market, side: t.side, lev: num(t.leverage), entry: num(t.entry), exit: num(t.exit), size: num(t.size_usd),
      opened: t.opened_at, closed: t.closed_at, pnl: num(t.pnl_usd), liquidated: !!t.liquidated, reason: t.reason, aid: SERVER[which] }));
    const daily = (a.equity || []).map((e) => ({ t: Date.parse(e.at_utc), v: num(e.equity_usd) })).filter((p) => p.v != null && !Number.isNaN(p.t));
    const bars = (a.equity_bars || []).map((e) => ({ t: Date.parse(e.at_utc), v: num(e.equity_usd) })).filter((p) => p.v != null && !Number.isNaN(p.t));
    const dayStart = daily.length ? daily[daily.length - 1].v : null;
    const points = (bars.length > 1 ? bars : daily).slice();
    if (start != null && points.length && Date.parse(a.started_at) < points[0].t) points.unshift({ t: Date.parse(a.started_at), v: start });
    if (equity != null) points.push({ t: Date.parse(a.last_cycle_utc) || Date.now(), v: equity });
    const today = dayStart == null || equity == null ? null : equity - dayStart;
    return {
      kind: 'perps', key: which, color: cfg.color, equity, start, points, positions, trades, settings: a.settings || null,
      ai: a.ai || [], aiSummary: a.ai_summary || null, fills: a.take_profit_fills || [],
      title: 'Account value · paper money', since: a.started_at, today,
      inUse: positions.reduce((s, p) => s + (p.coll || 0), 0),
      barNote: bars.length > 1 ? `One point per ${a.timeframe} candle.` : 'One point per day so far.',
      tiles: [['Return since start', start ? pct((equity / start - 1) * 100, 2) : '—', tone(equity - start), usd(start, 0) + ' to start'],
        ['Today', signed(today), tone(today), 'since 00:00 UTC'], ['Largest drop', `${num(a.max_drawdown_pct)?.toFixed(2) ?? '—'}%`, '', 'peak to low, this run'],
        ...winTiles(trades), ['Fees and borrow', usd(num(a.fees_paid_usd)), '', 'paid so far']],
      health: [['Rule', SIGNALS[a.signal] || a.signal], ['Candles', a.trend_timeframe ? `${a.timeframe} (trend ${a.trend_timeframe})` : a.timeframe], ['Candles processed', String(a.cycles)],
        ['Last check', a.last_cycle_utc ? `${span(Date.now() - Date.parse(a.last_cycle_utc))} ago` : '—'], ['Started', when(a.started_at)]],
      note: 'Simulated money; it cannot place a real order. Account value is marked at the last completed candle; gain or loss per position uses the latest Kraken price, before closing fees and borrow. The liquidation price is the one recorded when the position opened. Results are not a forecast; profit is not guaranteed.',
    };
  }
  // Moonbot, the meme coin paper bot (ADR-069): read from its own files (ADR-067).
  const REASONS = { stop: 'stop', rug: 'rug: written off', time_stop: 'time stop', ladder_done: 'all take-profits done', smart_sold: 'smart wallets sold' };
  const shortAddr = (a) => (a ? `${String(a).slice(0, 4)}…${String(a).slice(-4)}` : '?');
  const memeName = (r) => (r.name ? r.name.replace(/\s*\/\s*SOL$/i, '') : shortAddr(r.token));
  function moonModel(key = 'moon') {
    const a = D[key], who = key === 'moon' ? 'Moonbot' : 'The $500 Moonbot twin';
    if (!a) return { error: D.errors[key] || 'Loading…' };
    if (a.running && a.starting) return { error: `${who} is restarting${a.started_at ? ` (new run since ${when(a.started_at)})` : ''}: it replays the meme recorder's history before its account shows up, which can take a few minutes. A settings change archives the previous run first.`, status: 'starting…' };
    if (!a.running) return { error: key === 'moon' ? 'Moonbot, the meme coin paper bot, has not started on this server yet. It starts once its remaining risk values are approved (configs/meme/moonbot.yaml) and its service is running.' : 'The $500 Moonbot twin was stopped for good on 2026-12-29, and it has no saved account on this server.' };
    const equity = num(a.equity_usd), start = num(a.start_equity_usd);
    const positions = (a.positions || []).map((p) => {
      const entry = num(p.entry_price), now = num(p.price_now), stop = num(p.stop_price);
      return { coin: memeName(p), token: p.token, pool: p.pool, side: 'long', lev: null, meme: true, d: 8, entry, now, stop,
        cost: num(p.cost_usd), size: num(p.worth_usd), pnl: num(p.pnl_usd), ret: entry && now ? (now / entry - 1) * 100 : null,
        room: now && stop ? (now - stop) / now * 100 : null, tps: p.tps_hit ?? 0, opened: p.opened_at, wallets: p.wallets };
    });
    const trades = (a.trades || []).map((t) => ({ coin: memeName(t), side: 'long', lev: null, d: 8, entry: null, exit: null,
      opened: t.opened_at, closed: t.closed_at, pnl: num(t.pnl_usd), liquidated: false, rug: t.reason === 'rug', reason: REASONS[t.reason] || t.reason }));
    const points = (a.equity || []).map((e) => ({ t: Date.parse(e.at_utc), v: num(e.equity_usd) })).filter((p) => p.v != null && !Number.isNaN(p.t));
    if (equity != null && points.length) points.push({ t: Date.parse(a.updated_utc) || Date.now(), v: equity });
    const dayAgo = Date.now() - 86400000, today = trades.filter((t) => Date.parse(t.closed) >= dayAgo).reduce((x, t) => x + (t.pnl || 0), 0);
    return {
      kind: 'meme', key, color: '--s4', equity, start, points, positions, trades, cash: num(a.cash_usd), since: a.started_at,
      title: 'Account value · paper money', today, inUse: positions.reduce((x, p) => x + (p.cost || 0), 0),
      barNote: 'One point per closed trade.',
      tiles: [['Return since start', start ? pct((equity / start - 1) * 100, 2) : '—', tone(equity - start), start ? `${usd(start, 0)} to start` : ''],
        ['Last 24 hours', signed(today), tone(today), 'closed trades'], ['Cash', usd(num(a.cash_usd)), '', 'not in a coin'],
        ...winTiles(trades), ['Wallets learned', `${a.smart_wallets ?? 0} · ${a.scam_wallets ?? 0}`, '', 'smart · scam']],
      health: [['Last update', a.updated_utc ? `${span(Date.now() - Date.parse(a.updated_utc))} ago` : '—'], ['Run started', when(a.started_at)],
        ['Closed trades', String(a.closed_trades ?? 0)], ['Coins skipped', String(a.skipped ?? 0)]],
      note: (key === 'moon500' ? 'Stopped for good on 2026-12-29 (owner decision): this is its final account, and coins still open then were never sold. ' : '') + 'Simulated money on Solana meme coins; it holds no wallet and cannot place a real order. Gains on open coins use the recorder’s latest price, before selling costs. A rug writes the rest of a position off at zero. Results are not a forecast; profit is not guaranteed.',
    };
  }
  // Every account in one view (owner, 2026-11-16): positions grouped by account, trades merged.
  const NAMES = { perps: 'Leverage · paper', degen: 'Degen · paper', spotperps: 'Spot-perps · paper', moon: 'Moonbot · meme paper' };
  const COLORS = { perps: '--s1', degen: '--s2', spotperps: '--s3', moon: '--s4' };
  function allModel() {
    const parts = Object.keys(NAMES).map((k) => ({ k, name: NAMES[k], color: COLORS[k], m: k in PERPS ? perpsModel(k) : moonModel() }));
    const ok = parts.filter((x) => !x.m.error);
    const tag = (k, rows) => rows.map((r) => ({ ...r, acct: NAMES[k] }));
    const sum = (f) => ok.reduce((a, x) => a + (f(x.m) ?? 0), 0);
    const trades = ok.flatMap((x) => tag(x.k, x.m.trades)).sort((a, b) => (Date.parse(b.closed) || 0) - (Date.parse(a.closed) || 0));
    const equity = sum((x) => x.equity), today = ok.some((x) => x.m.today != null) ? sum((x) => x.today) : null;
    return {
      kind: 'all', key: 'all', parts, positions: ok.flatMap((x) => tag(x.k, x.m.positions)), points: [], start: null, trades,
      ai: newest(ok.flatMap((x) => tag(x.k, x.m.ai || []))), fills: newest(ok.flatMap((x) => tag(x.k, x.m.fills || []))),
      aiSummary: ok.reduce((acc, x) => { Object.entries(x.m.aiSummary || {}).forEach(([k, v]) => { acc[k] = (acc[k] || 0) + v; }); return acc; }, {}),
      equity, today, inUse: sum((x) => x.inUse),
      title: 'All accounts · combined value',
      tiles: [['Combined value', usd(equity), '', `${ok.length} accounts running`], ['Today', signed(today), tone(today), 'all accounts'],
        ['Open positions', String(ok.reduce((a, x) => a + x.m.positions.length, 0)), '', 'across accounts'], ...winTiles(trades),
        ['Fills banked', signed(ok.reduce((a, x) => a + (x.m.fills || []).reduce((b, f) => b + (num(f.net_usd) || 0), 0), 0)), '', 'partial take-profits']],
      health: parts.map((x) => [NAMES[x.k], x.m.error ? (x.m.status || 'not running') : `${x.m.positions.length} open · ${x.m.trades.length} closed`]),
      note: 'Every account added together, all simulated money: the three leverage accounts and Moonbot, the meme coin bot. Each account keeps its own limits. Results are not a forecast; profit is not guaranteed.',
    };
  }
  const newest = (rows) => rows.sort((a, b) => (Date.parse(b.at_utc) || 0) - (Date.parse(a.at_utc) || 0));
  const model = () => (account === 'all' ? allModel() : account in PERPS ? perpsModel(account) : moonModel(account === 'moon500' ? 'moon500' : 'moon'));

  // ---- Positions ----
  function positionSheet(p) {
    const head = el('div', 'row'), left = el('div', 'row');
    left.append(el('span', 'coin', p.coin), el('span', `tag ${p.side}`, `${p.side === 'short' ? '▼ short' : '▲ long'}${p.lev ? ` · ${p.lev.toFixed(1)}x` : ''}`));
    head.append(left, el('span', `num ${tone(p.pnl)}`, signed(p.pnl)));
    const d = p.d ?? digits(p.coin), kv = el('div', 'kv');
    const rows = p.lev != null
      ? [['Position size', usd(p.size)], ['Your money in it', usd(p.coll)], ['Entry price', usd(p.entry, d)], ['Price now', usd(p.now, d)],
        ['Move since entry', pct(p.ret, 2)], ['Stop', stopText(p, d)], ['Take-profits hit', p.tps == null ? '—' : String(p.tps)], ['Liquidation price', usd(p.liq, d)], ['Distance to liquidation', p.dist == null ? '—' : `${p.dist.toFixed(1)}%`], ['Opened', `${when(p.opened)}${p.opened ? ` · ${span(Date.now() - Date.parse(p.opened))} ago` : ''}`]]
      : [['Money in', usd(p.cost)], ['Worth now', usd(p.size)], ['Bought at', usd(p.entry, d)], ['Price now', usd(p.now, d)],
        ['Stop price', usd(p.stop, d)], ['Distance to stop', p.room == null ? '—' : `${p.room.toFixed(1)}%`], ['Take-profits hit', String(p.tps ?? 0)],
        ['Smart wallets that bought', String(p.wallets ?? '—')], ['Opened', `${when(p.opened)}${p.opened ? ` · ${span(Date.now() - Date.parse(p.opened))} ago` : ''}`]];
    rows.forEach(([k, v]) => kv.append(stat(k, v)));
    const nodes = [head, kv];
    if (p.acct) nodes.splice(1, 0, el('span', 'muted', p.acct));
    if (p.dist != null) {
      const r = el('div', 'risk');
      r.append(el('div', null, `${p.coin} would have to ${p.side === 'long' ? 'fall' : 'rise'} ${p.dist.toFixed(1)}% from here before this position is closed and its ${usd(p.coll)} is lost.`));
      nodes.push(r);
    }
    // ADR-079: the position on its candles, with its stop, take-profits and AI calls.
    if (p.aid && p.opened && window.Trade) { const box = el('div', 'tradebox'); nodes.push(el('div', 'label', 'On the chart'), box); requestAnimationFrame(() => Trade.mount(box, { account: p.aid, coin: p.coin, opened: p.opened })); }
    openSheet(`${p.coin} position${p.acct ? ` · ${p.acct}` : ''}`, ...nodes);
  }
  const SORTS = { pnl: (a, b) => (b.pnl ?? -Infinity) - (a.pnl ?? -Infinity), size: (a, b) => (b.size || 0) - (a.size || 0),
    risk: (a, b) => (a.dist ?? a.room ?? Infinity) - (b.dist ?? b.room ?? Infinity), newest: (a, b) => (Date.parse(b.opened) || 0) - (Date.parse(a.opened) || 0) };
  function drawPositions(m) {
    const box = $('positions'); box.replaceChildren();
    if (m.error) { box.append(card(el('p', 'empty', m.error))); return; }
    const total = m.positions.reduce((a, p) => a + (p.pnl || 0), 0);
    box.append(heading(`${m.positions.length} open position${m.positions.length === 1 ? '' : 's'}`,
      m.positions.length ? el('span', `num ${tone(total)}`, `${arrow(total)}${signed(total)} open`) : null));
    if (m.watch?.length) drawWatch(box, m);
    if (!m.positions.length) { if (!m.watch?.length) box.append(card(el('p', 'empty', 'No open positions right now.'))); return; }
    const bar = el('div', 'toolbar'), sort = el('select', 'select'); sort.setAttribute('aria-label', 'Sort positions');
    [['pnl', 'Sort: gain or loss'], ['risk', 'Sort: closest to liquidation'], ['size', 'Sort: largest'], ['newest', 'Sort: newest']].forEach(([v, n]) => { const o = el('option', null, n); o.value = v; o.selected = v === ui.posSort; sort.append(o); });
    sort.addEventListener('change', () => { ui.posSort = sort.value; render(); });
    bar.append(chipGroup('Side', [['all', 'All'], ['long', '▲ Long'], ['short', '▼ Short']], ui.posSide, (v) => { ui.posSide = v; }), el('span', 'grow'), sort,
      chipGroup('View', [['cards', 'Cards'], ['table', 'Table']], ui.posView, (v) => { ui.posView = v; }));
    box.append(bar);
    const rows = m.positions.filter((p) => ui.posSide === 'all' || p.side === ui.posSide).sort(SORTS[ui.posSort]);
    if (ui.posView === 'table') { box.append(card(positionTable(rows))); } else {
      const groups = m.kind === 'all' ? [...new Set(rows.map((p) => p.acct))] : [null];
      groups.forEach((g) => {
        const list = rows.filter((p) => g == null || p.acct === g);
        if (g != null) { const sub = list.reduce((a, p) => a + (p.pnl || 0), 0); box.append(heading(`${g} · ${list.length}`, el('span', `num ${tone(sub)}`, `${arrow(sub)}${signed(sub)}`))); }
        box.append(positionCards(list));
      });
    }
    box.append(el('p', 'note', `Tap a position for all its details. The bar fills as the price gets closer to ${m.kind === 'meme' ? 'its stop' : 'liquidation'}, and turns amber inside 15%.`));
  }
  // Reason: spot-perps computes its stop every candle (ADR-044), so it stores none to show.
  const stopText = (p, d) => (p.stop != null ? `${usd(p.stop, d)}${p.stopDist == null ? '' : ` · ${p.stopDist.toFixed(1)}% away`}` : p.perBar ? 'set each candle' : '—');
  function positionTable(rows) {
    const t = el('table', 't'), head = el('tr'), body = el('tbody');
    [['Coin', ''], ['Side', ''], ['Size', 'n'], ['Entry', 'n'], ['Now', 'n'], ['Stop', 'n'], ['Move', 'n'], ['Gain / loss', 'n'], ['To liquidation', 'n']].forEach(([h, c]) => head.append(el('th', c, h)));
    rows.forEach((p) => {
      const tr = el('tr'), d = p.d ?? digits(p.coin), room = p.lev != null ? p.dist : p.room;
      [[p.coin + (p.acct ? ` · ${p.acct}` : ''), ''], [`${p.side}${p.lev ? ` ${p.lev.toFixed(1)}x` : ''}`, p.side === 'short' ? 'bad' : 'ok'], [usd(p.size, 0), 'n'], [usd(p.entry, d), 'n'],
        [usd(p.now, d), 'n'], [p.lev != null ? stopText(p, d) : usd(p.stop, d), 'n'], [pct(p.ret, 2), `n ${tone(p.ret)}`], [signed(p.pnl), `n ${tone(p.pnl)}`], [room == null ? '—' : `${room.toFixed(1)}%`, `n ${p.lev != null && room < NEAR ? 'warn' : ''}`]]
        .forEach(([v, c]) => tr.append(el('td', c, v)));
      tr.tabIndex = 0; tr.addEventListener('click', () => positionSheet(p)); tr.addEventListener('keydown', (e) => { if (e.key === 'Enter') positionSheet(p); });
      body.append(tr);
    });
    const th = el('thead'); th.append(head); t.append(th, body);
    const w = el('div', 'tablewrap'); w.append(t); return w;
  }
  // What each coin is waiting for (ADR-043): the session writes one line per coin every check.
  function drawWatch(box, m) {
    const c = el('div', 'card');
    c.append(el('div', 'label', `What it's waiting for${m.strategy ? ` · ${m.strategy}` : ''}`));
    m.watch.forEach(([coin, text]) => { const r = el('div', 'row start'); r.append(el('span', 'coin', coin), el('span', null, text)); c.append(r); });
    box.append(c);
  }
  function positionCards(list) {
    const cards = el('div', 'cards');
    list.forEach((p) => {
      const b = el('button', 'card'), head = el('span', 'row'), left = el('span', 'row'), d = p.d ?? digits(p.coin);
      left.append(el('span', 'coin', p.coin), el('span', `tag ${p.side}`, `${p.side === 'short' ? '▼ short' : '▲ long'}${p.lev ? ` · ${p.lev.toFixed(1)}x` : ''}`));
      const right = el('span'); right.style.textAlign = 'right';
      right.append(el('div', `num ${tone(p.pnl)}`, signed(p.pnl)), el('div', `num ${tone(p.ret)}`, pct(p.ret, 2)));
      right.lastChild.style.fontSize = '12px';
      head.append(left, right);
      b.append(head, el('span', 'muted', p.lev != null ? `${usd(p.size, 0)} position on ${usd(p.coll)} of your money` : `${usd(p.cost)} in · worth ${usd(p.size)} now`));
      // Reason: the owner wants the details on the card itself, not only behind a tap.
      const detail = p.lev != null
        ? [`Entry ${usd(p.entry, d)} → now ${usd(p.now, d)}`, `Stop ${stopText(p, d)}${p.tps ? ` · ${p.tps} take-profit${p.tps === 1 ? '' : 's'} hit` : ''}`, `Liquidation ${usd(p.liq, d)}${p.opened ? ` · opened ${when(p.opened)}` : ''}`]
        : [`Bought ${usd(p.entry, d)} → now ${usd(p.now, d)}`, `Stop ${usd(p.stop, d)}${p.tps ? ` · ${p.tps} take-profit${p.tps === 1 ? '' : 's'} hit` : ''}${p.opened ? ` · opened ${when(p.opened)}` : ''}`];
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

  // ---- Trades: filters, a running total, and the list by day ----
  let tradeChart = null, tradeSig = null, tradeBox = null;
  function drawTrades(m) {
    const box = $('trades'); box.replaceChildren();
    if (m.error) { box.append(card(el('p', 'empty', m.error))); return; }
    if (!m.trades.length) { box.append(heading('0 closed trades'), card(el('p', 'empty', 'No closed trades yet. A trade appears here once a position is closed.'))); return; }
    const coins = [...new Set(m.trades.map((t) => t.coin))].sort();
    if (ui.trCoin !== 'all' && !coins.includes(ui.trCoin)) ui.trCoin = 'all';
    const rows = m.trades.filter((t) => (ui.trWho === 'all' || (ui.trWho === 'won' ? t.pnl > 0 : t.pnl <= 0)) && (ui.trCoin === 'all' || t.coin === ui.trCoin));
    const known = rows.filter((t) => t.pnl != null), net = known.reduce((a, t) => a + t.pnl, 0);
    const wins = known.filter((t) => t.pnl > 0), losses = known.filter((t) => t.pnl <= 0);
    box.append(heading(`${rows.length} closed trade${rows.length === 1 ? '' : 's'}`, known.length ? el('span', `num ${tone(net)}`, `${arrow(net)}${signed(net)}`) : null));
    const bar = el('div', 'toolbar'), coin = el('select', 'select'); coin.setAttribute('aria-label', 'Coin');
    [['all', 'All coins'], ...coins.map((c) => [c, c])].forEach(([v, n]) => { const o = el('option', null, n); o.value = v; o.selected = v === ui.trCoin; coin.append(o); });
    coin.addEventListener('change', () => { ui.trCoin = coin.value; render(); });
    bar.append(chipGroup('Result', [['all', 'All'], ['won', 'Won'], ['lost', 'Lost']], ui.trWho, (v) => { ui.trWho = v; }), coin);
    box.append(bar);
    const avg = (l) => (l.length ? l.reduce((a, t) => a + t.pnl, 0) / l.length : null);
    const best = known.reduce((a, t) => (a == null || t.pnl > a.pnl ? t : a), null), worst = known.reduce((a, t) => (a == null || t.pnl < a.pnl ? t : a), null);
    const tiles = el('div', 'tiles');
    [['Win rate', known.length ? `${Math.round(wins.length / known.length * 100)}%` : '—', '', `${wins.length} won · ${losses.length} lost`], ['Net result', signed(net), tone(net), 'after fees'],
      ['Average win', signed(avg(wins)), 'ok', ''], ['Average loss', signed(avg(losses)), 'bad', ''],
      ['Best', best ? signed(best.pnl) : '—', 'ok', best ? `${best.coin} ${best.side}` : ''], [m.kind === 'meme' ? 'Rugs' : 'Liquidated', String(rows.filter((t) => t.liquidated || t.rug).length), rows.some((t) => t.liquidated || t.rug) ? 'warn' : '', worst ? `worst ${signed(worst.pnl)} ${worst.coin}` : '']]
      .forEach(([k, v, c, s]) => tiles.append(tile(k, v, c, s)));
    box.append(tiles);
    const chrono = known.filter((t) => t.closed).slice().sort((a, b) => Date.parse(a.closed) - Date.parse(b.closed));
    if (chrono.length > 1) {
      let run = 0; const pts = chrono.map((t) => ({ t: Date.parse(t.closed), v: (run += t.pnl) }));
      const sig = `${account}|${ui.trWho}|${ui.trCoin}|${pts.length}|${run}|${document.documentElement.dataset.theme}`;
      if (sig !== tradeSig) {
        dropChart(tradeChart); tradeSig = sig; tradeBox = el('div', 'chart small');
        tradeBox.setAttribute('role', 'img'); tradeBox.setAttribute('aria-label', `Running total of closed trades, ending at ${signed(run)}`);
        requestAnimationFrame(() => { tradeChart = timeChart(tradeBox, [{ name: 'Running total', points: pts, base: 0 }], (v) => signed(v), { axis: (v) => signed(v, 0) }); });
      }
      box.append(card(heading('Running total of closed trades'), tradeBox));
    }
    const list = el('div', 'list'); let day = null;
    rows.slice(0, 150).forEach((t) => {
      const d0 = t.closed ? new Date(t.closed).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' }) : '—';
      if (d0 !== day) { day = d0; list.append(el('div', 'day', d0)); }
      const r = el('div', 'item'), left = el('span'), top = el('span');
      top.append(el('b', null, `${t.coin} `), el('span', `tag ${t.side}`, `${t.side}${t.lev ? ` · ${t.lev.toFixed(1)}x` : ''}`));
      const held = t.opened && t.closed ? ` after ${span(Date.parse(t.closed) - Date.parse(t.opened))}` : '';
      const d = t.d ?? digits(t.coin), path = t.entry != null && t.exit != null ? ` · ${usd(t.entry, d)} → ${usd(t.exit, d)}` : '';
      left.append(top, el('span', `sub${t.liquidated || t.rug ? ' warn' : ''}`, `${t.acct ? `${t.acct} · ` : ''}${new Date(t.closed).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })} · ${t.liquidated ? 'liquidated' : (t.reason || 'closed').toLowerCase().replace(/_/g, ' ')}${held}${path}`));
      r.append(left, el('span', `num ${tone(t.pnl)}`, signed(t.pnl)));
      if (t.aid && t.opened && window.Trade) clickable(r, () => Trade.open({ account: t.aid, coin: t.coin, opened: t.opened, closed: t.closed, side: t.side, lev: t.lev, pnl: t.pnl, acct: t.acct }));
      list.append(r);
    });
    box.append(card(rows.length ? list : el('p', 'empty', 'No trades match these filters.')), el('p', 'note', `Dollars won or lost are after fees${m.kind === 'meme' ? '; a rug loses what was left in the coin' : m.kind === 'all' ? '' : ' and borrow; a liquidation loses the whole collateral'}. Past results are not a forecast.`));
  }

  // ---- AI (ADR-059 calls, ADR-060 grades, ADR-061 panel) ----
  const VERBS = { hold: 'hold', take_profit: 'bank part', tighten_stop: 'tighten stop', close: 'close', enter: 're-enter', skip: 'skip entry' };
  const GRADE = { right: 'ok', wrong: 'bad', neutral: 'muted' };
  function gradeBars(calls) {
    const by = {}; calls.forEach((c) => { const a = (by[c.action] ||= { right: 0, wrong: 0, neutral: 0, n: 0 }); a.n += 1; if (c.verdict in GRADE) a[c.verdict] += 1; });
    const box = el('div', 'bars');
    Object.entries(by).sort((a, b) => b[1].n - a[1].n).forEach(([act, g]) => {
      const r = el('div', 'bar-row'), bar = el('div', 'split'), graded = g.right + g.wrong;
      bar.setAttribute('role', 'img'); bar.setAttribute('aria-label', `${VERBS[act] || act}: ${g.right} right, ${g.wrong} wrong, ${g.neutral} neutral, ${g.n - g.right - g.wrong - g.neutral} not graded yet`);
      [[g.right, '--accent'], [g.wrong, '--bad'], [g.neutral, '--edge'], [g.n - g.right - g.wrong - g.neutral, '--line']].forEach(([v, c]) => {
        if (v > 0) { const i = el('i'); i.style.flexGrow = String(v); i.style.background = `var(${c})`; i.title = String(v); bar.append(i); }
      });
      r.append(el('span', null, `${VERBS[act] || act} · ${g.n}`), bar, el('span', 'num muted', graded ? `${Math.round(g.right / graded * 100)}% hit` : '—'));
      box.append(r);
    });
    const leg = el('div', 'legend');
    [['right', '--accent'], ['wrong', '--bad'], ['neutral', '--edge'], ['not graded yet', '--line']].forEach(([n, c]) => { const s = el('span'), i = el('i'); i.style.background = `var(${c})`; i.style.height = '8px'; s.append(i, n); leg.append(s); });
    box.append(leg);
    return box;
  }
  function drawAi(m) {
    const box = $('ai'); box.replaceChildren();
    if (m.error) { box.append(card(el('p', 'empty', m.error))); return; }
    if (m.kind === 'meme') { box.append(card(el('p', 'empty', 'Moonbot follows smart wallets and safety checks, not the AI step. The AI step runs on the leverage paper accounts: pick one of them, or All.'))); return; }
    const s = m.aiSummary || {}, graded = (s.right || 0) + (s.wrong || 0), banked = m.fills.reduce((a, f) => a + (num(f.net_usd) || 0), 0);
    box.append(heading(`${s.asked || 0} AI call${s.asked === 1 ? '' : 's'}`, m.fills.length ? el('span', `num ${tone(banked)}`, `${arrow(banked)}${signed(banked)} banked in partial take-profits`) : null));
    const tiles = el('div', 'tiles');
    [['Acted on', String(s.applied || 0), '', 'calls the bot carried out'], ['Refused by the rules', String(s.refused || 0), '', 'the risk code said no'],
      ['Not asked', String(s.skipped || 0), s.skipped ? 'warn' : '', 'budget or provider error'], ['Hit rate', graded ? `${Math.round((s.right || 0) / graded * 100)}%` : '—', '', 'right of right + wrong'],
      ['Right · wrong', `${s.right || 0} · ${s.wrong || 0}`, '', `${s.neutral || 0} neutral`], ['Banked by take-profits', signed(banked), tone(banked), `${m.fills.length} fills`]]
      .forEach(([k, v, c, sub]) => tiles.append(tile(k, v, c, sub)));
    box.append(tiles);
    const g = el('div', 'grid2 even');
    g.append(card(heading('Grades by action'), m.ai.length ? gradeBars(m.ai) : el('p', 'empty', 'No calls to grade yet.')), fillsCard(m));
    box.append(g);
    const actions = [...new Set(m.ai.map((c) => c.action))];
    if (ui.aiAction !== 'all' && !actions.includes(ui.aiAction)) ui.aiAction = 'all';
    const calls = el('div', 'list');
    m.ai.filter((c) => ui.aiAction === 'all' || c.action === ui.aiAction).slice(0, 80).forEach((c) => {
      const r = el('div', 'item'), left = el('span'), top = el('span');
      top.append(el('b', null, `${c.market} `), el('span', 'tag', `${VERBS[c.action] || c.action}${c.close_pct ? ` ${num(c.close_pct)}%` : ''}`));
      const what = c.refused ? `refused: ${c.refused}` : c.applied ? 'done' : 'no change';
      left.append(top, el('span', 'sub', `${c.acct ? `${c.acct} · ` : ''}${when(c.at_utc)} · ${what}`), el('span', 'sub muted', c.reason || ''));
      r.append(left, el('span', `num ${GRADE[c.verdict] || 'muted'}`, c.verdict ? `${c.verdict} ${c.move_after || ''}` : 'grading…'));
      const owner = tradeOf(m, c);
      if (owner && window.Trade) clickable(r, () => Trade.open(owner));
      calls.append(r);
    });
    box.append(heading('Latest calls', chipGroup('Action', [['all', 'All'], ...actions.map((a) => [a, VERBS[a] || a])], ui.aiAction, (v) => { ui.aiAction = v; })),
      card(m.ai.length ? calls : el('p', 'empty', 'No AI calls yet. It is asked once a position is 1R in profit, or an entry or re-entry is due.')));
  }
  // ADR-079: the trade or open position an AI call was made on, so tapping the call shows it.
  function tradeOf(m, c) {
    const at = Date.parse(c.at_utc), acct = (x) => !c.acct || x.acct === c.acct;
    const p = m.positions.find((x) => x.aid && x.coin === c.market && acct(x) && Date.parse(x.opened) <= at);
    if (p) return { account: p.aid, coin: p.coin, opened: p.opened, side: p.side, lev: p.lev, acct: p.acct };
    const t = m.trades.find((x) => x.aid && x.coin === c.market && acct(x) && Date.parse(x.opened) <= at && at <= Date.parse(x.closed) + 1000);
    return t ? { account: t.aid, coin: t.coin, opened: t.opened, closed: t.closed, side: t.side, lev: t.lev, pnl: t.pnl, acct: t.acct } : null;
  }
  function clickable(r, run) {
    r.classList.add('tap'); r.tabIndex = 0; r.setAttribute('role', 'button');
    r.addEventListener('click', run); r.addEventListener('keydown', (e) => { if (e.key === 'Enter') run(); });
  }
  function fillsCard(m) {
    const fills = el('div', 'list');
    m.fills.slice(0, 40).forEach((f) => {
      const r = el('div', 'item'), left = el('span'), top = el('span');
      top.append(el('b', null, `${f.market} `), el('span', 'tag', f.by === 'AI' ? 'AI banked part' : `take-profit ${f.step}`));
      left.append(top, el('span', 'sub', `${f.acct ? `${f.acct} · ` : ''}${when(f.at_utc)} · at ${usd(num(f.exit), digits(f.market))}`));
      r.append(left, el('span', `num ${tone(num(f.net_usd))}`, signed(num(f.net_usd))));
      fills.append(r);
    });
    return card(heading('Partial take-profits'), m.fills.length ? fills : el('p', 'empty', 'No partial take-profits yet.'));
  }

  // ---- refresh ----
  const seen = { trades: null };
  function render() {
    const m = model(), ks = D.status?.kill_switch, on = ks?.state === 'engaged', pill = $('ks');
    pill.textContent = D.status ? `kill switch ${on ? 'ON' : 'off'}` : 'status unavailable';
    pill.className = `pill ${D.status ? (on ? 'bad' : 'ok') : 'warn'}`;
    const swapped = lastAccount !== account; lastAccount = account;
    Overview.draw(m, account, swapped); drawPositions(m); drawTrades(m); drawAi(m);
    ['positions', 'trades', 'ai'].forEach((id) => $(id).classList.toggle('swap', swapped));
    const all = allModel();
    const twins = Object.keys(TWINS).map((k) => ({ k, color: k in PERPS ? PERPS[k].color : '--s4', m: k in PERPS ? perpsModel(k) : moonModel(k) }));
    Overview.sidebar([...all.parts, ...twins, { k: 'all', color: '--accent', m: { equity: all.equity, today: all.today, start: null, points: [] } }]);
    return all;
  }
  let lastOk = 0, next = 0;
  async function refresh() {
    document.body.classList.add('fetching');
    // Reason: /api/top10-prices still quotes the coins beyond BTC/ETH/SOL (XRP, DOGE, ...).
    const [status, watch, paper, degen, spotperps, quotes, moon, main500, degen500, spotperps500, moon500] = await Promise.allSettled([get('/api/status'), get('/api/watch'), get('/api/perps-paper'), get('/api/perps-degen'), get('/api/perps-spot-perps'), get('/api/top10-prices'), get('/api/moonbot'),
      get('/api/twin/main-500'), get('/api/twin/degen-500'), get('/api/twin/spot-perps-500'), get('/api/twin/moonbot-500')]);
    const keep = (r, k, label) => { D[k] = r.status === 'fulfilled' ? r.value : null; D.errors[k] = r.status === 'rejected' ? `${label} unavailable: ${r.reason.message}` : null; };
    keep(spotperps, 'spotperps', 'Spot-perps paper account'); keep(moon, 'moon', 'Moonbot'); keep(paper, 'paper', 'Leverage paper account'); keep(degen, 'degen', 'Degen paper account');
    keep(main500, 'main500', '$500 leverage twin'); keep(degen500, 'degen500', '$500 degen twin'); keep(spotperps500, 'spotperps500', '$500 spot-perps twin'); keep(moon500, 'moon500', '$500 Moonbot twin');
    // Reason: keep the last prices if this refresh failed, so positions keep a gain/loss.
    if (quotes.status === 'fulfilled') D.quotes = { ...D.quotes, ...quotes.value };
    D.status = status.status === 'fulfilled' ? status.value : null;
    D.errors.status = status.status === 'rejected' ? `Status unavailable: ${status.reason.message}` : null;
    if (watch.status === 'fulfilled') D.watch = watch.value;
    D.errors.watch = watch.status === 'rejected' ? `Prices unavailable: ${watch.reason.message}` : null;
    document.body.classList.remove('fetching', 'loading');
    if ([paper, degen, spotperps, moon, status].some((r) => r.status === 'fulfilled')) lastOk = Date.now();
    const all = render();
    window.Markets?.update(D.watch, D.errors.watch);
    // A toast for each trade that closed since the last refresh (none on the first load).
    const keys = new Set(all.trades.map((t) => `${t.acct}|${t.coin}|${t.closed}`));
    if (seen.trades && !Desk.live) all.trades.filter((t) => !seen.trades.has(`${t.acct}|${t.coin}|${t.closed}`)).slice(0, 3)
      .forEach((t) => Desk.toast(`${t.acct}: ${t.coin} ${t.side} closed ${signed(t.pnl)}`, t.pnl > 0 ? '' : 'bad'));
    seen.trades = keys;
    next = Date.now() + 60000;
  }
  // Header line and the refresh ring: how fresh the numbers are, and when the next refresh is.
  setInterval(() => {
    const ago = lastOk ? Math.round((Date.now() - lastOk) / 1000) : null;
    $('subText').textContent = ago == null ? 'Loading…' : `Updated ${ago < 60 ? `${ago}s` : span(ago * 1000)} ago`;
    document.body.classList.toggle('stale', ago != null && ago > 180);
    $('refreshBtn').style.setProperty('--left', String(Math.max(0, Math.min(100, ((next - Date.now()) / 60000) * 100))));
    if (Date.now() >= next && next) { next = Infinity; refresh(); }
  }, 1000);
  Desk.onRefresh(() => { next = Infinity; refresh(); });
  function pick(v) {
    account = v;
    $('acct').querySelectorAll('button').forEach((x) => x.setAttribute('aria-pressed', String(x.dataset.v === v)));
    render();
  }
  $('acct').querySelectorAll('button').forEach((b) => b.addEventListener('click', () => pick(b.dataset.v)));
  Desk.addCommands([...Object.entries(NAMES), ['all', 'All accounts']].map(([v, n]) => ({ name: n, group: 'Account', run: () => pick(v) })));
  Desk.addCommands([{ name: 'Refresh now', group: 'Action', run: () => { next = Infinity; refresh(); } }]);
  // First paint: placeholder shapes, so the layout does not jump when the numbers arrive.
  ['overview', 'positions', 'trades', 'ai'].forEach((id) => {
    const s1 = el('div', 'skel'), s2 = el('div', 'skel'); s1.style.height = '320px'; s2.style.height = '90px'; $(id).replaceChildren(s1, s2);
  });
  Desk.start();
  refresh();
})();
