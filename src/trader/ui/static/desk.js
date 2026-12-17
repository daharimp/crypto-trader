/* Trader Desk shell (ADR-037, ADR-067): sections you slide between, the sheet that slides in
   with details, the command menu, toasts, the appearance choice, and the helpers every view
   uses (formatting, sparklines, interactive charts). Read-only: the only request this page
   makes is a GET to this server's /api. */
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    if (tag === 'button') e.type = 'button';
    return e;
  };
  const svg = (tag, attrs) => {
    const e = document.createElementNS('http://www.w3.org/2000/svg', tag);
    Object.entries(attrs || {}).forEach(([k, v]) => e.setAttribute(k, v));
    return e;
  };
  const fmt = (x, d) => Math.abs(Number(x)).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  const bad = (x) => x == null || Number.isNaN(Number(x));
  const usd = (x, d = 2) => (bad(x) ? '—' : (x < 0 ? '−$' : '$') + fmt(x, d));
  const signed = (x, d = 2) => (bad(x) ? '—' : (x >= 0 ? '+$' : '−$') + fmt(x, d));
  const pct = (x, d = 1) => (bad(x) ? '—' : `${x >= 0 ? '+' : '−'}${Math.abs(x).toFixed(d)}%`);
  const compact = (x) => (bad(x) ? '—' : `$${Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 }).format(x)}`);
  const arrow = (x) => (x > 0 ? '▲ ' : x < 0 ? '▼ ' : '');
  const tone = (x) => (x > 0 ? 'ok' : x < 0 ? 'bad' : 'muted');
  const digits = (m) => (['BTC', 'ETH', 'SOL', 'BNB', 'ZEC'].includes(m) ? 2 : 4);
  const span = (ms) => {
    const m = Math.max(0, Math.round(ms / 60000));
    if (m >= 2880) return `${Math.floor(m / 1440)}d ${Math.floor((m % 1440) / 60)}h`;
    return m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m}m`;
  };
  const when = (iso) => (iso ? new Date(iso).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—');
  const stat = (k, v, cls) => { const d = el('div'); d.append(el('div', 'k', k), el('div', `v ${cls || ''}`, v)); return d; };
  const tile = (k, v, cls, sub) => { const d = el('div', 'tile'); d.append(el('div', 'k', k), el('div', `v ${cls || ''}`, v)); if (sub) d.append(el('div', 's', sub)); return d; };
  const meter = (share, label, cls) => {
    const m = el('div', `meter ${cls || ''}`), fill = el('i');
    m.setAttribute('role', 'img'); m.setAttribute('aria-label', label);
    fill.style.width = `${Math.max(0, Math.min(100, share * 100))}%`;
    m.append(fill);
    return m;
  };
  async function get(path) {
    const r = await fetch(path, { cache: 'no-store' });
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || r.status);
    return body;
  }
  const reduced = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

  // ---- a number that counts to its new value instead of jumping ----
  // Reason: views are redrawn into new nodes every refresh, so the last value shown is kept
  // by name; the new number then counts from it.
  const last = {};
  function tween(node, value, format, key) {
    const from = key in last ? last[key] : null;
    last[key] = value;
    if (from == null || value == null || reduced() || from === value) { node.textContent = format(value); return; }
    const t0 = performance.now(), dur = 700;
    const step = (t) => {
      const k = Math.min(1, (t - t0) / dur), e = 1 - (1 - k) ** 3;
      node.textContent = format(from + (value - from) * e);
      if (k < 1 && last[key] === value) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  // ---- a small line of values, for account rows and cards ----
  function spark(values, color, base) {
    const s = svg('svg', { viewBox: '0 0 100 30', preserveAspectRatio: 'none', class: 'spark', 'aria-hidden': 'true' });
    if (!values || values.length < 2) return s;
    const all = base == null ? values : values.concat([base]);
    const lo = Math.min(...all), hi = Math.max(...all), n = values.length - 1;
    const y = (v) => 28 - ((v - lo) / (hi - lo || 1)) * 26;
    const pts = values.map((v, i) => `${((i / n) * 100).toFixed(2)},${y(v).toFixed(2)}`);
    if (base != null) s.append(svg('line', { x1: 0, x2: 100, y1: y(base), y2: y(base), stroke: 'currentColor', 'stroke-opacity': 0.35, 'stroke-dasharray': '2 3', 'vector-effect': 'non-scaling-stroke' }));
    s.append(svg('polyline', { points: `0,30 ${pts.join(' ')} 100,30`, fill: color, 'fill-opacity': 0.12, stroke: 'none' }),
      svg('polyline', { points: pts.join(' '), fill: 'none', stroke: color, 'stroke-width': 1.6, 'vector-effect': 'non-scaling-stroke', 'stroke-linejoin': 'round' }));
    return s;
  }

  // ---- interactive time charts (Lightweight Charts) with a crosshair tooltip ----
  const charts = new Set();
  function chartTheme(c) {
    c.applyOptions({ layout: { background: { color: 'transparent' }, textColor: css('--muted'), fontFamily: css('--body'), fontSize: 11 },
      grid: { vertLines: { visible: false }, horzLines: { color: css('--line') } },
      rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false } });
  }
  /**
   * A time chart in `box`. `series` is [{name, color, points:[{t, v}], base?}]; one series with
   * a base draws green above it and red below it. `fmtV` formats values for the tooltip.
   */
  function timeChart(box, series, fmtV, opts = {}) {
    const chart = LightweightCharts.createChart(box, { autoSize: true, handleScroll: { vertTouchDrag: false },
      crosshair: { mode: 0, vertLine: { labelVisible: false }, horzLine: { visible: false, labelVisible: false } },
      timeScale: { timeVisible: true, secondsVisible: false, fixLeftEdge: true, fixRightEdge: true }, localization: { priceFormatter: opts.axis || fmtV } });
    chartTheme(chart);
    const made = series.map((s) => {
      const data = dedupe(s.points);
      let line;
      if (s.base != null) {
        line = chart.addBaselineSeries({ baseValue: { type: 'price', price: s.base }, lineWidth: 2, priceLineVisible: false, lastValueVisible: false,
          topLineColor: css('--accent'), topFillColor1: hexA(css('--accent'), 0.28), topFillColor2: hexA(css('--accent'), 0.02),
          bottomLineColor: css('--bad'), bottomFillColor1: hexA(css('--bad'), 0.02), bottomFillColor2: hexA(css('--bad'), 0.28) });
        line.createPriceLine({ price: s.base, color: css('--edge'), lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
      } else {
        line = chart.addLineSeries({ color: s.color, lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerRadius: 4 });
        if (opts.zero) line.createPriceLine({ price: 0, color: css('--edge'), lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
      }
      line.setData(data);
      return { s, line };
    });
    chart.timeScale().fitContent();
    const tip = el('div', 'tip'); box.append(tip);
    chart.subscribeCrosshairMove((p) => {
      if (!p.time || !p.point || p.point.x < 0) { tip.classList.remove('on'); return; }
      tip.replaceChildren();
      made.forEach(({ s, line }) => {
        let d = null; p.seriesData.forEach((v, k) => { if (k === line) d = v; }); if (!d) return;
        const r = el('div', 'r'), key = el('i'); key.style.background = s.base != null ? css(d.value >= s.base ? '--accent' : '--bad') : s.color;
        const b = el('b', null, fmtV(d.value));
        if (made.length > 1) { r.append(key, b, el('span', 'muted', s.name)); tip.append(r); } else tip.append(b);
        if (s.base != null) tip.append(el('span', d.value >= s.base ? 'ok' : 'bad', `${signed(d.value - s.base)} vs start`));
      });
      tip.append(el('div', 'muted', new Date(p.time * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })));
      const w = box.clientWidth, x = p.point.x + 14 + 170 > w ? p.point.x - 184 : p.point.x + 14;
      tip.style.left = `${Math.max(0, x)}px`; tip.style.top = '8px'; tip.classList.add('on');
    });
    const handle = { chart, made, box, range(sec) {
      const all = made.flatMap((m) => m.line.data().map((d) => d.time)); if (!all.length) return;
      const last = Math.max(...all);
      if (!sec) chart.timeScale().fitContent(); else chart.timeScale().setVisibleRange({ from: last - sec, to: last });
    } };
    charts.add(handle);
    return handle;
  }
  function dropChart(h) { if (!h) return; try { h.chart.remove(); } catch { /* already gone */ } charts.delete(h); }
  const dedupe = (points) => {
    const m = new Map();
    points.forEach((p) => { if (p.v != null && !Number.isNaN(p.t)) m.set(Math.floor(p.t / 1000), p.v); });
    return [...m.entries()].sort((a, b) => a[0] - b[0]).map(([time, value]) => ({ time, value }));
  };
  function hexA(hex, a) {
    const h = hex.replace('#', ''); if (h.length !== 6) return hex;
    return `rgba(${parseInt(h.slice(0, 2), 16)}, ${parseInt(h.slice(2, 4), 16)}, ${parseInt(h.slice(4, 6), 16)}, ${a})`;
  }

  // ---- sections: swipe, arrow keys, or tap a name ----
  const pager = $('pager'), ink = $('ink');
  const tabs = [...$('tabs').querySelectorAll('button')], dots = [...$('dots').children];
  const names = tabs.map((b) => b.dataset.page), pageListeners = [];
  let page = -1, target = null, settle = 0;
  function placeInk() {
    const b = tabs[page]; if (!b) return;
    ink.style.width = `${b.offsetWidth - 16}px`; ink.style.transform = `translateX(${b.offsetLeft + 8}px)`;
  }
  function mark(i) {
    if (i === page) return;
    page = i;
    tabs.forEach((b, k) => { if (k === i) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current'); });
    dots.forEach((d, k) => d.classList.toggle('on', k === i));
    placeInk(); tabs[i].scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: reduced() ? 'auto' : 'smooth' });
    try { history.replaceState(null, '', `#${names[i]}`); } catch { /* sandboxed page: no address bar to update */ }
    pageListeners.forEach((f) => f(names[i]));
  }
  function go(i, smooth = true) {
    const n = Math.max(0, Math.min(names.length - 1, typeof i === 'string' ? names.indexOf(i) : i));
    // Reason: while a tap slides across several sections, scroll events from the ones in
    // between must not move the marker back.
    target = n; clearTimeout(settle); settle = setTimeout(() => { target = null; }, 900);
    pager.scrollTo({ left: n * pager.clientWidth, behavior: smooth && !reduced() ? 'smooth' : 'auto' });
    mark(n);
  }
  pager.addEventListener('scroll', () => {
    const i = Math.round(pager.scrollLeft / pager.clientWidth);
    if (target != null) { if (i === target) target = null; return; }
    mark(i);
  }, { passive: true });
  tabs.forEach((b, i) => b.addEventListener('click', () => go(i)));
  addEventListener('resize', () => { pager.scrollTo({ left: page * pager.clientWidth, behavior: 'auto' }); placeInk(); });
  document.fonts?.ready.then(placeInk);

  // ---- the sheet ----
  const sheet = $('sheet'), sheetBody = $('sheetBody'), background = [$('side'), $('tabs'), pager];
  let lastFocus = null;
  function openSheet(label, ...nodes) {
    sheetBody.replaceChildren(...nodes);
    sheet.classList.remove('wide');
    sheet.setAttribute('aria-label', label);
    lastFocus = document.activeElement;
    document.body.classList.add('sheet-open');
    sheet.inert = false; background.forEach((n) => { n.inert = true; });
    $('sheetClose').focus();
  }
  function closeSheet() {
    if (!document.body.classList.contains('sheet-open')) return;
    document.body.classList.remove('sheet-open');
    sheet.inert = true; background.forEach((n) => { n.inert = false; });
    lastFocus?.focus?.();
  }
  $('sheetClose').addEventListener('click', closeSheet);
  $('scrim').addEventListener('click', () => { closeSheet(); closePalette(); });

  // ---- command menu (⌘K or /) ----
  const palette = $('palette'), pInput = $('paletteInput'), pList = $('paletteList'), commands = [];
  let pSel = 0, pShown = [];
  function addCommands(list) { commands.push(...list); }
  function paintPalette() {
    const q = pInput.value.trim().toLowerCase();
    pShown = commands.filter((c) => !q || `${c.name} ${c.group}`.toLowerCase().includes(q)).slice(0, 30);
    pSel = Math.min(pSel, Math.max(0, pShown.length - 1));
    pList.replaceChildren(...pShown.map((c, i) => {
      const b = el('button'); b.setAttribute('role', 'option'); b.setAttribute('aria-selected', String(i === pSel));
      b.append(el('b', null, c.name), el('span', null, c.group));
      b.addEventListener('click', () => { closePalette(); c.run(); });
      b.addEventListener('mousemove', () => { if (pSel !== i) { pSel = i; paintPalette(); } });
      return b;
    }));
    if (!pShown.length) pList.append(el('p', 'empty', 'Nothing matches.'));
  }
  function openPalette() {
    if (document.body.classList.contains('palette-open')) return;
    lastFocus = document.activeElement; pInput.value = ''; pSel = 0; paintPalette();
    document.body.classList.add('palette-open'); palette.inert = false; background.forEach((n) => { n.inert = true; });
    pInput.focus();
  }
  function closePalette() {
    if (!document.body.classList.contains('palette-open')) return;
    document.body.classList.remove('palette-open'); palette.inert = true; background.forEach((n) => { n.inert = false; });
    lastFocus?.focus?.();
  }
  pInput.addEventListener('input', () => { pSel = 0; paintPalette(); });
  pInput.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') { pSel = Math.min(pShown.length - 1, pSel + 1); paintPalette(); e.preventDefault(); }
    if (e.key === 'ArrowUp') { pSel = Math.max(0, pSel - 1); paintPalette(); e.preventDefault(); }
    if (e.key === 'Enter' && pShown[pSel]) { const c = pShown[pSel]; closePalette(); c.run(); }
  });
  palette.addEventListener('click', (e) => { if (e.target === palette) closePalette(); });
  $('paletteBtn').addEventListener('click', openPalette);
  addCommands(tabs.map((b, i) => ({ name: b.textContent, group: 'Section', run: () => go(i) })));

  // ---- toasts ----
  function toast(text, kind) {
    const t = el('div', `toast ${kind || ''}`, text); $('toasts').append(t);
    setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 320); }, 6000);
  }

  // ---- keys ----
  const refreshers = [];
  document.addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openPalette(); return; }
    if (e.key === 'Escape') { closeSheet(); closePalette(); return; }
    if (document.body.classList.contains('sheet-open') || document.body.classList.contains('palette-open') || e.altKey || e.metaKey || e.ctrlKey) return;
    if (e.target.closest?.('input, select, textarea, #chart, .chart')) return;
    if (e.key === '/') { e.preventDefault(); openPalette(); }
    if (e.key.toLowerCase() === 'r') refreshers.forEach((f) => f());
    if (e.key === 'ArrowRight') { go(page + 1); e.preventDefault(); }
    if (e.key === 'ArrowLeft') { go(page - 1); e.preventDefault(); }
  });
  $('refreshBtn').addEventListener('click', () => refreshers.forEach((f) => f()));

  // ---- appearance ----
  const LOOKS = [['auto', 'Auto', 'Follows your phone or Mac'], ['light', 'Light', 'Always light'],
    ['dark', 'Dark', 'Always dark'], ['clock', 'Day and night', 'Light 7am to 7pm, dark after']];
  function lookSheet() {
    const box = el('div', 'options'); box.setAttribute('role', 'group'); box.setAttribute('aria-label', 'Appearance');
    const paint = () => box.querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.v === Look.mode)));
    LOOKS.forEach(([v, name, note]) => {
      const b = el('button'); b.dataset.v = v; b.append(el('b', null, name), el('span', null, note));
      b.addEventListener('click', () => { Look.set(v); paint(); });
      box.append(b);
    });
    paint();
    openSheet('Appearance', el('h2', null, 'Appearance'), box,
      el('p', 'note', 'Saved in this browser only. Auto uses your device setting, which can itself switch at sunset.'));
  }
  $('lookBtn').addEventListener('click', lookSheet);
  addCommands(LOOKS.map(([v, name]) => ({ name: `${name} appearance`, group: 'Appearance', run: () => Look.set(v) })));
  Look.onChange(() => charts.forEach((h) => { chartTheme(h.chart); h.repaint?.(); }));

  window.Desk = {
    $, css, el, svg, usd, signed, pct, compact, arrow, tone, digits, span, when, stat, tile, meter, get,
    tween, spark, timeChart, dropChart, hexA, toast, addCommands, openPalette,
    go, openSheet, closeSheet, get page() { return names[page]; },
    onPage(f) { pageListeners.push(f); },
    onRefresh(f) { refreshers.push(f); },
    refreshNow() { refreshers.forEach((f) => f()); },
    live: false,
    start() { const i = names.indexOf(location.hash.slice(1)); go(i < 0 ? 0 : i, false); },
  };
})();
