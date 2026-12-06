# CENTRAL-05C3A: local status and revocation record (candidate)

On the trusted Linux Central administrator account:

    python -m czjLLM.job_manager.central_operator_management /absolute/private/pki --operator-id operator-1 --expected-server-ca-sha256 SERVER_PIN --expected-client-ca-sha256 CLIENT_PIN

Add --revoke-sha256 CERTIFICATE_FINGERPRINT to revoke the exact registered
leaf. Both pinned roots, cert fingerprint/serial/subject/role/expiry and
canonical registration are checked. Status: valid, not_yet_valid, expired,
revoked. Corrupt or unsafe records fail closed. Exact repeated revocation is
idempotent. The owner-only marker is published under the shared PKI lease.
Original registration/cert are untouched. Exit 0 reports verified state,
not permission to connect. Exit 3 reports unavailable.

**The TLS listener does not yet enforce revocation.** Output explicitly
reports tls_revocation_enforced=false. Later peer authorization must check
the actual peer leaf and revocation on every request, including reused
connections. No CRL, renewal, registry deletion, role assignment or rollout.
Trusted local administrator, same UID, executable and clock remain assumptions;
no privileged rollback defense. A post-rename fsync failure can be ambiguous;
inspect state before retry. Protected backup and independent review required.
