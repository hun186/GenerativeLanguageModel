# CENTRAL-05E4G: explicit offline new-store recovery (candidate)

The existing backup verifier validates a disposable copy. This distinct
administrator command can retain a fully verified copy **only at a previously
absent absolute destination** under a trusted owner-only offline parent.
Do not use production paths or an active runtime directory. Use independently
encrypted storage; CA/server keys remain plaintext in the recovered Store.

    python -m czjLLM.job_manager.central_pki_offline_recovery BACKUP_FILE --destination NEW_STORE --host PRIVATE_IPV4 --expected-server-ca-sha256 SERVER_PIN --expected-client-ca-sha256 CLIENT_PIN --expected-archive-sha256 ARCHIVE_PIN --expected-operator-state-sha256 CURRENT_STATE_PIN --confirm-offline-recovery

All four pins must be independently trusted; the operator-state reference must
describe the latest authorized state, not merely the archive's own receipt.
Validate exact bounded archive, dual roots, complete registry, and state.
Stage under the destination parent; fsync files/directories; Linux renameat2
RENAME_NOREPLACE atomically publishes the complete directory. Unsupported
kernel/libc/filesystem fails closed; never fall back to replacing rename.
Reject existing destinations, including empty dirs/symlinks, and workspace
ancestors with PKI or singleton markers. No service, ENV, runtime, or source
store modifications.

Exit0 recovered/new_store_created=true, freshness_proven=false,
service_started=false, live_restore_performed=false. Exit3 unavailable;
a failure after rename may leave a complete but durability-unconfirmed Store.
Do not activate or overwrite it; investigate and independently reverify.
Crash residue may contain keys. Cleanup is not secure erasure.
Same-UID/clock/filesystem trust remains. No automatic freshness, rollback
protection, root rotation, or activation approval. Separate physical/security
gates and deliberate service configuration required.
