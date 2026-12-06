# CENTRAL-05E3D: cancellation during authorization lease wait

The original #436 fixture established the bounded-close limitation. This
follow-up passes the Dashboard stop event to read-only Registry authorization
and the shared PKI acquisition loop. Cancellation before lock acquisition
returns unavailable; a lock acquired concurrently with cancellation is closed.
No cancellation option is accepted for revocation mutations. No change to
normal lease ownership, certificate verification, current-generation or
revocation checks, or the 20s acquisition bound.

The real TLS contention fixture now requires the HTTP worker to exit while
the other process/thread still owns the lease. It emits numeric close timing
and cancellation outcome; no hard production time guarantee. Other tests
cover cancellation concurrent with successful acquisition and read-only status.
In-flight OpenSSL operations after successful lock acquisition, maintenance
worker operations, and administrator writes are not interrupted by this change.
No live rollout; independent security review and physical stress UAT pending.
