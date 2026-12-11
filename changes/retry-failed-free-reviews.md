### Fixed
- Free trade reviews: a review that fails (provider error, timeout) is tried again on a later
  pass, up to 3 attempts 90 minutes apart, within the daily request budget (ADR-058).
