/* Trader Desk meme radar (ADR-068): what the meme coin recorder (ADR-066) is collecting on
   Solana. The recorder only records; nothing here or there trades. Read-only: GET /api. */
(() => {
  'use strict';
  const { $, el, usd, pct, compact, tone, span, when, stat, tile, meter, get, openSheet } = Desk;
  const S = { data: null, error: null, q: '', sort: 'liq', dir: -1 };
  const card = (...kids) => { const c = el('section', 'card'); c.append(...kids); return c; };
  const heading = (text, right) => { const r = el('div', 'row'); r.append(el('h2', 'label', text)); if (right) r.append(right); return r; };
  const short = (a) => (a ? `${a.slice(0, 4)}…${a.slice(-4)}` : '—');
  const nameOf = (p) => (p.name ? p.name.replace(/\s*\/\s*SOL$/i, '') : short(p.token));
  const price = (x) => (x == null ? '—' : x >= 1 ? usd(x, 4) : `$${Number(x).toPrecision(3)}`);
  const COLS = [
    ['name', 'Coin', (p) => nameOf(p).toLowerCase()], ['age', 'Age', (p) => p.age_min ?? 0], ['liq', 'Liquidity', (p) => p.liquidity_usd ?? p.peak_liquidity_usd ?? 0],
    ['mcap', 'Market cap', (p) => p.market_cap_usd ?? 0], ['vol', '1h volume', (p) => p.volume_h1_usd ?? 0], ['chg', '1h change', (p) => p.change_h1_pct ?? -Infinity],
    ['flow', 'Buys : sells (1h)', (p) => (p.buys_h1 || 0) / ((p.buys_h1 || 0) + (p.sells_h1 || 0) || 1)], ['risk', 'RugCheck risk', (p) => p.score_normalised ?? -1],
  ];
  const flags = (p) => {
    const f = [];
    if (p.rugged) f.push(['rugged', 'bad']);
    if (p.missing) f.push(['gone from index', 'bad']);
    if ((p.liquidity_from_peak_pct ?? 0) <= -80) f.push(['liquidity −80%', 'warn']);
    if (p.mint_authority_revoked === false) f.push(['can mint', 'warn']);
    if (p.freeze_authority_revoked === false) f.push(['can freeze', 'warn']);
    if ((p.top10_pct_ex_pools ?? 0) >= 50) f.push(['top 10 hold ≥50%', 'warn']);
    return f;
  };
  function flowBar(p) {
    const b = p.buys_h1 || 0, s = p.sells_h1 || 0, bar = el('span', 'split mini');
    bar.setAttribute('role', 'img'); bar.setAttribute('aria-label', `${b} buys and ${s} sells in the last hour`);
    if (b + s) [[b, '--accent'], [s, '--bad']].forEach(([v, c]) => { if (v) { const i = el('i'); i.style.flexGrow = String(v); i.style.background = `var(${c})`; bar.append(i); } });
    return bar;
  }
  function sheet(p) {
    const kv = el('div', 'kv');
    [['Age', p.age_min == null ? '—' : span(p.age_min * 60000)], ['Price', price(p.price_usd ?? p.last_price_usd)], ['Liquidity now', usd(p.liquidity_usd, 0)],
      ['Peak liquidity', usd(p.peak_liquidity_usd, 0)], ['From peak', pct(p.liquidity_from_peak_pct, 1)], ['Market cap', compact(p.market_cap_usd)],
      ['1h volume', compact(p.volume_h1_usd)], ['1h change', pct(p.change_h1_pct, 1)], ['Buys · sells (1h)', `${p.buys_h1 ?? '—'} · ${p.sells_h1 ?? '—'}`],
      ['RugCheck risk', p.score_normalised ?? '—'], ['Holders', p.total_holders ?? '—'], ['Top 10 holders', p.top10_pct_ex_pools == null ? '—' : `${Number(p.top10_pct_ex_pools).toFixed(1)}%`],
      ['LP locked', p.lp_locked_pct == null ? '—' : `${Number(p.lp_locked_pct).toFixed(0)}%`], ['Mint authority', p.mint_authority_revoked == null ? '—' : p.mint_authority_revoked ? 'revoked' : 'still on'],
      ['Freeze authority', p.freeze_authority_revoked == null ? '—' : p.freeze_authority_revoked ? 'revoked' : 'still on'], ['Checks done', `safety ${p.safety_done ?? 0} · trades ${p.trades_done ?? 0}`]]
      .forEach(([k, v]) => kv.append(stat(k, String(v))));
    const chips = el('div', 'chips'); flags(p).forEach(([t, c]) => chips.append(el('span', `tag ${c}`, t)));
    (p.risks || []).slice(0, 8).forEach((r) => chips.append(el('span', 'tag', r)));
    const addr = (label, a) => { const d = el('div'); d.append(el('div', 'label', label), el('div', 'addr', a || '—')); return d; };
    openSheet(`${nameOf(p)} · meme radar`, el('div', 'coin', nameOf(p)), el('span', 'muted', `${p.dex || 'Solana DEX'} · first seen by the recorder`), kv, chips,
      addr('Token address', p.token), addr('Pool address', p.pool), el('p', 'note', 'Recorded data only. The recorder never buys or sells, and no meme coin paper bot is running yet.'));
  }
  function table(rows) {
    const t = el('table', 't'), head = el('tr'), body = el('tbody');
    COLS.forEach(([k, name], i) => {
      const th = el('th', i ? 'n' : ''), b = el('button', null, name);
      if (S.sort === k) th.setAttribute('aria-sort', S.dir > 0 ? 'ascending' : 'descending');
      b.addEventListener('click', () => { S.dir = S.sort === k ? -S.dir : -1; S.sort = k; draw(); });
      th.append(b); head.append(th);
    });
    head.append(el('th', '', 'Flags'));
    rows.forEach((p) => {
      const tr = el('tr'), name = el('td'); name.append(el('b', null, nameOf(p)));
      const liq = el('td', 'n', usd(p.liquidity_usd ?? p.peak_liquidity_usd, 0));
      if (p.peak_liquidity_usd && p.liquidity_usd != null) { const m = meter(Math.min(1, p.liquidity_usd / p.peak_liquidity_usd), `${Math.round(p.liquidity_usd / p.peak_liquidity_usd * 100)} percent of its peak liquidity`, (p.liquidity_from_peak_pct ?? 0) <= -80 ? 'near' : ''); m.classList.add('mini'); liq.append(m); }
      const flow = el('td', 'n'); flow.append(document.createTextNode(`${p.buys_h1 ?? '—'} : ${p.sells_h1 ?? '—'}`), flowBar(p));
      const fl = el('td'); flags(p).slice(0, 2).forEach(([x, c]) => fl.append(el('span', `tag ${c}`, x), document.createTextNode(' ')));
      tr.append(name, el('td', 'n', p.age_min == null ? '—' : span(p.age_min * 60000)), liq, el('td', 'n', compact(p.market_cap_usd)), el('td', 'n', compact(p.volume_h1_usd)),
        el('td', `n ${tone(p.change_h1_pct)}`, pct(p.change_h1_pct, 1)), flow, el('td', 'n', p.score_normalised ?? '—'), fl);
      tr.tabIndex = 0; tr.addEventListener('click', () => sheet(p)); tr.addEventListener('keydown', (e) => { if (e.key === 'Enter') sheet(p); });
      body.append(tr);
    });
    const th = el('thead'); th.append(head); t.append(th, body);
    const w = el('div', 'tablewrap'); w.append(t); return w;
  }
  function draw() {
    const box = $('meme'), d = S.data, pill = $('memePill');
    if (!d) { box.replaceChildren(card(el('p', 'empty', S.error || 'Loading the meme recorder…'))); return; }
    if (!d.running) {
      pill.textContent = 'meme recorder off'; pill.className = 'pill muted';
      box.replaceChildren(card(el('p', 'empty', 'The meme coin recorder has not run on this server yet. On the server: docker compose up -d meme-recorder')));
      return;
    }
    pill.textContent = d.healthy ? `meme recorder · ${d.tracked} coins` : 'meme recorder quiet'; pill.className = `pill ${d.healthy ? 'ok' : 'warn'}`;
    const c = d.counts || {}, fails = Object.values(d.failures || {}).reduce((a, v) => a + (v || 0), 0);
    const tiles = el('div', 'tiles');
    [['Following now', String(d.tracked), '', 'coins, each for 24h'], ['Coins found', String(c.pools_seen ?? 0), '', `${c.skipped_full ?? 0} skipped while full`],
      ['Price snapshots', Number(c.snapshots ?? 0).toLocaleString(), '', 'DexScreener'], ['Safety reads', String(c.safety ?? 0), '', 'RugCheck'],
      ['Trade reads', String(c.trades ?? 0), '', 'buyer wallets'], ['Failing sources', String(fails), fails ? 'warn' : 'ok', fails ? Object.entries(d.failures).filter(([, v]) => v).map(([k, v]) => `${k} ×${v}`).join(', ') : 'all answering']]
      .forEach(([k, v, cl, s]) => tiles.append(tile(k, v, cl, s)));
    const status = el('span', `badge ${d.healthy ? 'ok' : 'bad'}`, d.healthy ? `● recording · last good fetch ${d.minutes_since_ok}m ago` : `● quiet for ${d.minutes_since_ok ?? '?'}m`);
    const fl = d.flags || {}, flagRow = el('div', 'chips');
    [[`${fl.rugged ?? 0} rugged`, 'bad'], [`${fl.vanished ?? 0} gone from the index`, 'bad'], [`${fl.liquidity_down_80 ?? 0} lost 80%+ of liquidity`, 'warn']].forEach(([t, cl]) => flagRow.append(el('span', `tag ${cl}`, t)));
    const search = el('input', 'search'); search.type = 'search'; search.placeholder = 'Find a coin or address'; search.value = S.q; search.setAttribute('aria-label', 'Find a coin');
    search.addEventListener('input', () => { S.q = search.value; const pos = search.selectionStart; draw(); const s2 = $('meme').querySelector('.search'); s2.focus(); s2.setSelectionRange(pos, pos); });
    const q = S.q.trim().toLowerCase(), col = COLS.find(([k]) => k === S.sort) || COLS[2];
    const rows = (d.pools || []).filter((p) => !q || `${p.name} ${p.token} ${p.pool}`.toLowerCase().includes(q))
      .sort((a, b) => { const x = col[2](a), y = col[2](b); return (x > y ? 1 : x < y ? -1 : 0) * S.dir; });
    const bar = el('div', 'toolbar'); bar.append(search, el('span', 'grow'), el('span', 'muted', `${rows.length} of ${d.pools.length} shown · deepest liquidity first`));
    box.replaceChildren(heading('Meme radar · Solana · recording only', status), tiles, card(heading('Warning signs among the coins followed'), flagRow), bar,
      card(rows.length ? table(rows) : el('p', 'empty', 'No coin matches.')),
      el('p', 'note', `Newest Solana pools with at least $10k liquidity, followed for 24 hours (GeckoTerminal, DexScreener, RugCheck). Last cycle ${when(d.last_cycle_utc)}. This is research data for a future paper bot; most new meme coins lose most of their value, and nothing here is a tip.`));
  }
  async function refresh() {
    try { S.data = await get('/api/meme-recorder'); S.error = null; } catch (e) { S.error = `Meme recorder unavailable: ${e.message}`; }
    draw();
  }
  Desk.onRefresh(refresh);
  refresh();
  setInterval(refresh, 60000);
})();
