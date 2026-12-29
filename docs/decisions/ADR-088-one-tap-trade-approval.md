# ADR-088: One-tap trade approval (hybrid human + AI), paper first

- Status: accepted (paper)
- Date: 2026-12-17
- Owner request: 2026-12-17 19:58 UTC, thread "Add one-tap trade approval for the user":
  "the user will be able to, in the touch of a button, decide based on a quick rundown and
  analysis of what you're trying to do if they would like to take the trade or not ... a
  hybrid approach". Timeout rule, 20:00 UTC: "let ai take it if confidence level is at a
  certain level which user can adjust". Channel, 20:58 UTC: "lets do telegram?".

## Decision

1. **Per account, optional.** `configs/approvals.yaml` lists the accounts whose new entries
   wait for a tap. First: `main-hybrid`, a copy of main (same `jupiter.yaml`, own run and AI
   budget), so main keeps running on full AI and the two can be compared.
2. **Only entries wait.** The trend rule's entries, reversal flips and full-authority AI opens
   on the newest bar become proposals. Closes, take-profits, AI exits and stop moves never wait:
   they only lower risk. A catch-up bar after downtime proposes nothing.
3. **The code keeps the last word on risk.** A proposal carries a dry run of the account's own
   sizing, stop and ladder (on a copy of the account). A tap can only take or skip; it never
   resizes, widens or removes a stop. Every trade keeps its stop (owner rule). An open the risk
   check refuses is journaled as before and never proposed.
4. **Stale setups expire.** A proposal waits `wait_minutes` (20 on main-hybrid), never past the
   next bar's close; a new bar drops leftovers (`stale`). It is dropped even after Take when the
   price is more than `max_drift_r` (0.5) stop distances from the proposed entry (`drifted`).
5. **Timeout.** An unanswered proposal opens when the AI's confidence is at least the threshold
   (70 by default; set on the page, with `/threshold N` in Telegram, or in the config; 101 =
   never), else it is skipped. The AI now gives `confidence` 0-100 (chance of TP1 before the
   stop) on each entry it lets open and each `open`; without one the setup score (ADR-054) x 100
   is used; with neither it is skipped.
6. **Channels.** Telegram bot (inline Take/Skip buttons; the server only calls out; one reader,
   in the `approvals` service, obeys only `TELEGRAM_CHAT_ID`); ntfy action buttons when
   `APPROVALS_BASE_URL` points at the page on the tailnet; and the page itself
   (`approvals` service, `127.0.0.1:8788`, Tailscale serve `/approve`). The dashboard stays
   read-only (ADR-026). Every bot alert also goes to Telegram once it is set up.
7. **Files.** The bot owns `data/approvals/<account>.json`; the page and the Telegram reader
   write only `answers/<account>/<id>.json` (checked against the proposal's token) and
   `settings/<account>.json`. Journal: `APPROVAL_PROPOSED`, `APPROVAL_DECIDED` (outcome
   `taken`, `skipped`, `auto_taken`, `auto_skipped`, `drifted`, `stale`, `refused`), without
   the token.

## Consequences

- Grading: compare main-hybrid with main from the journal (taken vs skipped proposals, what
  each would have done), and check whether the AI's confidence is calibrated before trusting
  the auto-take threshold with real money.
- For live trading this is the natural extra gate; the threshold default for live is the
  owner's call then.
- `session.py` and `simulator.py` were already over 500 lines; the new logic lives in
  `approval_gate.py` and `approvals.py`.

## Amendment 2026-12-18: adjustable wait

Owner, 2026-12-18 04:47 UTC: "i dont think it should wait i should be able to adjust how long it
waits or if it waits at all". Telegram `/wait N` stores the wait in `settings/<account>.json`
(0 to 240 minutes, always kept under one bar). `/wait 0` means no wait: each proposal is decided
in the same cycle by the confidence threshold, at that bar's fill price, and the owner gets one
message saying whether it opened or was skipped, with the rundown. `/settings` shows the
current wait, threshold and pending count. The config value (20) is the default.

2026-12-29: a no-wait trade opens at the same moment and price as a normal order, so its first
bar is checked on the full high and low (stop, take-profits, liquidation). A tapped trade, which
fills partway through a bar, is still marked on that bar's close only.
