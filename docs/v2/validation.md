# V2 validation (#38)

Date 2026-12-22. Windows 11, Python 3.12.0, Microsoft Edge, Power BI Desktop 2.161.851.0 installed (library used only).

## 1. Automated tests

```bash
python -m pytest tests/e2e -q      # 10 passed in 20.7 s
python -m pytest tests -q          # full suite, including v1
```

The suite was also run in a fresh environment installed from `requirements.txt` (pandas 2.3.3, numpy 2.5.5, langgraph 1.2.14, pydantic 2.13.5): 643 passed, 3 skipped on the #37 branch. Python 3.10, 3.11 and Linux were not run.

Deterministic interpreter, no keys, no network. Coverage: the five roadmap scenarios, the north star at service level (with restart from disk) and its conversation in Edge (skipped without Edge), zero, null, missing month, same-title siblings, relational comparison, and totals on Chinook, HR (non-time) and Online Retail. Online Retail uses only the first 20,000 data rows, a deterministic sample, not the full 48 MB file.

## 2. TMDL parser check

`scripts/check_tmdl.ps1 -Definition <...>.SemanticModel\definition`, using the library shipped with Power BI Desktop. It parses and validates the model only; it does not check the report pages or evaluate data.

| Export | Tables | Relationships | Validation errors | Exit |
|---|---|---|---|---|
| Single-table | 1 | 0 | 0 | 0 |
| Tool output (anomaly) | 2 | 0 | 0 | 0 |
| Relational | 5 | 3 | 0 | 0 |

## 3. Live provider smoke runs: NOT RUN

## 4. Power BI Desktop open, Refresh and value comparison: NOT RUN

Manual checklist, for each export: unzip, set the `SourceFolder` parameter as described in the export README, open the `.pbip`, Refresh, confirm every visual listed in `manifest.json` renders without error, compare (tolerance 0.01), screenshot and record the Desktop version and path.

Data for the first two exports (`tests/e2e/support.py`), months 2026-01 to 2026-08:
UK revenue 10, 12, 14, 16, 18, 100, 20, 22; Germany 40, 44, 40, 44, 40, 44, 42, 46.

- [ ] Single-table (Total revenue, Revenue by country): total 552; Germany 340; United Kingdom 212.
- [ ] Tool output (north star, anomaly on revenue per order): UK and Germany series as above; change -30, -32, -26, -28, -22, 56, -22, -24; details table shows 2 rows.
- [ ] Relational (fixture `App`, "only Kenya" then "compare products"): monthly Kenya revenue 45, 50, 50; by product Chair 40, Lamp 75, Pen 30.

## Limitations and evidence

- Report pages are only checked by tests that read the archive; no rendering evidence exists.
- Renaming two analyses to the same title gives identical visual titles; pages and tables stay distinct.
- Evidence: `tests/e2e/`, `scripts/check_tmdl.ps1`. Screenshots: none.
