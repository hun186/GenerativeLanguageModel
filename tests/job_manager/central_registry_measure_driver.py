"""Test-only Central Registry authorization instrumentation.

Runs the real service and delegates every security operation unchanged.
Only numeric measurements and fixture admission booleans leave this process.
Never invoke against a production PKI or runtime.
"""
import json
from pathlib import Path
import resource
import sys
import time

from czjLLM.job_manager import central_pki as pki
from czjLLM.job_manager import central_client_ca as client_ca
from czjLLM.job_manager import central_operator_management as management
from czjLLM.job_manager import central_operator_gate as gate
from czjLLM.job_manager import central_service as service


def main():
    counts = {"openssl_calls": 0, "openssl_seconds": 0.0, "lease_wait_seconds": 0.0}
    original_openssl = pki._openssl
    original_acquire = management._acquire
    original_allows = gate.OperatorRegistryTLS.allows
    original_try_acquire = pki.SingletonLease.try_acquire
    measuring_lease = False
    conflict_reported = False

    def measured_try_acquire(cls, directory):
        nonlocal conflict_reported
        result = original_try_acquire(directory)
        if measuring_lease and result is None and not conflict_reported:
            conflict_reported = True
            print("LEASE_CONTENDED", flush=True)
        return result

    def measured_openssl(*args, **kwargs):
        start = time.monotonic()
        try:
            return original_openssl(*args, **kwargs)
        finally:
            counts["openssl_calls"] += 1
            counts["openssl_seconds"] += time.monotonic() - start

    def measured_acquire(*args, **kwargs):
        nonlocal measuring_lease, conflict_reported
        measuring_lease = True
        conflict_reported = False
        start = time.monotonic()
        try:
            return original_acquire(*args, **kwargs)
        finally:
            counts["lease_wait_seconds"] += time.monotonic() - start
            measuring_lease = False

    def cpu():
        own = resource.getrusage(resource.RUSAGE_SELF)
        children = resource.getrusage(resource.RUSAGE_CHILDREN)
        return (own.ru_utime+own.ru_stime, children.ru_utime+children.ru_stime)

    def rss():
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
        raise RuntimeError("RSS unavailable")

    def measured_allows(self, conn, **kwargs):
        for key in counts:
            counts[key] = 0 if key == "openssl_calls" else 0.0
        start = time.monotonic()
        before = cpu()
        rss_before = rss()
        print("GATE_BEGIN", flush=True)
        allowed = original_allows(self, conn, **kwargs)
        after = cpu()
        report = {**counts, "allowed": allowed,
                  "authorization_seconds": time.monotonic()-start,
                  "service_cpu_seconds": after[0]-before[0],
                  "reaped_child_cpu_seconds": after[1]-before[1],
                  "rss_before_kib": rss_before, "rss_after_kib": rss()}
        print("GATE_SAMPLE="+json.dumps(report, sort_keys=True), flush=True)
        return allowed

    # Imported aliases must be instrumented as well as the defining module.
    for module in (pki, client_ca, management):
        module._openssl = measured_openssl
    management._acquire = measured_acquire
    pki.SingletonLease.try_acquire = classmethod(measured_try_acquire)
    gate.OperatorRegistryTLS.allows = measured_allows
    return service.main()


if __name__ == "__main__":
    raise SystemExit(main())
