# V2 baseline: v1.0.0

Recorded 2026-12-22 for issue #15.

## Commit and tag

| Item | Value |
|---|---|
| Tag | `v1.0.0` (unchanged) |
| Tag commit | `764883afa1251fe072c8affe444771a51abac71e` |
| Implementation checkout | `441bb510e08898b3ff83b297954668999ed53d99` (base of `v2-15-baseline-regression`) |

The checks below ran on the implementation checkout, not on a checkout of the tag itself.

## Supported LLM configuration

Defined in `agent/llm_client.py`; the provider is selected with `LLM_PROVIDER`.

| Provider | Primary model (override) | Fallback model |
|---|---|---|
| Gemini | `gemini-3.5-flash` (`GEMINI_MODEL`) | `gemini-3.1-pro` |
| Mistral | `mistral-large-latest` (`MISTRAL_MODEL`) | `mistral-medium-latest` |

No live provider call was made for this baseline.

## Dependency versions

| Package | Pinned in `requirements.txt` | Used for this run |
|---|---|---|
| Python | 3.10 to 3.12 | 3.12.0 |
| langgraph | 1.2.14 | 1.2.5 |
| google-genai | 2.28.0 | 2.10.0 |
| mistralai | 3.1.0 | 2.5.0 |
| pandas | ~=2.2 | 3.0.3 |
| numpy | ~=2.2 | 2.4.6 |
| pydantic | 2.13.5 | 2.13.4 |
| pytest | ~=9.1 | 9.1.1 |

The run environment differs from the pins. A run against the exact pinned set was not run.

## Commands

```bash
pip install -r requirements.txt
python run_agent.py --input data/raw/chinook.csv --output output/chinook_report   # needs an API key
pip install -r requirements-demo.txt && streamlit run app.py                      # key-free demo
python -m pytest -q
python scripts/capture_v1_fixtures.py                                             # recapture fixtures
```

## Fixtures and provenance

| Files | Source |
|---|---|
| `tests/fixtures/kpis/<dataset>_kpis.json` | Committed v1 KPI specs. Chinook and Online Retail are historical AI output with unrecorded provider; HR Analytics is a reconstruction (see `evidence/v1/README.md`). |
| `tests/fixtures/v1_baseline/<dataset>.json` | Profile and executed query results, captured 2026-12-22 by the key-free profiler and SQLite executor. Result rows are truncated to 5; `row_count` keeps the full count. |
| `tests/fixtures/v1_baseline/<dataset>.expected.json` | Pointers, pages, visual bindings, measure DAX, columns and source file name compiled from the above. |

Full reference data is in `data/raw/` of this repository (`chinook.csv`, `online_retail.csv`, `hr_analytics.csv`). `python scripts/prepare_chinook.py` rebuilds the Chinook CSV. The regression tests do not read the data files.

Recapturing overwrites the expected files, so review their diff before committing.

## Check results

| Check | Result |
|---|---|
| Full suite before this change | 265 passed, 3 skipped |
| Full suite with this change | 289 passed, 3 skipped |
| `run_agent.py` workflow with mocked LLM (`tests/test_graph.py`, `tests/test_end_to_end.py`) | 21 passed |
| `run_agent.py` with a live provider | not run (no API keys) |
| Key-free profiler, executor and compiler on all three datasets | 5 of 5 queries passed per dataset, no errors |

No failures to document from the checks that ran.

## Power BI Desktop

Open and Refresh of the three reference reports: **not run** for this baseline. No version or screenshots were recorded.

Historical evidence only: `docs/verification_record.md` records that on 15 October 2026 a repaired fictional 12-row sample (not one of the three reference reports) was opened and refreshed in Desktop. Screenshots under `assets/` illustrate earlier recorded runs and are not new verification.

### Pending manual checklist

Generate each project with `streamlit run app.py`, or with `demo_core.run_demo("<dataset>")`, then:

- [ ] Record the Power BI Desktop version.
- [ ] Chinook: open, Refresh, cache warning clears, Total Revenue is 2328.60, Average Tracks per Invoice is 5.44, screenshot.
- [ ] Online Retail: open, Refresh, cache warning clears, values match `tests/fixtures/v1_baseline/online_retail.json`, screenshot.
- [ ] HR Analytics: open, Refresh, cache warning clears, values match `tests/fixtures/v1_baseline/hr_analytics.json`, screenshot.
- [ ] Record the outcome in this file.
