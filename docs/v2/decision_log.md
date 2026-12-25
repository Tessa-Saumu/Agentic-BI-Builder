# V2 decision log

| Date | Issue | Decision | Reason |
|---|---|---|---|
| 2026-12-22 | #15 | Compile regression fixtures from captured profiles and query results, not the raw CSVs | Fast and deterministic; Online Retail is 48 MB |
| 2026-12-22 | #15 | Truncate captured result rows to 5 | Keeps fixtures small; the compiler does not read the rows |
| 2026-12-22 | #15 | Mask only GUIDs and the absolute source path when comparing output | Measure DAX and visual bindings stay asserted exactly |
| 2026-12-22 | #15 | Leave Power BI Desktop checks as a manual checklist | Desktop was not available to this run |
| 2026-12-22 | #16 | The v1 adapter sets `strict_bindings=False` | v1.0.0 never rejected unbound categories; adding the check would change its behaviour |
| 2026-12-22 | #16 | Stage output in a temporary sibling directory and move it into place | Same filesystem, so a failed write cannot leave a partial artifact |
| 2026-12-22 | #17 | Store the visualization as a type, version and JSON string | Keeps the snapshot immutable until #20 defines the typed spec |
| 2026-12-22 | #17 | Cohort filters are held apart from shared filters | #29 needs both effective scopes |
| 2026-12-22 | #17 | Session changes return a new validated session | A rejected change cannot leave a half-updated object |
| 2026-12-22 | #17 | `Analysis.comparison` is separate from `mode` (none, trend, anomaly) | #17 lists them separately and #30 needs comparison with trend or anomaly |
| 2026-12-22 | #18 | One SQLite connection per operation | Web handlers run in threads and Windows locks open files |
| 2026-12-22 | #18 | Validate only the new node on write | The aggregate is still validated on read |
| 2026-12-22 | #18 | Branching is child creation from any earlier node | No separate branch record is needed |
| 2026-12-22 | #18 | Rename and pin do not change the revision | They cannot make a submission stale |
| 2026-12-22 | #19 | Parse CSV text strictly and type columns only when lossless | pandas defaults turn text such as "NA" into null and accept ragged rows |
| 2026-12-22 | #19 | Only ISO dates without a time zone are datetime | Avoids guessing day/month order or converting zones |
| 2026-12-22 | #19 | One dataset per session; `DatasetState` keeps a table tuple | #34 adds several CSVs |
| 2026-12-22 | #19 | Store results as JSON lines files with a SHA-256 checksum | Complete ordered rows with a simple integrity check |
| 2026-12-22 | #19 | No chart sampling | Nothing needs it yet; calculations always read full rows |
| 2026-12-22 | #20 | Store the spec as JSON inside `VisualizationRef` | Keeps the payload immutable and avoids an import cycle |
| 2026-12-22 | #20 | Name metric result columns by metric id | Bindings stay stable when labels change |
| 2026-12-22 | #20 | Display reduction takes the first rows and records both counts | Deterministic and visible; calculations use all rows |
| 2026-12-22 | #21 | The LLM proposes typed candidates, not SQL | Code owns the metric, query and visual contracts |
| 2026-12-22 | #21 | No LLM repair pass; invalid candidates are reported | Candidates are validated by type; SQL repair belongs to #25 |
| 2026-12-22 | #21 | Refuse revenue or order claims without supporting columns | A model label must not invent data |
| 2026-12-22 | #21 | Keep a key-free fallback proposer | Demo and tests work without a provider |
| 2026-12-22 | #21 | Generate roots once per session | Repeated calls do not duplicate history |
| 2026-12-22 | #24 | The model returns explicit operations; code applies them to the parent analysis | Untargeted state cannot be changed by the model |
| 2026-12-22 | #24 | A comparison on a filtered field moves that filter into the left cohort | A shared filter would leave the other cohort empty |
| 2026-12-22 | #24 | Several plausible revenue or order columns lead to clarification | Never guess a metric definition |
| 2026-12-22 | #25 | A repair must keep every SQL token; only layout, keyword case and a final semicolon may differ | Any wider rule could change the question that is answered |
| 2026-12-22 | #25 | Ratio numerators keep rows without an order id (reverses the #21 behaviour) | #25 defines revenue per order as total revenue divided by distinct non-null orders |
| 2026-12-22 | #25 | Oversized results fail instead of being truncated | Statistics must never use partial data |
| 2026-12-22 | #25 | Date-only bounds compare whole days; timestamps with offsets compare in UTC | Deterministic date filtering |
| 2026-12-22 | #22 | FastAPI with uvicorn, sync handlers, a two-worker thread pool for long jobs | Minimal stack that reuses pydantic contracts; business logic stays framework free |
| 2026-12-22 | #22 | Job status is held in memory; persisted active runs are failed at startup | A job cannot outlive its process, so nothing should claim it can |
| 2026-12-22 | #23 | Vanilla ES modules and hand-drawn SVG charts, no build step or CDN | Works offline and data only reaches the page as text |
| 2026-12-22 | #23 | Session id is kept in the URL hash; current selection is read from the server | Reload restores state without browser storage |
| 2026-12-22 | #26 | Trend, anomaly and comparison requests end as `unsupported` through an empty mode-to-tool dict | Their tools arrive in #27-#29; requests must not be dropped silently |
| 2026-12-22 | #26 | A chart-only change reuses the parent result and records a child | No recalculation, lineage is kept |
| 2026-12-22 | #26 | Clarification, unsupported and empty results finish the job normally and carry the outcome in the job result; errors fail the job | The UI can tell a question from a failure |
| 2026-12-22 | #26 | No SQL repairer is wired in the application | The graph accepts one (single attempt); no live provider repair was built or checked |
| 2026-12-22 | #34 | A candidate needs the same type (integer, string or datetime), a unique non-null target and at least 50% distinct-value overlap; confidence is 0.8 x overlap plus 0.2 for a name match | Names are only a hint; partial overlap stays visible as orphans |
| 2026-12-22 | #34 | Relationship ends are stored as `from_field` and `to_field` | `from` is a reserved word in Python |
| 2026-12-22 | #34 | Multi-table analyses read only the main table (most outgoing candidates, then most rows), enforced by the SQLite authorizer | Unconfirmed relationships cannot be used; cross-table analysis is #35 |
| 2026-12-22 | #34 | A confirmation that would create a cycle or a second path is refused until the other relationship is rejected | Confirmed paths stay unambiguous |
| 2026-12-22 | #29 | Relative delta is (left - right) / right, a fraction, and is null for a zero or negative baseline, with a status | A negative baseline flips the sign and misleads; the absolute delta is still given |
| 2026-12-22 | #29 | A baseline cohort includes the selected group unless its filters exclude it, and the result records which | The default "All" baseline is the overall total |
| 2026-12-22 | #29 | A bucket reaching outside a side's covered days is marked incomplete; the caller supplies coverage | The tool cannot infer completeness from aggregated rows |
| 2026-12-22 | #28 | A zero MAD series gets no scores and reports `zero_mad`; no fallback scale | A second method would be unexplained to users and could invent flags |
| 2026-12-22 | #28 | Threshold 3.5 (range 1 to 10), minimum 5 finite values (range 3 to 1000), flag only when the absolute score exceeds the threshold | Fixed, reproducible defaults with validated bounds |
| 2026-12-22 | #28 | Null and non-finite values are excluded with a warning and kept as rows without a score | Flags must still join to the original rows |
| 2026-12-22 | #27 | Flat means abs(slope) <= flat_tolerance (default 1e-9, metric units per grain period) | Explicit and caller-adjustable |
| 2026-12-22 | #27 | Percentage change needs a positive prior value; zero and negative priors get a status | A ratio against them misleads |
| 2026-12-22 | #27 | Missing values and periods are reported; zero filling only with missing_policy="zero" | Never invent data by default |
| 2026-12-22 | #27 | No change is computed across a missing period | It would not be a per-period change |
| 2026-12-22 | #30 | Tool provenance is a frozen `ToolRun` tuple with JSON strings, defaulting to empty | Older stored analyses still load and the payload stays immutable |
| 2026-12-22 | #30 | Comparison stores one wide result; cohort result files are deleted and their SQL kept | One child, one result, full provenance |
| 2026-12-22 | #30 | Comparison, trend and anomaly drop the inherited sort and row limit | Tools need complete data in key order |
| 2026-12-22 | #30 | Trend and anomaly require one bucketed date or numeric dimension | Order is otherwise undefined |
| 2026-12-22 | #30 | Interpretation text is templated from tool statistics | Deterministic and testable, no model call |
| 2026-12-22 | #35 | LEFT JOIN from the metric's table toward unique keys only | Facts are never multiplied and unmatched keys stay visible |
| 2026-12-22 | #35 | A metric's operands (ratio parts included) must come from one table | No implicit mixing of grains |
| 2026-12-22 | #35 | All fields are offered; unreachable ones are refused by the planner | The user gets a message naming the relationship to confirm |
| 2026-12-22 | #35 | Initial analyses stay single-table on the main table | Relationships are unconfirmed at upload time |
| 2026-12-22 | #35 | A chart-only change keeps the parent's relationship context | The stored result is reused, not re-queried |
| 2026-12-22 | #31 | Freeze the export specification when the request is submitted | Later title or pin changes cannot alter an in-flight export |
| 2026-12-22 | #31 | Only pinned analyses can be exported; nothing else is appended | Saved history and export selection stay separate |
| 2026-12-22 | #32 | Use live DAX only when it provably matches SQL; otherwise export a snapshot | DAX differs on case, blanks, dates and limits, and tool outputs have no faithful DAX form |
| 2026-12-22 | #33 | Add a separate serialiser for curated exports and share only the fixed templates with v1 | Keeps v1 output unchanged by construction |
| 2026-12-22 | #33 | Data paths use one SourceFolder parameter | No server path is embedded; the user sets it once after extracting |
| 2026-12-22 | #33 | Publish one latest.zip per session by atomic replace | A failed export never exposes a partial file or removes the previous one |
| 2026-12-22 | #36 | Live relational route only for metrics from one fact table, dimensions and filters on confirmed many-to-one tables, matching integer or text keys and no empty or unmatched keys | Outside that, Power BI blank rows or text comparison can differ from SQL |
| 2026-12-22 | #36 | Date-bucketed, comparison and tool results stay snapshots | No DAX equivalence has been shown for them |
| 2026-12-22 | #36 | Live analyses whose relationship versions cannot be active together are blocked, not silently snapshotted | One Power BI model cannot hold both paths |
| 2026-12-22 | #37 | Retry is a new request with a new id for the same message and parent | Per-run state starts empty; the failed run stays as history |
| 2026-12-22 | #37 | Unexpected job errors log only the exception type | Provider text could contain secrets |
| 2026-12-22 | #37 | The tree is replaced only when its markup changes | An identical redraw between mouse down and up lost the click |
| 2026-12-22 | #37 | A provider outage fails the run with a retry message; only a malformed reply asks for a rephrase | Rephrasing cannot fix a timeout, rate limit or missing key |
| 2026-12-22 | #38 | Online Retail journey uses the first 20,000 rows | Keeps the tests fast and deterministic |
| 2026-12-22 | #39 | Docs use `.exploration-data` as the data directory and git ignores it | Keeps sessions and uploads out of commits |
| 2026-12-22 | #39 | Release notes stay a draft with an unticked gate; no tag | Desktop, live provider and merge gates are open |
| 2026-12-25 | #19 | Dates are stored as `YYYY-MM-DD`, with ` HH:MM:SS` only when not midnight; the retained source file is untouched | Mixed `T` and space separators sorted and grouped as different text |
| 2026-12-25 | #26 | A follow-up completes even if the user selects another analysis while it runs; the selection is kept | The parent is explicit in the request, so adding the child is safe |
