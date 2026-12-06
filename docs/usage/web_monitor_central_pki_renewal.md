# CENTRAL-05B2 explicit leaf renewal (candidate)

Use the independently recorded CA SHA-256 fingerprint, not a fingerprint
obtained from an unverified replacement store. From repository root:

    python -m czjLLM.job_manager.central_pki "$HOME/.glm-central-pki" --host 127.0.0.1 --renew --expected-ca-sha256 EXPECTED_FINGERPRINT

The existing owner-only store and server key must exist. The CA must
validate, match the pin and have sufficient remaining lifetime for a
397-day leaf. The existing private key must pass consistency checks.
The same lease serializes issuance and reuse. A new leaf for the explicit
IP is signed in private staging, validated by strict chain/IP/key checks,
fsynced, then atomically replaces only server.pem. CA and server key
bytes are retained. Absent or corrupt regular leaf may be explicitly
recovered; unsafe file locators, missing key/store, invalid or expired CA
are refused. A failure before replacement leaves old bytes unchanged.
A failure after replacement but before directory fsync is ambiguous:
verify the current identity and CA pin before retrying.

This is explicit leaf renewal, not key rotation, automatic expiry policy,
hot reload, or backup restore. Running listeners retain their loaded
SSLContext until controlled restart/reload; never interrupt a live GLM
job merely to renew. Do not renew a compromised key; use a separately
approved rotation/re-enrollment procedure. Keep secure offline backups,
never share CA/key contents. Client CA/enrollment/managed HTTPS remain
separate. Disposable real OpenSSL renewal/recovery tests and failure
regressions added; Hosted CI and physical UAT pending.
