# CENTRAL-05E2: explicit managed TLS maintenance and context replacement

Use the 05D1 managed Registry CLI with optional --maintenance-days 30 and
--maintenance-interval 3600 (seconds, integer 1–86400). Default: no timer.
The interval is after each tick, not a real-time guarantee. ENV propagation is opt-in via GLM_CENTRAL_MAINTENANCE_DAYS and
GLM_CENTRAL_MAINTENANCE_INTERVAL. The v2 config digest includes timer policy
and TLS startup configuration, not live health.

A separate daemon worker waits, runs pinned valid-leaf maintenance, then
builds a fresh fully verified TLS context and matching leaf hash under the
PKI lease. Publish the context under the socket admission lock. New sockets
use the new context; already admitted sockets keep their original context.
Unchanged valid leaf avoids replacing the context. Registry and bearer remain
unchanged; no listener rebind, daemon restart or Run Registry reset.

On a detected maintenance/reload failure, block new TLS admissions and hide
the private URL in IPC discovery; retain HTTPS scheme and local IPC. A later
successful validated tick can recover. Never fall back to plaintext. Loaded
leaf expiry is checked at every new socket admission, including without timer.
Failure detection is periodic, not immediate filesystem monitoring. No
retroactive cancellation of a request already admitted.

Shutdown signals both workers, closes the active socket, bounds joins to 2s
each; no context publication after stop. A PKI tick already in progress can
finish disk renewal or be interrupted by process exit; atomic publication and
existing post-rename fsync ambiguity apply. No guarantee that all OpenSSL
children exit within the join window. Physical latency, shutdown stress,
backup, independent security review and rollout remain pending.
