# CENTRAL-05E4A: backup source preflight (candidate)

    python -m czjLLM.job_manager.central_pki_backup PKI_DIR --host PRIVATE_IPV4 --expected-server-ca-sha256 SERVER_PIN --expected-client-ca-sha256 CLIENT_PIN

Explicit local Linux preflight only. Validates both pinned CA roots, current
host-bound server identity, canonical leaf and every operator generation under
the shared lease. Exact allowlisted inventory; no symlink, hardlink, unknown
file, abandoned stage, or unbounded scan. Cap 128 operators, 16 generations per
operator, 64 MiB of verified files. Expired/superseded/revoked operator history
is preserved as evidence; the current server identity must be valid. Requires
an existing complete registry. The existing lock inode is excluded from any
future export; acquisition may create the normal lock file if absent, so this
is not a forensic read-only filesystem mount.

Exit 0 reports only aggregate counts/bytes and backup_created=false,
restore_verified=false; exit 3 unavailable. No keys, identifiers, filenames
or paths in output. No export, restore, encryption, off-host storage, recovery
guarantee, rollback detection or production deployment in this slice.
