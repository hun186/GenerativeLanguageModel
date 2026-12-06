# CENTRAL-05E3E: cancellation during read-only cryptographic verification

The #441 lock wait cancellation is extended into the actual crypto runner,
only when a read-only operator status request carries a stop event. Scope
the event to the calling context and reset it even on failure. The existing
administrative and maintenance subprocess.run path is unchanged.

Use a direct child with the same trusted executable, argument array, private
umask, sanitized environment, no shell, no inherited descriptors, and 30s
operation deadline. Poll communicate with at most 100ms waits, check the
stop event before spawn and after completion, kill and reap an active
direct child before releasing the PKI lease. No group-wide kill, no positive
authorization cache and no success on partial verification.

Tests use a real controlled sleeping child to exercise cancellation/reaping,
real OpenSSL success, and an actual persistent PKI status/revoke after
cancellation. The controlled child is not a measured production OpenSSL
workload. An uninterruptible kernel operation or process creation can still
delay shutdown; no hard cancellation wall-clock guarantee, descendant
process management, or cancellation of administrator/maintenance writes.
Independent security review and physical stress acceptance remain required.
