# ADR-061: A four-AI panel makes the AI step's calls

- **Status:** Accepted (2026-12-11, owner: "another AI to challenge that AI, then a third to
  look at potential political/fundamental analysis and then a 4th to synthesize/orchestrate";
  owner bought the one-time OpenRouter credit for 1,000 free requests a day; paper only)
- **Context:** ADR-059 asks one free model per decision. One model has no check on its own
  reasoning and sees only prices.
- **Decision:**
  1. `trader.perps.ai_panel.make_ask` wraps the AI step's request: the decider (ADR-059
     models) proposes; a challenger from another model family argues against every acting
     call and rates each objection 0-3; a macro analyst reads GDELT's last-24h headlines on
     crypto with regulation, rates, war, sanctions, ETFs or hacks plus the Crypto Fear & Greed
     index (`trader.perps.ai_news`, both free and keyless) and writes a regime view
     (risk_on / neutral / risk_off) cached at `data/state/ai-macro.json` for every account
     (refreshed every hour, owner's choice); the orchestrator gives the final calls.
  2. The final calls pass the same code checks as before (ADR-059): only risk-lowering calls
     apply. If the orchestrator fails the decider's answer stands; if the decider fails
     nothing applies. A missing news source only means no fresh macro view.
  3. Settings in `configs/assistant.yaml` (`ai_trade_decisions.panel`): on, on every
     decision (`panel_on: always`; `acting` skips the panel when the decider only holds).
     Budgets for 1,000 a day: main 80, degen 200, spot-perps 80, top10 200, reviews 100.
  4. The panel's final calls are graded by the ADR-060 loop like any other.
  5. Same day: an account without a ladder (spot-perps) had no first stop, so the AI step
     never asked about its winners. One R is now the distance to the stop the account
     enforces when no first stop was recorded.
- **Consequences:** A decision costs up to 3 requests plus a macro refresh. Headlines are
  short, possibly stale and free-model analysis of them is weak evidence; the grading loop
  and the daily review judge whether the macro view helps. The models' journaled name says
  which roles answered (`panel: decider ..., challenger ..., orchestrator ...`).
