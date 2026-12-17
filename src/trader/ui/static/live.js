/* Trader Desk live updates (ADR-079): the server pushes each new open, take-profit, close
   and AI call as the bots write it; the page shows a pop-up and refreshes at once. Without
   the stream (too many open pages, or an old server) the page keeps its minute refresh.
   Read-only: an EventSource is a GET to /api/stream. */
(() => {
  'use strict';
  const { $, signed, toast } = Desk;
  const NAMES = { main: 'Leverage', degen: 'Degen', 'spot-perps': 'Spot-perps', 'main-500': '$500 leverage', 'degen-500': '$500 degen', 'spot-perps-500': '$500 spot-perps' };
  const VERBS = { take_profit: 'banked part', tighten_stop: 'tightened the stop', close: 'closed', enter: 're-entered', skip: 'skipped an entry' };
  const num = (x) => (x == null || Number.isNaN(Number(x)) ? null : Number(x));
  let soon = 0;

  function say(e) {
    const who = NAMES[e.account] || e.account, coin = e.market || '';
    const net = num(e.pnl_usd) != null && num(e.fees_usd) != null ? num(e.pnl_usd) - num(e.fees_usd) : null;
    switch (e.event) {
      case 'OPENED': return [`${who}: opened ${coin} ${e.side} at ${e.entry}`, ''];
      case 'TAKE_PROFIT': return [`${who}: ${coin} ${e.step === 'AI' ? 'AI banked part' : `take-profit ${e.step}`} ${net == null ? '' : signed(net)}`, ''];
      case 'CLOSED': return [`${who}: ${coin} ${e.side} closed (${String(e.reason || '').toLowerCase().replace(/_/g, ' ')}) ${net == null ? '' : signed(net)}`, net != null && net < 0 ? 'bad' : ''];
      case 'LIQUIDATED': return [`${who}: ${coin} ${e.side} was liquidated`, 'bad'];
      case 'DAY_HALTED': return [`${who}: stopped for the day (daily loss limit)`, 'bad'];
      case 'AI_DECISION':
        // Reason: holds and refusals happen every bar; only calls the bot carried out pop up.
        return e.applied && VERBS[e.action] ? [`${who}: AI ${VERBS[e.action]} on ${coin}`, ''] : null;
      default: return null;
    }
  }
  function connect() {
    if (!window.EventSource) return;
    const es = new EventSource('/api/stream');
    es.addEventListener('hello', () => { Desk.live = true; document.body.classList.add('live'); $('subText').title = 'Live: new trades and AI calls arrive as they happen'; });
    es.onmessage = (msg) => {
      let body; try { body = JSON.parse(msg.data); } catch { return; }
      (body.events || []).slice(-4).forEach((e) => { const s = say(e); if (s) toast(s[0], s[1]); });
      // Reason: several lines land together at a bar close; refresh once, after they settle.
      clearTimeout(soon); soon = setTimeout(() => Desk.refreshNow(), 1500);
    };
    es.onerror = () => {
      Desk.live = false; document.body.classList.remove('live');
      // Reason: a refused stream (503) closes for good; try again in a minute.
      if (es.readyState === EventSource.CLOSED) setTimeout(connect, 60000);
    };
  }
  connect();
})();
