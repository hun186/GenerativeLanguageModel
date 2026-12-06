# CENTRAL-04E1 physical acceptance procedure (candidate)

Do not restart an active production batch. This procedure is for a controlled Linux acceptance environment after approved deployment. It does not change the existing GLM invocation. First verify exact deployed commit and requirements; use an isolated copy of inputs and output namespace, not production SQL/ES writes. Preserve private credentials locally.

## Read-only observation

Use the existing local dashboard link in a private interactive terminal:

    python -m czjLLM.job_manager.central_dashboard /tmp/glm-central-$(id -u) --link

Select the intended Run and copy its anonymous 32-hex Run ID, not the private URL. Then, from repository root:

    python -m czjLLM.cli_tools.central_operator_acceptance /tmp/glm-central-$(id -u) --run-id RUN_ID --samples 12 --interval 5

Repeat --run-id for up to eight explicit IDs. Output JSON to stdout; redirect only to a private new file if desired. The tool does not start services, read raw data sources, use credentials, mutate registry, or write sinks. Exit 0 means each selected ID was observed at least once, not PASS; 3 means one or more not observed, 2 invalid/unavailable. Sequences changing during queries are marked mismatch rather than combined; missing sources stay unknown. Samples are sequential, not atomic across runs. Up to 120 rounds, each query has its existing transport timeout; interval is after the round, not a wall-clock deadline. A restart may invalidate sequence continuity; do not infer same daemon lifetime from the ID alone.

## Physical A/B and browser gate

1. Set aside identical input snapshot, model/endpoint and scheduler configuration, output schema, cache policy and host conditions. Use isolated sink and read-only source where possible. Record version and workload size, without private raw data.
2. Run baseline GLM_UI_MODE=off, then central with GLM_WEB_HOST=127.0.0.1 and a known free configured port. Repeat in alternating order; avoid running either against the same live queue/sink simultaneously. Use existing invocation and approved test environment. Do not replace a running service merely to change port.
3. Measure wall-clock duration, completed *verified sink rows*, errors/retries, provider request latency and host/process peak RSS, CPU and logical/physical disk I/O separately. Compare same workload and independent sink readback counts/content checks; record cache/warm-up differences. No fixed overhead acceptance threshold is implied; operator decides acceptable regression before testing.
4. In central mode, start separate approved test runs with distinct sources, collect selected Run evidence, check heartbeat advancement, exact sample joins, quality states, closing browser does not stop work. Check unknown/stale/mismatch handling, selection changes, long tables, browser console, no raw identities or credentials. Verify explicit Ctrl+C only on a disposable test run; distinguish interrupted vs lost contact.
5. Mark each item PASS/FAIL/NOT_TESTED with actual evidence, measured conditions and limitations. This collector alone never certifies physical throughput, sink readback or browser acceptance. Hosted fixture capacity/isolations are separate. Remote TLS/auth, history and cancel remain separate development.

CI runs the isolated multi-run test in a dedicated -s step to expose resource sample lines on success. No production deployment is performed by this PR.
