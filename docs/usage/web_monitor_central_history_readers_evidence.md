# H5D concurrent reader evidence — initial Hosted candidate

Source revision 697bbaf9cc51769ffd0dc05ef39e0e16425ba80d; CI [48245607567 / 148103203991](https://github.com/hun186/GenerativeLanguageModel/actions/runs/48245607567/job/148103203991), receipt 2026-12-09T06:52:26.8608242Z. All four applicable jobs passed, exact ten security fixtures, scan and formal Review clean; fresh main-based gates still required.

Two history-on trials, zero vs four loopback HTTP clients, same paced producer. Each 16/16 independently reopened; no admission refusals or uncertain writes. Elapsed 3.971111 vs 3.975899 seconds (+0.1206%); CPU 0.04 vs 0.10 seconds; sampled RSS maximum +384 KiB; P95 IPC 0.513996 vs 0.792647 ms. 80 live and 80 health requests all 200. History polls: 6/80 ready (7.5%), 8/80 pending (10%), 66/80 503 (82.5%). 503 includes busy and unavailable, not distinguished by this receipt; polling rate is deliberately higher than manual UI, not session failure rate. Single trial per mode, no inference of statistical significance or production throughput. No browser/TLS physical user load, real LLM/GPU or sinks. Preserve write-first protection; bounded multi-cursor fairness and separate busy/unavailable telemetry are proposed, not implemented here.

```json
{
  "results": [
    {
      "admission": {
        "batch_too_large": 0,
        "busy": 0,
        "closed": 0,
        "invalid_request": 0,
        "queue_full": 0,
        "queued": 16,
        "submission_limit": 0,
        "unavailable": 0
      },
      "clients": 0,
      "elapsed_seconds": 3.971111,
      "http_counts": {},
      "independent_reopen_rows": 16,
      "ipc_calls": 48,
      "ipc_ms": {
        "max": 0.544512,
        "p50": 0.288486,
        "p95": 0.513996
      },
      "rss_sample_max_kib": 28636,
      "service": {
        "cpu_seconds": 0.04,
        "rchar": 192128,
        "read_bytes": 0,
        "rss_after_kib": 28636,
        "rss_before_kib": 28324,
        "threads_after": 3,
        "threads_before": 3,
        "wchar": 295376,
        "write_bytes": 417792
      },
      "terminal_acks": 16,
      "writer_results": {
        "accepted": 16,
        "capacity_exceeded": 0,
        "discarded": 0,
        "duplicate": 0,
        "identity_conflict": 0,
        "invalid_request": 0,
        "storage_budget_exceeded": 0,
        "uncertain": 0,
        "unsupported_version": 0
      }
    },
    {
      "admission": {
        "batch_too_large": 0,
        "busy": 0,
        "closed": 0,
        "invalid_request": 0,
        "queue_full": 0,
        "queued": 16,
        "submission_limit": 0,
        "unavailable": 0
      },
      "clients": 4,
      "elapsed_seconds": 3.975899,
      "http_counts": {
        "health": 80,
        "history_200": 6,
        "history_202": 8,
        "history_503": 66,
        "live": 80
      },
      "independent_reopen_rows": 16,
      "ipc_calls": 48,
      "ipc_ms": {
        "max": 1.135034,
        "p50": 0.263288,
        "p95": 0.792647
      },
      "rss_sample_max_kib": 29020,
      "service": {
        "cpu_seconds": 0.1,
        "rchar": 255556,
        "read_bytes": 0,
        "rss_after_kib": 29020,
        "rss_before_kib": 28284,
        "threads_after": 3,
        "threads_before": 3,
        "wchar": 295376,
        "write_bytes": 417792
      },
      "terminal_acks": 16,
      "writer_results": {
        "accepted": 16,
        "capacity_exceeded": 0,
        "discarded": 0,
        "duplicate": 0,
        "identity_conflict": 0,
        "invalid_request": 0,
        "storage_budget_exceeded": 0,
        "uncertain": 0,
        "unsupported_version": 0
      }
    }
  ],
  "rows_per_trial": 16,
  "schema": 1,
  "scope": "paced_loopback_http_clients_not_browsers"
}
```
