# CENTRAL-05C3C: standalone registry-backed HTTPS (candidate)

Explicit local Linux administration only. Provision server identity, independent
client CA, and at least the private operators-v1 registry first. Record both
CA fingerprints independently. No daemon integration or automatic remote bind.

    GLM_WEB_REMOTE=mtls GLM_WEB_HOST=127.0.0.1 python -m czjLLM.job_manager.central_dashboard RUNTIME_DIR --mtls --operator-pki-dir PKI_DIR --expected-server-ca-sha256 SERVER_PIN --expected-client-ca-sha256 CLIENT_PIN

Do not set manual GLM_WEB_TLS_CERT/KEY/CLIENT_CA in registry mode. Startup
verifies both pinned roots and the host-bound server identity under the PKI
lease, then loads those exact files into CERT_REQUIRED TLS. Existing manual
--mtls mode and loopback mode retain their previous behavior; neither claims
registry enforcement. No downgrade if registry setup fails.

Every GET (including assets) checks the actual TLS socket's peer DER SHA-256,
uses its single admin-assigned CN only as a registry locator, validates the
current generation with both pins under the shared lease, and rejects unknown,
expired, superseded, revoked or malformed identities with generic 403. Existing
API bearer and Host/Origin checks remain. No HTTP-supplied ID or positive cache.
Each response closes the HTTP connection as before. Revocation applies at
request admission, not retroactively to a request already admitted.
The management CLI still reports tls_revocation_enforced=false because it
cannot infer which listener mode is deployed.

This is read-only dashboard admission, not general RBAC, CRL, or authentication
of a human beyond the credential. Full chain validation invokes OpenSSL under
a shared lease on each GET; latency, contention, availability and workload
capacity require physical acceptance before rollout. Same-UID/clock trust and
privileged rollback limitations remain. No production deployment authorized.
