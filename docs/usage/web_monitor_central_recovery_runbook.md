# Central PKI offline recovery decisions and deployment gates (05E4D/05E5)

Candidate operator runbook. Existing tools support verified backup export and
disposable verification, not an approved automated live restore. Do not execute
against production until the exact release and security gates are approved.

## Prepare independent evidence and private storage

Record the accepted release, configured private IPv4, both independently
trusted CA DER SHA-256 pins, current operator generations and revocation
inventory independently of the archive. Keep this evidence access-controlled.
Never put keys or bearer URLs in project memory, GitHub or support logs.
Use separate owner-private PKI/runtime roots and an owner-private backup
destination and workspace on independently encrypted offline storage.
The ZIP contains plaintext CA/server private keys; permissions do not prove
encryption. Operator-device keys require separate custody.

## Export and verify

Use the existing local Linux CLI from the accepted release. Substitute
administrator-controlled absolute paths and independently recorded pins.
Stop on any nonzero exit.

```bash
python -m czjLLM.job_manager.central_pki_backup "$PKI_DIR" \
  --host "$PRIVATE_IPV4" --expected-server-ca-sha256 "$SERVER_PIN" \
  --expected-client-ca-sha256 "$CLIENT_PIN"

python -m czjLLM.job_manager.central_pki_backup "$PKI_DIR" \
  --host "$PRIVATE_IPV4" --expected-server-ca-sha256 "$SERVER_PIN" \
  --expected-client-ca-sha256 "$CLIENT_PIN" \
  --export-file "$NEW_BACKUP_FILE" --confirm-private-backup
```

Require status exported, backup_created=true. Independently record
archive_sha256 with date/release/inventory. Post-publication fsync failure
can leave a complete file with ambiguous durability; inspect privately,
never overwrite or assume failure means absent.

```bash
python -m czjLLM.job_manager.central_pki_backup_verify "$NEW_BACKUP_FILE" \
  --workspace "$PRIVATE_WORKSPACE" --host "$PRIVATE_IPV4" \
  --expected-server-ca-sha256 "$SERVER_PIN" \
  --expected-client-ca-sha256 "$CLIENT_PIN" \
  --expected-archive-sha256 "$ARCHIVE_PIN" --confirm-private-workspace
```

Require exit 0, status verified, restore_verified=true,
live_restore_performed=false, matching aggregate inventory. The verifier
removes its disposable staging directory; ordinary cleanup is not secure
erasure. Verification is neither off-host durability nor a recovered service.
Do not bypass a rejection with generic ZIP extraction.

## Recovery decision

| Condition | Action |
| --- | --- |
| Valid leaf near expiry | Explicit maintenance or approved timer; confirm served leaf separately. |
| Missing/expired/corrupt leaf, intact pinned CA and server key | Isolate remote access; explicit leaf renewal only if validation succeeds. |
| CA/key lost, invalid registry or missing history | Preserve evidence; require approved offline recovery/new trust establishment. Never silently initialize. |
| Suspected private-key compromise | Isolate and investigate; revoke/re-enroll or establish new trust with independently distributed pins. Old backup is not a compromise remedy. |
| Unknown backup freshness or later operator changes | Block remote admission until latest generations and all post-backup revocations are reconciled. |
| Archive, pins, permission or verification failure | Quarantine; no fallback to unverified archive or HTTP. |

For intact pinned server root/key, existing explicit leaf-only recovery:

```bash
python -m czjLLM.job_manager.central_pki "$PKI_DIR" \
  --host "$PRIVATE_IPV4" --renew --expected-ca-sha256 "$SERVER_PIN"
```

Successful renewal means disk publication, not served TLS context update.
Never invoke initialization to recover a missing trust root. Whole-store reconstruction may use the new-store recovery candidate after
approval; never overwrite live PKI with an archive or verification stage.

## Controlled upgrade and physical acceptance

Require exact-head CI/secret scan, formal Code Review, independent Security
Review, resolved findings, accepted parents and applicable owner approval.
Coordinate a maintenance window with active producers; no automatic daemon
takeover. registry-config-v2 includes exact maintenance policy; v1 managed
daemons do not satisfy v2 readiness. Legacy local IPC is separate.

Record actual physical evidence:
- Authorized current operator with pinned server CA and correct bearer:
  HTTPS assets/API succeed.
- Wrong/missing client cert, wrong bearer, superseded/revoked leaf,
  wrong Host/Origin and plaintext HTTP rejected according to route contract.
- Renewal changes served leaf while trust root, URL, process and run data
  remain unchanged. Detected reload failure blocks new TLS admission
  while local IPC continues; validated recovery required, no HTTP fallback.
- LAN/browser, multi-producer resource/latency and shutdown stress evidence.
- Backup verification on encrypted storage and independent reconciliation
  of all current operator state before any restoration.

Missing evidence blocks rollout. Same-UID, clock/filesystem and privileged
rollback limitations remain. No deployment or physical recovery claim.

See [preflight](web_monitor_central_backup_preflight.md),
[export](web_monitor_central_backup_export.md),
[verification](web_monitor_central_backup_verify.md),
[maintenance](web_monitor_central_server_maintenance.md),
[managed configuration](web_monitor_central_managed_config.md),
[TLS lifecycle](web_monitor_central_tls_maintenance.md), and
[benchmark](web_monitor_central_registry_benchmark.md).

See [independent operator-state receipt comparison](web_monitor_central_recovery_state.md). Require a current independently retained receipt, never one derived from the candidate archive. Matching is not live restore approval.

For new exports, retain the paired archive_sha256/operator_state_sha256 from
one successful leased operation; compare with independently retained current
operator state at recovery time. A paired receipt alone never proves freshness.

See [offline new-store recovery](web_monitor_central_offline_recovery.md). The command never activates the restored Store; require separate approval and physical acceptance.
