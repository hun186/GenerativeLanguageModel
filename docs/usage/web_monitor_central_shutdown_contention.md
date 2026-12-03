# CENTRAL-05E3 shutdown contention evidence

Run disposable real Linux TLS/PKI fixture:
    python -m pytest -s tests/job_manager/test_central_pki.py -k registry_dashboard_close_during_real_lease_wait

Hold a real PKI lease, synchronize on a failed real flock, close the managed
listener, and observe socket closure, no new link/context publication, failed
client request, and eventual HTTP worker exit once the lease is released.
Record close time and worker state, not a production time guarantee.

This regression intentionally documents the current limitation: bounded
join can return while authorization still waits. Do not interpret closed
listener as cancelled OpenSSL work. No change to production shutdown policy.
A cancellable lease wait and operation-level subprocess cancellation remain
separate hardening decisions. No physical UAT or deployment.
