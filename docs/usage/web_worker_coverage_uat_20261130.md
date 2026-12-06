# Linux physical UAT 2026-11-30 (operator supplied)

Main 83bbccb9 on Windows; Linux incremental deployment seven required files
present. Selected seven pytest suites reached 100% without visible failures
(summary/exit code not supplied). Actual Linux container running existing
non-streaming GLM: HTTP GET status API observed. This is a user-supplied
snapshot, not hosted CI or an independent sink verification.

| Time local | Total | Scheduled | Completed | Audit calls | Failures | Cache hit |
|---|---:|---:|---:|---:|---:|---:|
| 14:59 | 20128 | 23 | 14 | 19 | 0 | 84.6855% |
| 15:08:27 | 20128 | 29 | 19 | 22 | 0 | 85.8591% |

Both snapshots report zero rejected events and delivery_incomplete=false.
First full audit: 19/19 provider cache observations, zero heuristic rows,
19/19 grouped across two endpoints, 72000 context (ollama_api_ps).
Input P50 31721, template P50 24679, elapsed P50 124.49s, effective
throughput P50 62.62 tokens/s. No SSE samples (nonstream). No raw identities,
paths, prompts or credentials retained. No claim of GPU phase, browser
frontend acceptance, full-run coverage, sink readback or sustained large
file acceptance. Current active batch should continue without restart.

## Coverage improvement (WEB-04C1)

Both supplied worker snapshots showed two observed calls and three running
rows without observations. Calls and rows are different units; the denominator
was not previously published. Add visible-running row partition:
rows_with_active_observations, rows_without_item_dir, rows_without_records,
rows_with_terminal_records_only. These sum to visible_running_rows. No new
filesystem scan; "without records" includes absent/unmatched observations,
not a proven cause of missing worker activity. No coverage on unavailable
or waiting status; stale/dropped behavior unchanged. The original missing
count and calls retained for compatibility. UI shows the partition.

Next investigate actual missing rows; existing worker source stores literal
IP only, Audit groups exact base_url (scheme/port/path), and salts differ.
Do not equate these identifiers. Plan separate same-run host alias and exact
endpoint alias if trustworthy full endpoint captured; preserve separation of
different ports/paths and redact raw URL. Full-run activity should use
bounded event projection, not recursive per-browser filesystem scans.
Pending SSE/native probe/endpoint admission actual UAT, large audit and
browser acceptance. Context synchronization before ready.
