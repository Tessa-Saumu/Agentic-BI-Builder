# Changelog

## [Unreleased] - V2

### #15 Freeze the v1.0.0 baseline and compiler regression fixtures

- Added captured profile, query result and expected report fixtures for the three reference datasets.
- Added `tests/test_v1_regression.py`, which detects broken measures and visual bindings without LLM calls or data files.
- Added `scripts/capture_v1_fixtures.py` and `docs/v2/baseline.md`.

### #16 Separate the PBIP compiler from agent orchestration

- Added `pbir/compiler/service.py` with typed input, diagnostics and artifact paths, and separate `build_project`, `write_project` and `compile_project` calls.
- Writes go through a temporary sibling directory, so a failed write leaves no artifact.
- `run_pbir_compiler(state)` is now a thin adapter over the service; v1 behaviour and public imports are unchanged.
- Added `tests/test_compiler_service.py` and `docs/v2/architecture.md`.

### #17 Versioned dataset, analysis, transition and export state models

- Added `exploration/models.py` with frozen analysis snapshots, stable metric ids, typed metrics, filters and analytical modes, and a validated session aggregate.
- Added `tests/test_exploration_models.py`.
- `comparison` is its own `Analysis` field, so it can be combined with trend or anomaly mode.

### #18 Persist exploration history with branching, rename and pin

- Added `exploration/repository.py` (protocol and SQLite implementation), `database.py` (versioned schema), `errors.py` and `fingerprint.py`.
- Request ids make retries safe, revision checks reject stale writes, and child insert plus selection is one transaction.
- Run states are persisted and unfinished runs can be failed after a restart.
- Added `tests/test_exploration_repository.py`.

### #19 Session-scoped CSV ingestion and complete result storage

- Added strict, lossless CSV ingestion with retained source, fingerprint, profile (reusing the v1 profiler) and a per-session SQLite data source.
- Added full result storage with checksum and source verification, paged reads and a separate bounded preview.
- Added `tests/test_exploration_ingestion.py` and `tests/test_exploration_results.py`.

### #20 Shared visualization specification

- Added `exploration/visualization.py`: a validated, library-independent spec for kpi, line, bar and table with deterministic builder and explicit display reduction.
- Added `VisualizationError` and `tests/test_visualization_spec.py`.

### #21 Validated initial analyses

- Added `exploration/initial.py` with injected proposers (`proposals.py` LLM, `heuristics.py` key-free fallback).
- Added minimal safe SQL generation and read-only execution (`planner.py`, `execution.py`).
- Added `tests/test_initial_analyses.py` and `tests/test_query_planner.py`.

### #24 Parse conversational requests into validated state transitions
- `exploration/intent.py`: structured intent operations and a pure `apply_intent` returning a plan, clarification or unsupported outcome.
- `exploration/catalog.py`: `revenue`, `orders` and `revenue_per_order` metrics, offered only when unambiguous.

### #25 Validated query planner and bounded execution
- Ratio numerators keep rows without an order id: revenue per order is total revenue over distinct non-null orders.
- Planner: typed bound filters, limits, nulls-last sorting; no matching rows gives an empty result.
- `DataSource`: read-only connection, SQLite authorizer allowlist, time, row and byte limits with explicit errors.
- `run_query`: at most one syntax-only repair; results stored only after success and schema validation.
### #22 Application service and web request contracts
- `ExplorationService` with typed contracts and injected transition and export handlers (not available yet).
- FastAPI adapter with background jobs, stable error shapes, payload cap and loopback binding.
- Launch with `python -m exploration --data-dir DIR` (`--test-backend` for deterministic proposals).

### #23 Three-region exploration workspace
- Static vanilla JS workspace with upload, history tree, charts and tables, details, rename, pin and unpin, and conversational input.
- Browser tests with Playwright on Microsoft Edge, skipped when unavailable.

### #26 Exploration graph
- Added `exploration/graph.py`, a LangGraph workflow that turns a follow-up into one child analysis, or a recorded failed, clarification or unsupported outcome.
- Wired it into the service; `--test-backend` uses a keyword interpreter (`exploration/test_interpreter.py`).
- The web UI shows outcome messages and opens the new child.
- Added `ResultStore.delete` to remove a staged result when a run does not commit.

### #34 Related CSV tables and confirmed relationships

