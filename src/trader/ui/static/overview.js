/* Trader Desk overview (ADR-067): the account value chart, headline tiles, exposure, the
   activity feed, the every-account comparison, and the account list in the sidebar. Drawn
   from the models views.js builds; this file makes no request of its own. */
(() => {
  'use strict';
  const { $, el, css, usd, signed, pct, arrow, tone, digits, span, when, stat, tile, meter, tween, spark, timeChart, dropChart } = Desk;
  const RANGES = [['1D', 86400], ['3D', 259200], ['1W', 604800], ['All', 0]];
  const live = { sig: null, box: null, handle: null, range: 0 };
  const card = (...kids) => { const c = el('section', 'card'); c.append(...kids); return c; };
  const heading = (text, right) => { const r = el('div', 'row'); r.append(el('h2', 'label', text)); if (right) r.append(right); return r; };

  // Reason: rebuilding the chart every minute would drop the reader's zoom and hover, so it is
  // rebuilt only when its data changes; the same node is placed back into the new layout.
  function chartNode(key, series, fmtV, opts) {
    const sig = `${key}|${series.map((s) => `${s.points.length}:${s.points[s.points.length - 1]?.v}`).join(',')}|${document.documentElement.dataset.theme}`;
    if (live.sig !== sig) {
      dropChart(live.handle);
      live.box = el('div', 'chart'); live.box.setAttribute('role', 'img');
      live.box.setAttribute('aria-label', opts.label);
      live.sig = sig;
      // Reason: the chart needs its box in the page to measure itself; build it next frame.
      requestAnimationFrame(() => { live.handle = timeChart(live.box, series, fmtV, opts); live.handle.range(live.range); });
    }
    return live.box;
  }
  function rangeChips() {
    const chips = el('div', 'chips'); chips.setAttribute('role', 'group'); chips.setAttribute('aria-label', 'Time range');
    RANGES.forEach(([name, sec]) => {
      const b = el('button', null, name); b.setAttribute('aria-pressed', String(sec === live.range));
      b.addEventListener('click', () => { live.range = sec; live.handle?.range(sec); chips.querySelectorAll('button').forEach((x) => x.setAttribute('aria-pressed', String(x === b))); });
      chips.append(b);
    });
    return chips;
  }

  // ---- one account ----
  function heroCard(m, key) {
    const value = el('div', 'hero'); tween(value, m.equity, (v) => usd(v), `hero-${key}`);
    const hero = card(heading(m.title, m.points.length > 1 ? rangeChips() : null), value);
    if (m.start != null && m.equity != null) {
      const d = m.equity - m.start, line = el('div', `delta ${tone(d)}`);
      line.append(el('b', `badge ${tone(d)}`, `${arrow(d)}${pct(m.start ? d / m.start * 100 : null, 2)}`), document.createTextNode(signed(d)), el('span', null, `since ${when(m.since)} with ${usd(m.start, 0)}`));
      hero.append(line);
    } else if (m.today != null) {
      const line = el('div', `delta ${tone(m.today)}`, `${arrow(m.today)}${signed(m.today)} `); line.append(el('span', null, 'today')); hero.append(line);
    }
    if (m.points.length > 1) {
      hero.append(chartNode(key, [{ name: 'Account value', points: m.points, base: m.start ?? m.points[0].v }], (v) => usd(v),
        { label: `Account value from ${when(new Date(m.points[0].t).toISOString())} to now, ${usd(m.points[0].v)} to ${usd(m.points[m.points.length - 1].v)}`, axis: (v) => usd(v, 0) }));
      hero.append(el('p', 'note', `${m.barNote} Green above the starting amount, red below; hover or touch the line for the value at any time.`));
    }
    return hero;
  }
  function tilesFor(m) {
    const box = el('div', 'tiles');
    m.tiles.forEach(([k, v, cls, sub]) => box.append(tile(k, v, cls, sub)));
    return box;
  }
  function exposureCard(m) {
    const inUse = m.inUse ?? 0, share = m.equity > 0 ? Math.max(0, inUse / m.equity) : 0, c = card();
    c.append(heading('Money at work', el('span', 'num', `${Math.round(share * 100)}%`)),
      meter(share, `${Math.round(share * 100)} percent of the account is in open positions`), el('div', 'num muted', `${usd(inUse)} of ${usd(m.equity)} in ${m.positions.length} open position${m.positions.length === 1 ? '' : 's'}`));
    const longs = m.positions.filter((p) => p.side === 'long'), shorts = m.positions.filter((p) => p.side === 'short');
    const sz = (l) => l.reduce((a, p) => a + (p.size || 0), 0), L = sz(longs), S = sz(shorts);
    if (L + S > 0) {
      const bar = el('div', 'split'); bar.setAttribute('role', 'img'); bar.setAttribute('aria-label', `Long ${usd(L, 0)}, short ${usd(S, 0)}`);
      [[L, '--accent'], [S, '--bad']].forEach(([v, c2]) => { if (v > 0) { const i = el('i'); i.style.flexGrow = String(v); i.style.background = `var(${c2})`; bar.append(i); } });
      const leg = el('div', 'legend');
      [[`${longs.length} long`, L, '--accent'], [`${shorts.length} short`, S, '--bad']].forEach(([n, v, c2]) => { const s = el('span'), i = el('i'); i.style.background = `var(${c2})`; s.append(i, n, el('b', null, usd(v, 0))); leg.append(s); });
      c.append(el('div', 'label', 'Long and short, by position size'), bar, leg);
    }
    return c;
  }
  function riskCard(m) {
    const closest = m.positions.filter((p) => p.dist != null).sort((a, b) => a.dist - b.dist)[0];
    if (!closest) return null;
    const r = el('div', 'risk');
    r.append(el('div', null, 'Closest to being liquidated'), el('div', 'big', `${closest.coin} ${closest.side} · ${closest.dist.toFixed(1)}% away`),
      el('div', null, `It is closed, and its ${usd(closest.coll)} lost, if ${closest.coin} ${closest.side === 'long' ? 'falls' : 'rises'} from ${usd(closest.now, digits(closest.coin))} to ${usd(closest.liq, digits(closest.coin))}.${closest.acct ? ` (${closest.acct})` : ''}`));
    return r;
  }
  function settingsCard(m) {
    const st = m.settings; if (!st) return null;
    const c = card(heading('Rules this bot follows', el('span', 'tag', `v${st.config_version ?? '—'}`)));
    const kv = el('div', 'kv');
    const coll = st.min_collateral_pct == null ? `${st.collateral_pct}%` : `${st.min_collateral_pct}–${st.collateral_pct}%`;
    [['Money per trade', `${coll} of account`], ['Stop', st.stop_pct_of_collateral == null ? 'off' : `${st.stop_pct_of_collateral}% of collateral`],
      ['Leverage cap', `${st.max_leverage}x`], ['Bad-day stop', `after −${st.daily_loss_limit_pct}%`],
      ['AI step', st.ai_mode || st.ai_decisions || 'off'], ['Cooldown after a loss', st.cooldown_after_loss_hours == null ? 'off' : `${st.cooldown_after_loss_hours}h`]].forEach(([k, v]) => kv.append(stat(k, v)));
    c.append(kv);
    if (st.take_profits?.length) {
      const chips = el('div', 'chips');
      st.take_profits.forEach((t, i) => chips.append(el('span', 'tag', `TP${i + 1} · ${t.at_r}R → ${t.close_pct}%`)));
      c.append(el('div', 'label', 'Take-profit ladder'), chips);
    }
    return c;
  }
  function healthCard(m) {
    const c = card(el('h2', 'label', 'Bot health')), grid = el('div', 'stats'); grid.style.borderTop = '0'; grid.style.paddingTop = '0';
    m.health.forEach(([k, v]) => grid.append(stat(k, v)));
    c.append(grid);
    return c;
  }
  function feedCard(m) {
    const ev = [];
    m.trades.slice(0, 20).forEach((t) => ev.push({ at: t.closed, ic: t.pnl > 0 ? '✓' : '✕', cls: t.liquidated ? 'warn' : tone(t.pnl), title: `${t.coin} ${t.side} closed`, sub: `${t.liquidated ? 'liquidated' : (t.reason || 'closed').toLowerCase().replace(/_/g, ' ')}${t.acct ? ` · ${t.acct}` : ''}`, v: t.pnl, page: 'trades' }));
    (m.fills || []).slice(0, 20).forEach((f) => ev.push({ at: f.at_utc, ic: '$', cls: 'ok', title: `${f.market} ${f.by === 'AI' ? 'AI banked part' : `take-profit ${f.step}`}`, sub: `at ${usd(Number(f.exit), digits(f.market))}${f.acct ? ` · ${f.acct}` : ''}`, v: Number(f.net_usd), page: 'ai' }));
    (m.ai || []).filter((c) => c.applied).slice(0, 20).forEach((c) => ev.push({ at: c.at_utc, ic: 'AI', cls: 'muted', title: `${c.market}: ${(c.action || '').replace(/_/g, ' ')}`, sub: c.reason || '', v: null, page: 'ai' }));
    ev.sort((a, b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0));
    const list = el('div', 'feed');
    ev.slice(0, 9).forEach((e) => {
      const r = el('div', 'ev'), t = el('div', 't'); t.append(el('b', null, e.title), el('span', 'sub', `${span(Date.now() - Date.parse(e.at))} ago · ${e.sub}`));
      r.append(el('span', `ic ${e.cls}`, e.ic), t, el('span', `num ${tone(e.v)}`, e.v == null ? '' : signed(e.v)));
      list.append(r);
    });
    const more = el('button', 'btn ghost', 'All trades →'); more.addEventListener('click', () => Desk.go('trades'));
    return card(heading('Latest activity', more), ev.length ? list : el('p', 'empty', 'Nothing has happened yet in this account.'));
  }

  // ---- every account together ----
  function compareCard(m) {
    const series = m.parts.filter((x) => !x.m.error && x.m.start && x.m.points.length > 1)
      .map((x) => ({ name: x.name, color: css(x.color), points: x.m.points.map((p) => ({ t: p.t, v: (p.v / x.m.start - 1) * 100 })) }));
    const value = el('div', 'hero'); tween(value, m.equity, (v) => usd(v), 'hero-all');
    const c = card(heading(m.title, series.length ? rangeChips() : null), value);
    if (m.today != null) { const line = el('div', `delta ${tone(m.today)}`, `${arrow(m.today)}${signed(m.today)} `); line.append(el('span', null, 'today, all accounts')); c.append(line); }
    if (series.length) {
      const leg = el('div', 'legend');
      series.forEach((s) => { const it = el('span'), i = el('i'); i.style.background = s.color; it.append(i, s.name, el('b', null, pct(s.points[s.points.length - 1].v, 2))); leg.append(it); });
      c.append(el('div', 'label', 'Return since each run started'), leg,
        chartNode('all', series, (v) => pct(v, 2), { label: 'Return since start of each paper account', zero: true }),
        el('p', 'note', 'Each line is one account, indexed to its own starting amount so they share one scale. The cards below list the same numbers.'));
    }
    return c;
  }
  function accountCards(m) {
    const cards = el('div', 'cards');
    m.parts.forEach((x) => {
      const b = el('button', 'card'), top = el('span', 'row'), name = el('span', 'row start'), sw = el('i');
      sw.style.cssText = `width:8px;height:22px;border-radius:99px;background:var(${x.color})`;
      name.append(sw, el('b', null, x.name));
      if (x.m.error) { top.append(name, el('span', 'tag', x.m.status || 'not running')); b.append(top, el('span', 'muted', x.m.error)); } else {
        const ret = x.m.start ? (x.m.equity / x.m.start - 1) * 100 : null;
        top.append(name, el('span', `badge ${tone(ret ?? x.m.today)}`, ret != null ? pct(ret, 2) : `${signed(x.m.today)} today`));
        const pts = x.m.points.map((p) => p.v), sp = spark(pts, css(x.color), x.m.start);
        const foot = el('span', 'row'); foot.append(el('span', 'muted', `${x.m.positions.length} open · ${x.m.trades.length} closed`), el('span', `num ${tone(x.m.today)}`, x.m.today == null ? '' : `${signed(x.m.today)} today`));
        b.append(top, el('span', 'hero', usd(x.m.equity)), sp, foot);
        b.querySelector('.hero').style.fontSize = '26px';
      }
      b.addEventListener('click', () => document.querySelector(`#acct [data-v="${x.k}"]`)?.click());
      cards.append(b);
    });
    return cards;
  }

  function draw(m, key, swapped) {
    const box = $('overview');
    if (m.error) { box.replaceChildren(card(el('p', 'empty', m.error))); return; }
    const nodes = [];
    if (m.kind === 'all') {
      const side = el('div', 'stack'), risk = riskCard(m); if (risk) side.append(risk); side.append(exposureCard(m), healthCard(m));
      const g = el('div', 'grid2'); g.append(compareCard(m), side);
      nodes.push(g, accountCards(m), tilesFor(m));
      const g2 = el('div', 'grid2'); g2.append(feedCard(m)); nodes.push(g2);
    } else {
      const side = el('div', 'stack'), risk = riskCard(m); if (risk) side.append(risk); side.append(exposureCard(m));
      const st = settingsCard(m); if (st) side.append(st);
      const g = el('div', 'grid2'); g.append(heroCard(m, key), side);
      const g2 = el('div', 'grid2'); g2.append(feedCard(m), healthCard(m));
      nodes.push(g, tilesFor(m), g2);
    }
    nodes.push(el('p', 'note', m.note));
    box.classList.toggle('swap', !!swapped);
    box.replaceChildren(...nodes);
  }

  // ---- the account list: value, change and a small line per account ----
  function sidebar(parts) {
    parts.forEach((x) => {
      const slot = document.querySelector(`.av[data-slot="${x.k}"]`); if (!slot) return;
      if (x.m.error) { slot.replaceChildren(document.createTextNode(x.m.status || 'not running')); return; }
      const ret = x.m.start ? (x.m.equity / x.m.start - 1) * 100 : null;
      const v = el('b', null, usd(x.m.equity)), ch = el('span', tone(ret ?? x.m.today), ret != null ? pct(ret, 2) : x.m.today != null ? signed(x.m.today) : '');
      slot.replaceChildren(v, ch);
      if (x.m.points?.length > 1) slot.append(spark(x.m.points.map((p) => p.v), css(x.color), x.m.start));
    });
  }

  window.Overview = { draw, sidebar };
})();
