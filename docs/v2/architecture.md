# V2 architecture: boundaries and error ownership

Data moves in one direction. Each stage consumes a typed value from the previous one and reports its own failures.

```
dataset/profile -> query/result -> analysis/visual -> export/compiler -> PBIP files
```

## Boundaries

| Boundary | Input | Output | Owner of errors | Error examples |
|---|---|---|---|---|
| Dataset / profile | CSV or SQLite source | `DataProfile` | Profiler / ingestion | unreadable file, unknown table |
| Query / result | profile and a metric or SQL definition | query result | Query execution | invalid column, SQL error |
| Analysis / visual | query result and chart choice | analysis with visual specification | Analysis services | unsupported chart, incompatible fields |
| Export / compiler | selected analyses mapped to `CompilerInput` | `CompilerResult` | `pbir/compiler/service.py` | unbound measure, empty selection, failed write |

A stage validates its own input and does not repair another stage's output.

## Compiler boundary

- `build_project(CompilerInput)` validates and returns a `PBIRProject`. It writes nothing.
- `write_project(project, destination)` writes into a temporary sibling directory, then moves the result into place. A failed write removes the temporary files and restores any previous output.
- `compile_project(CompilerInput)` runs both and returns `CompilerResult`. A failure carries `diagnostics` (failing input and message) and no artifact paths.
- `pbir/` service code imports nothing from `agent/`.

## Policy

| Caller | `min_visuals` | `strict_bindings` |
|---|---|---|
| v1 adapter `run_pbir_compiler(state)` | 4 | false |
| v2 export (default) | 1 | true |

The v1 adapter translates KPI SQL to DAX, records per-KPI translation errors on `AgentState.errors`, and leaves serialisation to `write_pbip`, as in v1.0.0.

## Exploration state (`exploration/models.py`)

- `Analysis` is a frozen, completed snapshot. Runs that fail or need clarification are `StateTransition` records, not analyses.
- `AnalysisMeta` (title, saved) and `ExplorationSession.current_analysis_id` are metadata and never change a calculation.
- `ExplorationSession` validates lineage, dataset version and field types, and owns those errors.
- `Comparison` cohort filters are added to the shared `Analysis.filters`, which apply to both sides.

## Exploration storage

`exploration/repository.py` defines the `ExplorationRepository` protocol and a SQLite implementation.

- Schema versions use `PRAGMA user_version`. Older databases are migrated on open; newer ones are refused.
- Adding a child inserts the node, selects it, bumps the session revision and completes the run in one transaction. Branching is adding a child to any earlier node.
- `request_id` is unique per session. A retry returns the existing child. A stale `expected_revision` raises `StaleRevision`.
- Analysis payloads are immutable (enforced by a trigger). Titles and saved flags are separate columns.
- Result references live in the analysis payload for the lifetime of the database. `check_source` raises `SourceMissing` or `SourceChanged` instead of reusing results for other data.
- `list_sessions` is for the local application and must not be exposed to a session. There is no authentication.

## Ingestion and results

`exploration/ingestion.py` stores one dataset per session in `sessions/s-<id>/`: the retained `source.csv`, `manifest.json` (original name, dataset, profile) and a derived `data.sqlite` with table `data`. An upload is staged and moved into place, so a rejected one leaves nothing.

- Only an empty field is null. Values are not trimmed; column names are.
- A column is integer, float, boolean or ISO datetime only if every non-null value converts without loss. Otherwise it is string. Leading zeros and time zones stay strings.
- Duplicate (case-insensitive) or blank column names, ragged rows, non-UTF-8 text and limit breaches are rejected. Limits are in `exploration/settings.py`.

`exploration/results.py` stores every ordered row of a result with its schema, row count, query hash, source fingerprint and checksum. `rows` returns the complete result; `preview` is for prompts only. No chart sampling exists. Source files and referenced results are kept as long as the history; `cleanup` removes only the derived database and unreferenced results.

## Visualization specification

`exploration/visualization.py` defines one library-independent spec for `kpi`, `line`, `bar` and `table`, mapped to the compiler types `card`, `lineChart`, `barChart` and `table`. It is stored as JSON in `Analysis.visualization`.

- Bindings name result columns. A metric column is named by its metric id (a wide comparison adds `<id>__<cohort>`); a grouped column by `dimension_column` (`when_month`).
- `build_spec` is deterministic and `validate_spec` checks a spec against result columns and rows before rendering or export.
- A line needs an ordered x axis, ascending within each series. Null x values are not plotted and null measures are gaps (`null_display`). Empty results show `empty_message`.
- `annotations` and `statistics` hold plain values only.
- The spec never contains rows. The stored result stays complete; `reduction` states how many of `total_rows` are displayed (`method: head` takes the first rows in result order).

```json
{
  "schema_version": 1,
  "type": "line",
  "title": "Revenue by month",
  "dimensions": [
    {
      "column": "when_month",
      "label": "when_month",
      "format": "date",
      "unit": "",
      "metric_id": null
    }
  ],
  "measures": [
    {
      "column": "revenue",
      "label": "Revenue",
      "format": "number",
      "unit": "",
      "metric_id": "revenue"
    }
  ],
  "series": null,
  "sort": [],
  "null_display": "gap",
  "empty_message": "No rows match this analysis.",
  "reduction": {
    "shown_rows": 2,
    "total_rows": 2,
    "method": "none"
  },
  "annotations": [],
  "statistics": []
}
```

## Initial analyses

`exploration/initial.py` creates up to five root analyses (`parent_id` null) from a profiled dataset. It never calls the compiler.

- A proposer is injected: `proposals.llm_proposer` (Gemini or Mistral by `LLM_PROVIDER`, metadata-only prompt) or `heuristics.fallback_proposer` (no key, deterministic).
- Candidates name columns, aggregation, grouping and chart. They carry no SQL. `planner.py` builds quoted, parameterised SELECTs and `execution.py` runs them read-only.
- A root is added only after the query ran, the visualization validated and the full result was stored.
- Rejected candidates are returned as `failed` or `unsupported` with a reason and recorded as runs. With no root, the outcome has an explanation.
- A candidate named revenue or order is refused when the dataset has no such columns. All-null columns are refused.
- A ratio divides the sum by the distinct count of an id; a null id is never counted as an order, but its revenue stays in the total.
- A second call returns the stored roots.

Live provider smoke check (manual, needs a key, not part of the tests): set `LLM_PROVIDER` and the provider key, then run `InitialAnalysisService` with `llm_proposer`.

## Local web application (#22)

Framework: FastAPI served by uvicorn. It reuses the pydantic contracts and runs sync handlers in a threadpool.

Launch: `python -m exploration --data-dir DIR [--port 8000] [--test-backend]`. It binds 127.0.0.1 only. The CLI entry point `run_agent.py` is unchanged. Dependencies are in `requirements.txt`.

Boundary: `exploration/web.py` routes and maps errors; `exploration/service.py` holds the operations and imports no web code; `exploration/jobs.py` runs uploads, transitions and exports as pending, running, succeeded or failed jobs, idempotent per session and request id. Transition and export handlers are injected and report `not_available` until #26 and #33.

Errors: `{"error": {"code", "message", "correlation_id"}}` with 400, 404, 409 or 500. Sessions are addressed only by their random id; there is no session list, and provider keys and file paths are never returned. There is no user authentication: the scope is one local user.
