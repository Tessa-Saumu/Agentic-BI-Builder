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
