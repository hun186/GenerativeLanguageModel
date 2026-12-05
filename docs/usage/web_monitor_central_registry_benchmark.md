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
