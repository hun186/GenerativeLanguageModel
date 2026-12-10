# H5C historical monitoring resource evidence — initial Hosted candidate

Source revision: `0856bcaf86ffa2086ca56ab0bafe42bde189456f`. CI [48237728673 / offline-e2e 148076894236](https://github.com/hun186/GenerativeLanguageModel/actions/runs/48237728673/job/148076894236), receipt timestamp 2026-12-09T05:53:48.4415008Z. All four applicable CI jobs, exact ten security fixtures and formal code Review passed for that stacked candidate; fresh main-based gates still required.

## Observations

| Metric | OFF mean (2 trials) | ON mean (2 trials) | ON minus OFF |
|---|---:|---:|---:|
| Elapsed seconds | 3.177954 | 3.183530 | 0.005576 |
| CPU seconds | 0.015000 | 0.055000 | 0.040000 |
| RSS sampled maximum KiB | 27834.000000 | 28752.000000 | 918.000000 |
| IPC P50 ms | 0.345776 | 0.510684 | 0.164908 |
| IPC P95 ms | 0.622292 | 0.626986 | 0.004694 |
| IPC max ms | 0.644715 | 0.673848 | 0.029133 |
| Physical write bytes | 0.000000 | 417792.000000 | 417792.000000 |

Both ON runs reopened all 16 expected rows independently, correct audit totals; OFF created no store. All 192 IPC calls accepted, 64 terminal acknowledgements. Each ON final DB 16384 bytes; observed write_bytes 417792 bytes/trial, distinct from file size. The workload has fixed pacing and settle; elapsed increase 0.1754%, not a throughput benchmark. IPC metrics are means of per-trial statistics, not pooled quantiles. RSS sampled maximum, not true peak. CPU timer resolution and only two trials per mode limit inference. No startup, shutdown, browser query, TLS, concurrent clients, actual model/GPU/SQL/ES workload or physical UAT measured. No production performance threshold or release approval.

## Raw receipt (verbatim JSON values, reformatted)

```json
{
  "order": [
    "off",
    "on",
    "on",
    "off"
  ],
  "results": [
    {
      "database_bytes": null,
      "elapsed_seconds": 3.177245,
      "history": "off",
      "independent_reopen_rows": null,
      "ipc_calls": 48,
      "ipc_ms_max": 0.624216,
      "ipc_ms_p50": 0.33216,
      "ipc_ms_p95": 0.617373,
      "rss_sample_max_kib": 27756,
      "service": {
        "cpu_seconds": 0.01,
        "rchar": 0,
        "read_bytes": 0,
        "rss_after_kib": 27756,
        "rss_before_kib": 27692,
        "threads_after": 2,
        "threads_before": 2,
        "wchar": 0,
        "write_bytes": 0
      },
      "terminal_acks": 16,
      "trial": 1
    },
    {
      "database_bytes": 16384,
      "elapsed_seconds": 3.183409,
      "history": "on",
      "independent_reopen_rows": 16,
      "ipc_calls": 48,
      "ipc_ms_max": 0.676924,
      "ipc_ms_p50": 0.494544,
      "ipc_ms_p95": 0.620449,
      "rss_sample_max_kib": 28752,
      "service": {
        "cpu_seconds": 0.05,
        "rchar": 192128,
        "read_bytes": 0,
        "rss_after_kib": 28752,
        "rss_before_kib": 28428,
        "threads_after": 3,
        "threads_before": 3,
        "wchar": 295376,
        "write_bytes": 417792
      },
      "terminal_acks": 16,
      "trial": 2
    },
    {
      "database_bytes": 16384,
      "elapsed_seconds": 3.18365,
      "history": "on",
      "independent_reopen_rows": 16,
      "ipc_calls": 48,
      "ipc_ms_max": 0.670772,
      "ipc_ms_p50": 0.526824,
      "ipc_ms_p95": 0.633523,
      "rss_sample_max_kib": 28752,
      "service": {
        "cpu_seconds": 0.06,
        "rchar": 192128,
        "read_bytes": 0,
        "rss_after_kib": 28752,
        "rss_before_kib": 28424,
        "threads_after": 3,
        "threads_before": 3,
        "wchar": 295376,
        "write_bytes": 417792
      },
      "terminal_acks": 16,
      "trial": 3
    },
    {
      "database_bytes": null,
      "elapsed_seconds": 3.178663,
      "history": "off",
      "independent_reopen_rows": null,
      "ipc_calls": 48,
      "ipc_ms_max": 0.665213,
      "ipc_ms_p50": 0.359391,
      "ipc_ms_p95": 0.627212,
      "rss_sample_max_kib": 27912,
      "service": {
        "cpu_seconds": 0.02,
        "rchar": 0,
        "read_bytes": 0,
        "rss_after_kib": 27912,
        "rss_before_kib": 27852,
        "threads_after": 2,
        "threads_before": 2,
        "wchar": 0,
        "write_bytes": 0
      },
      "terminal_acks": 16,
      "trial": 4
    }
  ],
  "rows_per_trial": 16,
  "schema": 1,
  "scope": "paced_disposable_loopback_ipc_fixture",
  "timing": "after_ready_through_fixed_settle_before_idle_exit"
}
```
