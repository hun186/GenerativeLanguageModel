# CENTRAL-05E4B: explicit private backup export (candidate)

Use the preflight CLI with --export-file ABSOLUTE_NEW_FILE
--confirm-private-backup, both independently recorded CA pins and exact host.
Destination parent must already be owner-only, trusted, separate from source.
No overwrite, symlink target, or implicit backup destination.

WARNING: the ZIP contains plaintext private CA/server keys and operator
history. It is not encrypted by GLM. Use independently encrypted,
access-controlled offline storage and approved custody; never upload, email,
commit, or sync it. Acknowledgment does not verify storage encryption.
Operator-device private keys are never in this store.

Under the source lease validate complete inventory, copy only allowed files
into an owner-only temporary ZIP_STORED archive, bound sizes, fsync, calculate
SHA-256, publish by exclusive hardlink and fsync destination parent.
Post-link failure may leave a complete file with ambiguous durability;
inspect rather than overwrite. Crash can leave private staging. Same-UID
hostile edits and privileged rollback are outside the boundary.

Exit 0 status exported, aggregate counts, archive_sha256,
backup_created=true, restore_verified=false. Record digest independently.
No automatic job, extraction, remote transfer or live restore.

## Paired operator-state receipt
Successful export also returns operator_state_sha256 from the exact registry
bytes written to the archive, under the same lease, and freshness_proven=false.
The format matches central_pki_recovery_state capture/verify. Retain both pins
independently; a later enrollment/renewal/revocation invalidates the old state
as a current reference. This is not an automatically updated receipt or a
live restoration authorization. A failed publication emits no success receipt.
