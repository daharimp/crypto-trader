"""The one-tap approval page (ADR-088): one self-contained HTML document, no external assets.

Every value from the approval files (which hold model-written text) reaches the page only
through ``textContent`` or ``value``; the script never builds HTML from data.
"""

from __future__ import annotations

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark light">
<title>Approve trades · paper</title>
<style>
:root { --bg:#0e1116; --card:#171b22; --line:#262c36; --ink:#e6e9ef; --mute:#8b93a1;
  --long:#2fbf71; --short:#ef5a5a; --warn:#e0a63a; --accent:#5aa2ff; }
@media (prefers-color-scheme: light) { :root { --bg:#f5f6f8; --card:#fff; --line:#dde1e7;
  --ink:#151a21; --mute:#5d6673; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--ink);
  font:16px/1.4 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  padding: max(12px, env(safe-area-inset-top)) 12px 40px; }
main { max-width: 640px; margin: 0 auto; }
h1 { font-size: 1.25rem; margin: 4px 0 2px; }
h2 { font-size: 1.05rem; margin: 22px 0 8px; }
h3 { font-size: .95rem; margin: 16px 0 6px; color: var(--mute); font-weight: 600; }
.muted { color: var(--mute); font-size: .85rem; }
.card { background:var(--card); border:1px solid var(--line); border-radius:14px;
  padding:14px; margin:10px 0; }
.head { display:flex; align-items:baseline; gap:8px; flex-wrap:wrap; }
.side { font-weight:800; letter-spacing:.04em; }
.side.long { color: var(--long); } .side.short { color: var(--short); }
.mkt { font-size:1.2rem; font-weight:700; }
.count { margin-left:auto; font-variant-numeric: tabular-nums; color: var(--warn);
  font-weight:700; }
dl { display:grid; grid-template-columns: max-content 1fr; gap:4px 12px; margin:10px 0; }
dt { color: var(--mute); font-size:.85rem; } dd { margin:0; font-variant-numeric: tabular-nums; }
.why { margin:8px 0; white-space: pre-wrap; }
.against { margin:8px 0; white-space: pre-wrap; color: var(--warn); }
.timeout { margin:8px 0; font-size:.9rem; }
.btns { display:grid; grid-template-columns:1fr 1fr; gap:10px; margin-top:12px; }
button { font:inherit; border:0; border-radius:12px; padding:16px 10px; font-weight:800;
  font-size:1.1rem; cursor:pointer; }
button:disabled { opacity:.5; }
.take { background: var(--long); color:#04130a; }
.skip { background: var(--line); color: var(--ink); }
.save { background: var(--accent); color:#04101f; padding:10px 18px; font-size:1rem; }
.thr { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.thr input[type=range] { flex:1 1 160px; }
.thr input[type=number] { width:5.5em; font:inherit; padding:6px; border-radius:8px;
  border:1px solid var(--line); background:var(--bg); color:var(--ink); }
.row { display:flex; gap:8px; justify-content:space-between; padding:8px 0;
  border-top:1px solid var(--line); font-size:.9rem; }
.row:first-child { border-top:0; }
.out { font-weight:700; }
.msg { min-height:1.2em; font-size:.85rem; color: var(--warn); }
a { color: var(--accent); }
</style>
</head>
<body>
<main>
  <h1>Approve trades</h1>
  <p class="muted">Paper only. Take opens the proposed trade at the price then, with the
    account's own size and stop; Skip drops it. The bot picks your tap up within a minute.
    <a href="/">Dashboard</a></p>
  <p class="msg" id="msg" role="status"></p>
  <div id="accounts"><p class="muted">Loading…</p></div>
  <p class="muted" id="updated"></p>
</main>
<script>
(() => {
  'use strict';
  // Reason: the page may be served at / or under /approve/ (Tailscale may or may not strip
  // the prefix); every request goes relative to where the page itself lives.
  const base = location.pathname.replace(/\\/(index\\.html)?$/, '') + '/';
  const SOURCES = { rule: 'trend rule', flip: 'reversal flip', ai_open: 'AI open' };
  const OUTCOMES = { taken: 'taken (your tap)', skipped: 'skipped (your tap)',
    auto_taken: 'opened on its own', auto_skipped: 'skipped on its own',
    drifted: 'dropped: price ran off', stale: 'dropped: stale', refused: 'refused by risk check' };
  const $ = (id) => document.getElementById(id);
  let timers = [];
  let editing = false;

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  }
  function say(text) { $('msg').textContent = text || ''; }
  function hhmm(iso) {
    const d = new Date(iso);
    if (isNaN(d)) return String(iso || '');
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }
  function left(iso) {
    const ms = new Date(iso) - Date.now();
    if (!(ms > 0)) return 'deciding…';
    const s = Math.floor(ms / 1000);
    return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0') + ' left';
  }
  function money(v) { return v === null || v === undefined || v === '' ? '–' : '$' + v; }

  async function post(path, params) {
    const q = new URLSearchParams(params).toString();
    const r = await fetch(base + path + '?' + q, { method: 'POST', cache: 'no-store' });
    return r.ok;
  }

  function addRow(dl, name, value) {
    if (value === null || value === undefined || value === '') return;
    dl.append(el('dt', '', name), el('dd', '', value));
  }

  function card(acct, p, threshold) {
    const c = el('div', 'card');
    const head = el('div', 'head');
    const side = String(p.side || '').toLowerCase();
    head.append(el('span', 'side ' + (side === 'short' ? 'short' : 'long'), side.toUpperCase()),
      el('span', 'mkt', p.market), el('span', 'muted', '@ ' + p.price));
    const count = el('span', 'count', left(p.expires_at));
    head.append(count);
    timers.push(() => { count.textContent = left(p.expires_at); });
    c.append(head);
    const dl = el('dl');
    addRow(dl, 'Stop', p.stop_price);
    addRow(dl, 'Take-profits', (p.take_profits || []).join(' / '));
    if (p.collateral_usd) addRow(dl, 'Collateral', money(p.collateral_usd) +
      (p.leverage ? ' at ' + p.leverage + 'x' : '') +
      (p.size_usd ? ' (size ' + money(p.size_usd) + ')' : ''));
    addRow(dl, 'Risk', p.risk_usd ? '~' + money(p.risk_usd) : null);
    const conf = p.confidence === null || p.confidence === undefined ? '?' : p.confidence;
    addRow(dl, 'Confidence', conf + '/100 (' + (p.confidence_source || 'none') + ')');
    addRow(dl, 'Setup score', p.setup_score);
    addRow(dl, 'From', SOURCES[p.source] || p.source);
    addRow(dl, 'Expires', hhmm(p.expires_at));
    c.append(dl);
    if (p.reason) c.append(el('p', 'why', 'Why: ' + p.reason));
    if (p.challenge) c.append(el('p', 'against', 'Against: ' + p.challenge));
    const goes = p.confidence !== null && p.confidence !== undefined && threshold <= 100 &&
      p.confidence >= threshold;
    c.append(el('p', 'timeout muted', 'No answer by ' + hhmm(p.expires_at) + ': ' +
      (goes ? 'it opens on its own' : 'it is skipped') + ' (threshold ' +
      (threshold > 100 ? 'never' : threshold) + ').'));
    const btns = el('div', 'btns');
    const take = el('button', 'take', 'Take');
    const skip = el('button', 'skip', 'Skip');
    take.type = skip.type = 'button';
    for (const [b, action] of [[take, 'take'], [skip, 'skip']]) {
      b.addEventListener('click', async () => {
        take.disabled = skip.disabled = true;
        try {
          const ok = await post('api/answer', { account: acct, id: p.id, token: p.token, action });
          say(ok ? (action === 'take' ? 'Taken: ' : 'Skipped: ') + p.market +
            '. The bot acts on it within a minute.' : 'Not recorded: it was already decided.');
        } catch (e) { say('Could not reach the server.'); }
        load();
      });
    }
    btns.append(take, skip);
    c.append(btns);
    return c;
  }

  function thresholdBox(acct, threshold) {
    const box = el('div', 'card');
    box.append(el('h3', '', 'Open on its own when confidence is at least'));
    const row = el('div', 'thr');
    const range = el('input'); range.type = 'range'; range.min = '0'; range.max = '100';
    const num = el('input'); num.type = 'number'; num.min = '0'; num.max = '100';
    num.setAttribute('aria-label', 'Threshold');
    const never = el('input'); never.type = 'checkbox'; never.id = 'never-' + acct;
    const lab = el('label', '', ' never'); lab.htmlFor = never.id; lab.prepend(never);
    const set = (v) => {
      never.checked = v > 100;
      range.value = num.value = String(v > 100 ? 100 : v);
      range.disabled = num.disabled = never.checked;
    };
    set(threshold);
    for (const i of [range, num, never]) i.addEventListener('focus', () => { editing = true; });
    range.addEventListener('input', () => { num.value = range.value; });
    num.addEventListener('input', () => { range.value = num.value; });
    never.addEventListener('change', () => { range.disabled = num.disabled = never.checked; });
    const save = el('button', 'save', 'Save'); save.type = 'button';
    save.addEventListener('click', async () => {
      const v = never.checked ? 101 : Number(num.value);
      if (!Number.isInteger(v) || v < 0 || v > 101) { say('Pick a whole number 0-100.'); return; }
      save.disabled = true;
      try {
        const ok = await post('api/threshold', { account: acct, value: v });
        const what = v > 100 ? 'never opens on its own' : 'opens on its own at ' + v + '+';
        say(ok ? 'Saved: ' + what + ' for ' + acct + '.' : 'Not saved.');
      } catch (e) { say('Could not reach the server.'); }
      editing = false;
      load();
    });
    row.append(range, num, lab, save);
    box.append(row);
    box.append(el('p', 'muted',
      '0 opens everything with a confidence; never: only your tap opens a trade.'));
    return box;
  }

  function recentList(items) {
    const box = el('div', 'card');
    if (!items.length) { box.append(el('p', 'muted', 'Nothing decided yet.')); return box; }
    for (const p of items.slice().reverse()) {
      const r = el('div', 'row');
      const what = String(p.side || '').toUpperCase() + ' ' + p.market + ' @ ' + p.price;
      const left = el('span', '', what);
      const right = el('span', 'out', (OUTCOMES[p.outcome] || p.outcome || '?') +
        (p.fill_price ? ' · fill ' + p.fill_price : ''));
      const when = el('span', 'muted', hhmm(p.decided_at || p.created_at));
      r.append(left, right, when);
      box.append(r);
      if (p.note) box.append(el('p', 'muted', p.note));
    }
    return box;
  }

  function render(state) {
    timers = [];
    const root = $('accounts');
    root.replaceChildren();
    const accounts = state.accounts || [];
    if (!accounts.length) root.append(el('p', 'muted', 'No account has approval on yet.'));
    for (const a of accounts) {
      root.append(el('h2', '', a.account));
      const pending = a.pending || [];
      if (!pending.length) root.append(el('p', 'muted', 'No trade waiting for you.'));
      for (const p of pending) root.append(card(a.account, p, a.threshold));
      root.append(thresholdBox(a.account, a.threshold));
      root.append(el('h3', '', 'Recent'));
      root.append(recentList(a.recent || []));
    }
    $('updated').textContent =
      'Updated ' + new Date().toLocaleTimeString() + ' · refreshes every 20 s';
  }

  async function load() {
    try {
      const r = await fetch(base + 'api/state', { cache: 'no-store' });
      if (!r.ok) throw new Error(String(r.status));
      render(await r.json());
    } catch (e) { say('Could not load the proposals (' + e.message + ').'); }
  }

  setInterval(() => { for (const t of timers) t(); }, 1000);
  // Reason: a refresh while the owner moves the slider would throw the edit away.
  setInterval(() => { if (!editing) load(); }, 20000);
  load();
})();
</script>
</body>
</html>
"""
