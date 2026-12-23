# Changelog

## [Unreleased] - V2

### #15 Freeze the v1.0.0 baseline and compiler regression fixtures

- Added captured profile, query result and expected report fixtures for the three reference datasets.
- Added `tests/test_v1_regression.py`, which detects broken measures and visual bindings without LLM calls or data files.
- Added `scripts/capture_v1_fixtures.py` and `docs/v2/baseline.md`.
