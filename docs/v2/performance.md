# Latency

Measured 2026-12-22 with `python scripts/measure_latency.py` (one run each, deterministic test backend, no LLM or provider time).

Environment: Windows 11, Python 3.12.0, Intel64 Family 6 Model 154, local disk.

| Operation (seconds) | 100 rows | 50,000 rows | Demonstration target |
|---|---|---|---|
| Upload and initial analyses | 0.22 | 1.22 | under 5 |
| Follow-up | 0.07 | 0.08 | under 2 |
| Comparison | 0.06 | 0.11 | under 2 |
| Export (one analysis) | 0.29 | 0.21 | under 5 |

With a live provider, interpretation time comes on top; it was not measured (not run). Linux was not measured.

Per-run stage timings are in the job status (`timings`, milliseconds) and in one `exploration.jobs` log line with the correlation id.
