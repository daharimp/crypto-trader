### Changed
- Moonbot v5 (paper) buys only pools of at least $300,000; the v4 run is archived and a new one
  starts (UD-50, ADR-103).
- Moonbot-500 is retired: the watchdog's new `retire.sh` archives its run with checksums, then stops
  and removes its container. The dashboard keeps its final account.
- Wallet-follow's rules are frozen until the pass-or-stop review on 2027-02-28; nothing in its
  behaviour changes.