- Several CSV files can be uploaded as one dataset; table names come from file names. A single upload keeps table `data`.
- Added `exploration/relationships.py`: candidate many-to-one relationships with evidence, confidence and diagnostics, held in a versioned model (database schema v2).
- Added relationship endpoints and a keyboard-accessible review panel to confirm or reject candidates.
- Analyses of a multi-table dataset read the main table only.

### #29 Aligned comparisons
- Added `analysis_tools/comparison.py`: key-aligned segment, period and baseline comparisons of one metric, with missing and incomplete-period markers and chart series.
- Added `effective_filters`, which replaces shared filters on the compared field with each cohort's filters.
### #28 Anomaly detection tool
- Added `analysis_tools/anomaly.py`: median/MAD modified z-score per series, typed frozen input and output, bounded threshold and minimum sample count.
- Series that cannot be assessed report `insufficient_data`, `constant_series` or `zero_mad` with warnings instead of an empty finding.
- Not yet wired into the exploration graph (#30).

### #27 Trend analysis tool
- Added `analysis_tools/trend.py`: per-series least-squares slope over elapsed time, per-period changes with explicit statuses, chart bindings and supporting rows. Not wired into the graph (#30).

### #30 Analytical integration
- Comparison, trend and anomaly follow-ups now run in the exploration graph through `exploration/tools.py`.
- Each child stores tool name, method, version, parameters, result, warnings, interpretation and every executed query (`Analysis.tool_runs`).
- The workspace draws cohort series with a legend, anomaly markers, a difference table, statistics, interpretation and warnings.
- The keyword test interpreter understands "show the trend", "find anomalies" and "compare with Germany".

### #35 Controlled joins across related tables
- Follow-ups can filter and group by fields of related tables, joined with LEFT JOIN along confirmed many-to-one relationships (`exploration/joins.py`). Unmatched or empty keys appear as a null group.
- Metrics stay at the grain of their own table. Joins that would repeat fact rows, metrics mixing tables, missing or unconfirmed relationships, ambiguous paths and many-to-many are refused with a message, and the parent is unchanged.
- Children record `relationship_ids` and `relationship_model_version`; the read-only query guard allows only the tables the plan names.
- Equal column names from two tables are prefixed with the table in results. The test interpreter understands Kenya, South Africa and "by product".
### #31 Saved-analysis curation and export specification
- Saved panel to open, rename, unpin, select and order analyses for export.
- Frozen, content-hashed ExportSpec with per-analysis diagnostics, stored per session and readable over HTTP.

### #32 Export mappings
- pbir/analysis_adapter.py maps plain aggregates and ratios to live DAX with all typed filters; everything else becomes a labelled snapshot table carrying source fingerprint, method and parameters.
- A visual that is live reads the source CSV and recalculates on refresh; a snapshot visual has "(snapshot)" in its title and stays fixed to the saved result.

### #33 PBIP compile and download
- pbir/compiler/curated.py writes several tables and several measures per visual, one page per analysis; the v1 serialiser is unchanged.
- The saved panel exports and downloads a zip with the .pbip, Report, SemanticModel, theme files, data CSVs, manifest.json and README; the SourceFolder parameter sets the extraction folder.
- A failed export keeps the previous download. Power BI Desktop open and Refresh has not been run.

### #36 Relational PBIP export
- Export specifications freeze each analysis's confirmed relationships from its own model version; missing or conflicting relationships block with a per-analysis diagnostic.
- Joined analyses export as live DAX over several source tables with `relationships.tmdl` when provably equal, otherwise as unrelated snapshot tables with join provenance.
- `manifest.json` lists tables and relationships; the README covers the multi-table `SourceFolder` step.

### #37 Recovery, timings and latency
- Fault-injection and reproducibility tests in `tests/test_recovery.py`.
- Each job reports stage timings and writes one log line with its correlation id.
- Startup removes staged results that no analysis references; failed writes leave no partial files.
- The follow-up form shows elapsed time, blocks double submission and offers Retry.
- Fixed a tree redraw that could swallow a click.
- `scripts/measure_latency.py` and `docs/v2/performance.md`.

### #38 End-to-end validation
- Added tests/e2e journeys (service and Edge), scripts/check_tmdl.ps1 and docs/v2/validation.md.

### #39 Documentation
- README V2 section, completed V2 architecture, regenerated STRUCTURE.md, v2.0.0 release notes draft.
- Ignore the local session directory `.exploration-data/`.
