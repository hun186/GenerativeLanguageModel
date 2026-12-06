# CENTRAL-05C3B: local operator renewal and history (candidate)

Use a fresh device-generated RSA key and CSR; the private key stays on the
device. Trusted local admin confirms identity, both root pins and the exact
current leaf fingerprint. Explicit renewal only, no automatic enrollment:

    python -m czjLLM.job_manager.central_operator_renewal /absolute/private/pki --operator-id operator-1 --csr next.csr --expected-server-ca-sha256 SERVER_PIN --expected-client-ca-sha256 CLIENT_PIN --expected-leaf-sha256 CURRENT_LEAF_PIN

For read-only history use --history instead of --csr and --expected-leaf-sha256.
Both commands verify the entire bounded generation chain. Renewal accepts a
valid or expired current leaf, never revoked or not-yet-valid. Every new key
must differ from all prior keys for this ID. The new 90-day certificate,
registration and exact predecessor link are staged and atomically published
in successor-v1 beneath the previous record; original files remain unchanged.
The maximum is 16 generations including the original. At capacity, fail
closed; future bounded archival/rotation policy required. Never delete old
records to bypass this limit. History labels older records superseded;
management queries/revocation always target the latest verified generation.
A corrupt/missing partial successor or wrong link fails closed; complete
privileged deletion/rollback cannot be detected without external state.
The admin, same UID, clock and OpenSSL 3 remain trusted. A post-rename fsync
failure can be ambiguous; inspect before retry. CLI status does not authorize
network access: tls_revocation_enforced=false. Existing TLS clients can still
present old cryptographically valid certificates until the live peer registry
gate is implemented. No listener/deployment/CRL or automatic renewal.
