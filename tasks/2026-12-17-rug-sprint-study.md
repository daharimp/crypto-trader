# 2026-12-17: Rug sprint study and wallet watch (ADR-079)

Owner asked (Dec 17): better wallet monitoring, rug filtering, and a quick 2x-3x strategy for
coins that look like rugs. Paper only.

- [x] Shadow study of quick trades on safety-skipped coins, 24 variants, in the Moonbot summary
- [x] Rug profile: how high rugs go and how fast they die
- [x] Recorder reads held coins' trades every 3 minutes; Moonbot journals WALLET_ALERT
- [ ] Owner picks quick-lane values (or none) from the study; then build the paper lane
- [ ] Owner decides whether WALLET_ALERT should close a position
