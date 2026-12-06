# Registry record hardening (CENTRAL-05E3 supplementary)

Bounded records can still contain deeply nested JSON. Normalize decoding or
serialization recursion/format errors to PKIUnavailable; HTTP admission
continues to deny malformed state rather than drop the connection unexpectedly.

If revocation was atomically published but directory fsync failed, status
inspection can already observe the marker. An exact idempotent revocation
retry must repeat the directory fsync before returning success. No marker
overwrite, deletion, rollback or permission to renew a revoked operator.
A read-only status is an observation, not evidence of a successful durability
barrier. Same-UID and privileged rollback limitations remain.
