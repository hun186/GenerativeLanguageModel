# CENTRAL-05B1 persistent server PKI (candidate)

Linux + OpenSSL CLI; no new mandatory package. This explicit first-use
provisioner is not yet connected to daemon startup or client enrollment.
Choose a dedicated durable owner-only directory outside the repository,
temporary runtime tree and shared filesystem. Its parent must exist and
ancestors must be trusted (no symlinks or untrusted writable directories).
Example from repository root:

    python -m czjLLM.job_manager.central_pki "$HOME/.glm-central-pki" --host 127.0.0.1

An owner-only persistent lease serializes first-use provisioning. The
complete identity-v1 directory is staged privately, validated, fsynced and
published atomically. Subsequent invocation verifies rather than replaces
the CA and server pair; exact configured IP SAN must match. The server-only
CA has a 10-year lifetime, server leaf 397 days. CA and leaf keys remain
owner-only; only the public CA SHA256 fingerprint is printed. Keep the
private keys outside Git, logs and chat; verify CA fingerprint out of band
before trusting its public certificate. Do not enroll this server-only
CA as a client CA. Client enrollment/auth is a separate stage.

Expired, mismatched, partial, unsafe or corrupt existing material is
refused without regeneration. A missing whole store cannot be distinguished
from first use; back it up securely and do not delete/recreate it to fix
errors. Crash before publish may leave private staging remnants; no
published partial identity is accepted, and unrelated remnants are never
automatically deleted. Explicit renewal/recovery preserving CA, client CA,
certificate revocation, managed TLS and operator deployment are separate.
No listener is opened by the command; no production/physical UAT claimed.
Trusted executable/PATH and same-UID filesystem assumed. Tests use disposable
PKI, two concurrent processes, byte-preserving reuse, signing failure and
unsafe/partial identity rejection. Hosted CI pending.
