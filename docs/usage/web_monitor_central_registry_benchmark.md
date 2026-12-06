# CENTRAL-05E3A: Registry authorization measurement baseline

Run only with disposable Linux/OpenSSL test fixtures:

    python -m pytest -s tests/job_manager/test_central_pki.py -k authorization_measured_generations_and_ipc

The fixture uses a real detached-style Central Service subprocess, mTLS,
registered client leaf and real same-UID IPC; it instruments the real OpenSSL
and lease functions and delegates unchanged. No production flags, bypass,
cache, key contents, raw request, token, paths or operator identity in the
numeric sample. Compare 3 GET samples at one and four generations, actual
superseded and revoked denial, and a deliberately held real lease with
concurrent producer IPC. Print CENTRAL_REGISTRY_AUTHORIZATION_SAMPLE.

Report min/median/max (not a statistically reliable P95 at n=3), end-to-end
HTTPS latency, gate wall time, OpenSSL invocation count/wall time, lease
acquisition wall time (includes acquisition overhead), service CPU and
reaped child CPU (not total host CPU), current process RSS before/after,
and baseline/contended producer IPC latency. Denial is tested on the first
subsequent request after completed revocation, not timed from revocation
start. Samples are observations, not production SLOs, GPU measurements,
or physical LAN/browser performance. Startup, enrollment and renewal are
excluded from GET samples. No changes to live authorization or positive
cache; use observed results before deciding on 05E3B. Shutdown during long
OpenSSL operations and 16-generation stress remain separate acceptance.

The hosted offline-e2e gate also runs this exact selected fixture with capture
 disabled so the numeric sample is recoverable in CI logs. Ordinary full-suite
 pytest PASS does not establish that the sample was published. Never run the
 entire PKI suite with capture disabled just to retrieve these numbers.


## Hosted baseline, 2026-12-03

Exact HEAD #440 39e8d370b293a42eb12a8f47bd605a00b30133ba, run
47058187275 / job 144086885378: 1/4 generations median HTTPS
296.34/471.54 ms, 25/52 OpenSSL calls. Contended HTTPS 730.63 ms.
Exact HEAD #442 7ab6f73539710450faa820a8509b6629fba58478, run
47058618519 / job 144088180740: median HTTPS 282.41/454.18 ms,
25/52 calls, gate 278.95/450.73 ms, OpenSSL 277.90/448.77 ms.
Held lease: 701.25 ms HTTPS, 251.55 ms lease acquisition. Producer IPC
median baseline/contended 0.143/0.200 ms, max contended 0.381 ms.
RSS ~28.3 MiB. Superseded/revoked denied. Distinct runners and n=3;
not an A/B speedup claim or production LAN SLO.

## 05E3B combined leaf metadata candidate

Combine only serial, subject, startdate and enddate into one x509 invocation.
Check exact output shape and all previously checked fields. Canonical PEM,
DER digest, extensions, strict trust/purpose/current-time validation and
every history/revocation record remain independent and unchanged.
Expected 3 fewer invocations per generation (22/40 for 1/4 generations);
measure on fresh hosted CI, no latency threshold. No positive cache.

## #443 verified optimization
Exact HEAD 957c6637fa977590bb4d05c5609a88f408437220; run 47063228261 / job 144103646023.
One/four generations: 22/40 calls (formerly 25/52), median HTTPS 291.60/439.65 ms.
IPC baseline/contended median 0.229/0.226 ms. Old and revoked leaves denied.
Call-count reduction proven; different runners and n=3 do not prove latency speedup.

## 05E3 capacity follow-up
The selected fixture has baseline and capacity parameters. Baseline retains its
original sample schema. Capacity builds all 16 actual generations with fresh
RSA keys and the real renewal API. It verifies HTTPS access at the boundary,
rejects a 17th CSR without modifying history, rejects first and 15th leaves,
rejects a corrupt oldest record without fallback, restores the fixture record
and confirms latest revocation denies access. Producer IPC remains available.
Separate CENTRAL_REGISTRY_CAPACITY_SAMPLE includes 1/4/16 generation timings,
call counts and denial evidence; 4-generation lock contention is identified.
No time-based performance assertion; no deployment or production credentials.

## Verified 16-generation capacity
#446 exact HEAD 09c2f72d2cdfb4acd145b4591e485a3fe7eff2c9, CI 47067028767/job 144116582063: 22/40/112 calls and median HTTPS 292.72/439.94/1032.46 ms at 1/4/16 generations. 16-gen median RSS after 28812 KiB. 4-gen held-lease IPC median 0.264 ms vs 0.213 ms baseline. Overflow, old/predecessor, corrupt ancestor and revoked denied. Hosted n=3 per group, no physical SLO.
