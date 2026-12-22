# V2 decision log

| Date | Issue | Decision | Reason |
|---|---|---|---|
| 2026-12-22 | #15 | Compile regression fixtures from captured profiles and query results, not the raw CSVs | Fast and deterministic; Online Retail is 48 MB |
| 2026-12-22 | #15 | Truncate captured result rows to 5 | Keeps fixtures small; the compiler does not read the rows |
| 2026-12-22 | #15 | Mask only GUIDs and the absolute source path when comparing output | Measure DAX and visual bindings stay asserted exactly |
| 2026-12-22 | #15 | Leave Power BI Desktop checks as a manual checklist | Desktop was not available to this run |
| 2026-12-22 | #16 | The v1 adapter sets `strict_bindings=False` | v1.0.0 never rejected unbound categories; adding the check would change its behaviour |
| 2026-12-22 | #16 | Stage output in a temporary sibling directory and move it into place | Same filesystem, so a failed write cannot leave a partial artifact |
