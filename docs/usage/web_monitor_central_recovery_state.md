# CENTRAL-05E4F: independent operator-state receipt comparison (candidate)

Versioned canonical JSON hashes host, both CA pins, counts and sorted paths
and hashes of every validated operator registry file (all leaf certificates,
registration, predecessor, revocation). Excludes server leaf/key, CA private
keys and lock bytes. Benign formatting changes may cause conservative mismatch.
Capture requires a complete valid source, with the shared PKI lease.
No operator identities, paths, key or leaf bytes printed.

    python -m czjLLM.job_manager.central_pki_recovery_state capture PKI_DIR --host PRIVATE_IPV4 --expected-server-ca-sha256 SERVER_PIN --expected-client-ca-sha256 CLIENT_PIN

Retain operator_state_sha256 and release/date independently, access-controlled.
Re-capture after every approved enrollment, renewal and revocation; reconcile
ambiguous mutations/fsync before accepting evidence. Coordinate capture/export
with other admins. Separate capture and export are not atomic together; verify
the exact pair.

    python -m czjLLM.job_manager.central_pki_recovery_state verify BACKUP_FILE --workspace PRIVATE_WORKSPACE --host PRIVATE_IPV4 --expected-server-ca-sha256 SERVER_PIN --expected-client-ca-sha256 CLIENT_PIN --expected-archive-sha256 ARCHIVE_PIN --expected-operator-state-sha256 STATE_PIN --confirm-private-workspace

Reuses disposable archive verification and revalidates stage under a lease.
Requires exact equality with independent state pin. Exit0 captured/matched,
exit3 unavailable. No partial acceptance, reconciliation or live publication.
Old backup with old reference can still match: not automatic rollback defense,
freshness or live recovery authorization. Never trust a receipt derived from
the candidate archive. Expired server identity requires separate recovery.
