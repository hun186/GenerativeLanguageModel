# CENTRAL-04D6C resource and isolation acceptance (candidate)

Run from repository root after installing requirements:

    python -m pytest -q -s tests/job_manager/test_central_multi_run_acceptance.py

The registry test fills all 256 entries, including 32 comparison groups, 24 visible worker calls, diagnostic and quality slots; refuses the 257th entry; verifies actual retained serialized payload lengths against packet bounds, not RSS. The Linux test uses an explicitly owned service subprocess and four independent producer reporters with real local meter, dispatch, CSV Audit and JSONL quality fixtures. It deliberately holds one quality reader, verifies other observations and heartbeat sequence advance, then releases it and corrupts another run's tail. HTTP queries must retain exact run IDs and omit raw identities. Only test-owned processes are terminated on cleanup.

`CENTRAL_RESOURCE_SAMPLE` records before/after CPU seconds, RSS KiB, threads, procfs storage read/write bytes and logical rchar/wchar for service and producer/test process. Page cache affects physical I/O; RSS endpoints are not peak memory, CPU includes test driver and fixture creation, no GPU or LLM calls, no real SQL/ES. No flaky fixed resource ceiling in hosted CI; functional isolation/capacity gates are mandatory. Use -s to see samples. Production comparison still requires same input/workload/config, central off/on, actual scheduler/sink readback, throughput/latency and peak resources over repeated trials; no production effect inferred. Browser and physical UAT pending.
