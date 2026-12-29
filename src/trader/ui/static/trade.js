/* Trader Desk trade chart (ADR-079): one trade on its candles with the entry, the opening
   stop, the take-profit ladder, every stop move, every partial take-profit, every AI call
   with its grade, and the exit. Tap a marker or a timeline row to jump between them.
   Read-only: its only request is a GET to /api/trade. */
(() => {
  'use strict';
  const { $, el, css, usd, signed, when, span, digits, get, openSheet, hexA } = Desk;
  const VERBS = { hold: 'hold', take_profit: 'bank part', tighten_stop: 'tighten stop', close: 'close', enter: 're-enter', skip: 'skip entry' };
  const GRADE = { right: 'ok', wrong: 'bad', neutral: 'muted' };
  const TF = { '1h': 3600, '4h': 14400 };
  const num = (x) => (x == null || x === '' || Number.isNaN(Number(x)) ? null : Number(x));
  let current = null;

  // What each kind of moment looks like, on the chart and in the timeline.
  function look(m, side) {
    const up = side === 'long';
    switch (m.kind) {
      case 'open': return { color: css('--s1'), shape: up ? 'arrowUp' : 'arrowDown', position: up ? 'belowBar' : 'aboveBar', text: 'Entry', icon: up ? '▲' : '▼' };
      case 'take_profit': return { color: css('--accent'), shape: 'circle', position: up ? 'aboveBar' : 'belowBar', text: m.by === 'AI' ? 'AI bank' : `TP${m.step}`, icon: '$' };
      case 'stop_moved': return { color: css('--warn'), shape: 'square', position: up ? 'belowBar' : 'aboveBar', text: m.by === 'AI' ? 'AI stop' : 'Stop ↑', icon: '⛉' };
      case 'ai': {
        const c = m.verdict === 'right' ? css('--accent') : m.verdict === 'wrong' ? css('--bad') : css('--edge');
        // Reason: the AI is asked every bar; a plain hold is a small dot so the actions stand out.
        return { color: c, shape: 'circle', position: 'inBar', text: m.applied ? 'AI' : '', icon: 'AI', size: m.action === 'hold' ? 0.4 : 1 };
      }
      case 'liquidated': return { color: css('--bad'), shape: up ? 'arrowDown' : 'arrowUp', position: up ? 'aboveBar' : 'belowBar', text: 'Liquidated', icon: '✕' };
      default: return { color: num(m.net_usd) >= 0 ? css('--accent') : css('--bad'), shape: up ? 'arrowDown' : 'arrowUp', position: up ? 'aboveBar' : 'belowBar', text: 'Exit', icon: '■' };
    }
  }
  function describe(m, d) {
    if (m.kind === 'ai') {
      const what = m.refused ? `refused by the risk code: ${m.refused}` : m.applied ? 'carried out' : 'no change';
      const verb = `${VERBS[m.action] || m.action}${num(m.close_pct) ? ` ${num(m.close_pct)}%` : ''}${m.stop_price ? `${m.action === 'take_profit' ? ', stop' : ''} to ${usd(num(m.stop_price), d)}` : ''}`;
      return { title: `AI said ${verb}`, sub: `${what}${m.price ? ` · price ${usd(num(m.price), d)}` : ''}`, more: m.reason || '' };
    }
    if (m.kind === 'take_profit') return { title: m.by === 'AI' ? 'AI banked part of the position' : `Take-profit ${m.step} filled`, sub: `at ${usd(num(m.price), d)}${m.net_usd ? ` · ${signed(num(m.net_usd))} after fees` : ''}` };
    if (m.kind === 'stop_moved') return { title: m.text, sub: `stop now at ${usd(num(m.price), d)}` };
    if (m.kind === 'open') return { title: m.text.replace(/ at .*/, ''), sub: `at ${usd(num(m.price), d)}` };
    if (m.kind === 'liquidated') return { title: 'Liquidated', sub: `at ${usd(num(m.price), d)} · the collateral is lost` };
    return { title: `Closed: ${String(m.reason || '').toLowerCase().replace(/_/g, ' ')}`, sub: `at ${usd(num(m.price), d)}${m.net_usd ? ` · ${signed(num(m.net_usd))} on the rest, after fees` : ''}` };
  }

  /** Draw a trade into `box`: the chart, a legend and the timeline. */
  async function mount(box, ref) {
    box.replaceChildren(el('div', 'skel tradeskel'));
    let t;
    try {
      t = await get(`/api/trade?account=${encodeURIComponent(ref.account)}&market=${encodeURIComponent(ref.coin)}&opened=${encodeURIComponent(ref.opened)}`);
    } catch (e) {
      box.replaceChildren(el('p', 'empty', `The chart for this trade is unavailable: ${e.message}`));
      return;
    }
    const d = digits(t.market), step = TF[t.timeframe] || 3600;
    const snap = (iso) => Math.floor(Date.parse(iso) / 1000 / step) * step;
    const chartBox = el('div', 'chart trade'); chartBox.setAttribute('role', 'img');
    chartBox.setAttribute('aria-label', `${t.market} ${t.side} on ${t.timeframe} candles from ${when(t.opened_at)}${t.closed_at ? ` to ${when(t.closed_at)}` : ', still open'}`);
    const legend = el('div', 'legend tradelegend'), list = el('div', 'list timeline');
    box.replaceChildren(chartBox, legend, el('div', 'label', 'What happened, in order'), list,
      el('p', 'note', `${t.timeframe} candles from Kraken. Take-profit lines use the account’s ladder today; the stop moves after TP1 (to about breakeven) and TP2 (to TP1), and when an AI call to tighten it was carried out. AI dots: green right, red wrong, grey neutral or not graded yet.`));
    if (!t.candles.length) { chartBox.replaceChildren(el('p', 'empty', 'No candles for this time yet.')); }
    requestAnimationFrame(() => {
      if (current) { try { current.remove(); } catch { /* gone */ } }
      const chart = LightweightCharts.createChart(chartBox, { autoSize: true, handleScroll: { vertTouchDrag: false },
        layout: { background: { color: 'transparent' }, textColor: css('--muted'), fontFamily: css('--body'), fontSize: 11 },
        grid: { vertLines: { visible: false }, horzLines: { color: css('--line') } }, rightPriceScale: { borderVisible: false },
        timeScale: { borderVisible: false, timeVisible: true, secondsVisible: false }, localization: { priceFormatter: (v) => usd(v, d) } });
      current = chart;
      const s = chart.addCandlestickSeries({ upColor: css('--accent'), downColor: css('--bad'), borderVisible: false, wickUpColor: css('--accent'), wickDownColor: css('--bad'), priceLineVisible: false, lastValueVisible: false });
      s.setData(t.candles.map(([ms, o, h, l, c]) => ({ time: Math.floor(ms / 1000), open: o, high: h, low: l, close: c })));
      const lines = [];
      const line = (price, color, title, style, key) => { if (num(price) == null) return; s.createPriceLine({ price: num(price), color, lineWidth: 1, lineStyle: style, axisLabelVisible: true, title }); lines.push([title, color, key]); };
      line(t.entry, css('--s1'), 'Entry', 0, 'entry');
      line(t.stop, css('--bad'), 'Stop at open', 2, 'stop');
      t.levels.forEach((lv) => line(lv.price, hexA(css('--accent'), 0.9), `TP${lv.step} ${num(lv.at_r)}R`, 1, 'tp'));
      if (t.stop_now != null && Math.abs(num(t.stop_now) - num(t.stop)) > Math.abs(num(t.stop)) * 1e-4) line(t.stop_now, css('--warn'), 'Stop now', 0, 'now');
      line(t.liquidation, hexA(css('--bad'), 0.45), 'Liquidation', 3, 'liq');
      const seen = new Set();
      legend.replaceChildren(...lines.filter(([, , k]) => !seen.has(k) && seen.add(k)).map(([n, c]) => { const x = el('span'), i = el('i'); i.style.background = c; i.style.height = '3px'; x.append(i, n.replace(/ \d+R$/, '').replace(/^TP\d/, 'Take-profits')); return x; }));
      const marks = t.markers.map((m, i) => ({ m, i, time: snap(m.at_utc), ...look(m, t.side) }));
      s.setMarkers(marks.map(({ time, color, shape, position, text, size, i }) => ({ time, color, shape, position, text, size: size ?? 1, id: String(i) })).sort((a, b) => a.time - b.time));
      chart.timeScale().fitContent();
      const rows = drawTimeline(list, marks, d, (mk) => {
        chart.timeScale().setVisibleRange({ from: mk.time - step * 18, to: mk.time + step * 18 });
      });
      chart.subscribeClick((p) => {
        if (!p.time) return;
        const hit = marks.filter((mk) => Math.abs(mk.time - p.time) <= step).sort((a, b) => (a.m.action === 'hold') - (b.m.action === 'hold')).map((mk) => rows[mk.i]);
        rows.forEach((r) => r.classList.remove('on'));
        hit.forEach((r) => r.classList.add('on'));
        hit[0]?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      });
    });
  }
  function drawTimeline(list, marks, d, jump) {
    const rows = [], holds = marks.filter((mk) => mk.m.kind === 'ai' && mk.m.action === 'hold');
    marks.forEach((mk) => {
      const m = mk.m, info = describe(m, d), r = el('button', 'item tl'), ic = el('span', 'tlic', mk.icon), left = el('span');
      ic.style.color = mk.color; ic.style.borderColor = mk.color;
      left.append(el('b', null, info.title), el('span', 'sub', `${when(m.at_utc)} · ${info.sub}`));
      if (info.more) { const more = el('span', 'sub more', info.more); left.append(more); }
      const right = m.kind === 'ai' ? el('span', `num ${GRADE[m.verdict] || 'muted'}`, m.verdict ? `${m.verdict} ${m.move_after || ''}` : 'grading…') : el('span', 'num muted', '');
      const head = el('span', 'row start'); head.append(ic, left);
      r.append(head, right);
      r.addEventListener('click', () => { rows.forEach((x) => x.classList.remove('on')); r.classList.add('on', 'open'); jump(mk); });
      rows[mk.i] = r;
      if (mk.m.kind === 'ai' && mk.m.action === 'hold') r.classList.add('hold');
      list.append(r);
    });
    // Reason: most AI calls are "hold"; they are folded away until asked for.
    if (holds.length) {
      const graded = holds.filter((mk) => mk.m.verdict === 'right' || mk.m.verdict === 'wrong'), right = graded.filter((mk) => mk.m.verdict === 'right').length;
      const t = el('button', 'btn ghost holds', `Show the ${holds.length} AI “hold” calls${graded.length ? ` · ${right} of ${graded.length} graded right` : ''}`);
      t.addEventListener('click', () => { const on = list.classList.toggle('show-holds'); t.textContent = on ? 'Hide the AI “hold” calls' : `Show the ${holds.length} AI “hold” calls`; });
      list.prepend(t);
    }
    if (!marks.length) list.append(el('p', 'empty', 'Nothing recorded for this trade yet.'));
    return rows;
  }

  /** Open a trade in the sheet, wide on a computer. */
  function open(ref) {
    const head = el('div', 'row'), left = el('div', 'row');
    left.append(el('span', 'coin', ref.coin), el('span', `tag ${ref.side}`, `${ref.side === 'short' ? '▼ short' : '▲ long'}${ref.lev ? ` · ${ref.lev.toFixed(1)}x` : ''}`));
    head.append(left);
    if (ref.pnl != null) head.append(el('span', `num ${ref.pnl > 0 ? 'ok' : 'bad'}`, signed(ref.pnl)));
    const sub = el('span', 'muted', `${ref.acct ? `${ref.acct} · ` : ''}opened ${when(ref.opened)}${ref.closed ? ` · held ${span(Date.parse(ref.closed) - Date.parse(ref.opened))}` : ' · still open'}`);
    const box = el('div', 'tradebox');
    openSheet(`${ref.coin} trade on the chart`, head, sub, box);
    $('sheet').classList.add('wide');
    mount(box, ref);
  }

  window.Trade = { open, mount };
})();
