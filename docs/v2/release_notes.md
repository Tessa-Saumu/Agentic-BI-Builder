# v2.0.0 release notes (DRAFT, not released)

V2 turns the project into an exploration-first local app: upload CSV data, explore by conversation with branching history, save analyses and export them as a Power BI Project.

## Issues

- [#15](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/15) Freeze the v1.0.0 baseline and compiler regression fixtures
- [#16](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/16) Separate the PBIP compiler from agent orchestration
- [#17](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/17) Define versioned dataset, analysis, transition, and export state models
- [#18](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/18) Persist exploration history and implement branching, rename, and pin operations
- [#19](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/19) Add session-scoped CSV ingestion and complete result storage
- [#20](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/20) Define and validate the shared visualization specification
- [#21](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/21) Generate validated initial analyses from a profiled dataset
- [#22](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/22) Expose the exploration application service and web request contracts
- [#23](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/23) Build the three-region exploration workspace and history controls
- [#24](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/24) Parse conversational requests into validated state transitions
- [#25](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/25) Build the validated query planner and bounded execution service
- [#26](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/26) Wire the cyclical exploration graph and atomic state commits
- [#27](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/27) Implement deterministic trend analysis
- [#28](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/28) Implement deterministic anomaly detection with bounded parameters
- [#29](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/29) Implement aligned segment, period, and baseline comparisons
- [#30](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/30) Integrate analytical tools into conversation and web visualizations
- [#31](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/31) Build saved-analysis curation and a validated export specification
- [#32](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/32) Preserve analytical semantics in Power BI export mappings
- [#33](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/33) Compile, package, and download curated native PBIP projects
- [#34](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/34) Profile related CSV tables and confirm constrained relationships
- [#35](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/35) Plan controlled joins and preserve metric grain across tables
- [#36](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/36) Export relational analyses through the native Power BI bridge
- [#37](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/37) Harden recovery, state consistency, and operation feedback
- [#38](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/38) Validate all V2 journeys and Power BI value parity end to end
- [#39](https://github.com/Tessa-Saumu/agentic-bi-builder/issues/39) Document the complete V2 workflow and tag the verified release

## Supported scope

- Local single user, `python -m exploration`, bound to 127.0.0.1, no authentication.
- One CSV or several related CSV files with confirmed many-to-one relationships. Limits in [settings.py](../../exploration/settings.py).
- KPI, line, bar and table visuals; trend, anomaly and comparison tools.
- PBIP export with live or snapshot visuals. See [architecture](architecture.md).

## Validation evidence

Details in [validation.md](validation.md): full suite 653 passed, 3 skipped on the final branch, including 10 end-to-end tests; 643 passed, 3 skipped on the #37 branch with the exact pinned versions in a fresh Python 3.12.0 environment on Windows; a clean clone of the #38 branch started and analysed Chinook; TMDL parser check with 0 errors on three exports.

Not run: Python 3.10 and 3.11 locally, Linux locally, live providers, Power BI Desktop open, Refresh and value comparison.

## Setup notes

See the [README quickstart](../../README.md#v2-exploration-first-local-app). `--test-backend` runs without keys. After extracting an export, set `SourceFolder` and Refresh.

## Deferred, not in this release

- Authentication, multi-user use and Power BI Service deployment.
- Non-CSV uploads in the web app.
- Many-to-many relationships and metrics spanning several fact tables.
- Week date buckets.

## Release gate

- [ ] All V2 pull requests merged.
- [ ] CI green on the merged result.
- [ ] Power BI Desktop open and Refresh of each export, values compared.
- [ ] Live provider smoke run.
- [ ] Power BI part of the demo recorded.
- [ ] Annotated tag `v2.0.0` created, only after every item above.
