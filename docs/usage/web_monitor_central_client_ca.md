# CENTRAL-05C1 independent client CA (candidate)

Explicitly provision an independent client-authentication CA after server PKI
has been initialized and its fingerprint independently verified:

    python -m czjLLM.job_manager.central_client_ca "$HOME/.glm-central-pki" --expected-server-ca-sha256 EXPECTED_FINGERPRINT

The existing server CA is checked and pinned. Client root is created under
client-ca-v1 using the same private persistent lease and atomic publication.
CA constraints, signing usage, clientAuth EKU, key consistency and separation
from the server CA are verified. Both CA keypairs must be distinct.
No automatic overwrite or rotation; missing server root, incorrect pin,
partial client store or wrong CA role fails closed. Only public fingerprints
are output. Keep the CA key offline/protected from unauthorized access;
do not trust client CA as a server CA or distribute either private CA key.
No client enrollment, authorization/revocation, listener config or daemon
startup change yet. Those are separate gates. Explicitly record the client
CA fingerprint for future enrollment. Same-UID filesystem/executable trust
assumed; no physical deployment. Tests use disposable roots, simultaneous
initialization, real strict verification of client-only leaf, failed signing,
pin mismatch and wrong-role store. Hosted CI pending.
