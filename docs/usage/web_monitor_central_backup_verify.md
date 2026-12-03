# CENTRAL-05E4C: isolated backup verification (candidate)

    python -m czjLLM.job_manager.central_pki_backup_verify BACKUP_FILE --workspace PRIVATE_WORKSPACE --host PRIVATE_IPV4 --expected-server-ca-sha256 SERVER_PIN --expected-client-ca-sha256 CLIENT_PIN --expected-archive-sha256 ARCHIVE_PIN --confirm-private-workspace

Explicit offline local verification only. Both CA pins and archive SHA-256
must have been recorded independently; a digest supplied by an untrusted
archive is not authentication. Workspace and archive parent must be owner-only,
trusted and on independently encrypted storage. Temporary copies contain
plaintext keys; ordinary cleanup is not secure erasure, crash residue possible.

Bound archive size, directory size/count, entries and total extracted bytes.
Accept only exact uncompressed file paths/types from the exporter, no absolute
or traversal names, duplicates, links, extra metadata or unknown files.
Use exclusive private creation, no extractall. Verify hash before and after
read, reconstruct in disposable stage, validate both roots, current server
identity and every operator generation/marker under a lease, compare inventory.
Delete stage after validation. Exit0 aggregate status verified,
restore_verified=true, live_restore_performed=false. Exit3 unavailable.
A verified snapshot may be stale; no protection against independently
approved older backup rollback, no proof of off-host durability or live
deployment. An expired server certificate still requires explicit recovery.

See [operator recovery decisions and deployment gates](web_monitor_central_recovery_runbook.md). Verification is not live recovery.

## Isolated HTTPS acceptance fixture
The verifier's internal context-managed stage is shared with the real
loopback HTTPS test. No public API/CLI exposes a retained stage. Test with
two operators and three real leaf generations; compare server leaf DER,
current/old/revoked admission, bearer requirement, and a new revocation
inside the disposable store. Close the listener, remove the entire stage,
verify original source bytes and archive unchanged. This is a test of
restored authorization, not a live restore or physical host recovery.
