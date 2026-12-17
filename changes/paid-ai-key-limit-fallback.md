### Fixed
- When OpenRouter refuses paid models (key spend limit or no credit), AI calls now fall back
  to the free model at once and stay on it for an hour, instead of every call failing (ADR-086).
