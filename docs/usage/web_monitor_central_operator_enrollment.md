# CENTRAL-05C2: explicit operator CSR enrollment (candidate)

Trusted Linux Central administrator only. Operator generates RSA 2048/3072/4096
key and single PEM PKCS#10 CSR on their own device, transfers only CSR via an
authenticated channel. Administrator verifies requester identity and binds ID.

    python -m czjLLM.job_manager.central_operator_enrollment /absolute/private/pki --operator-id operator-1 --csr request.csr --expected-server-ca-sha256 SERVER_PIN --expected-client-ca-sha256 CLIENT_PIN

OpenSSL 3 required. IDs lowercase ASCII 1–64, initial letter/digit, then letters,
digits, hyphen or underscore. CSR max 64 KiB, canonical PEM (CRLF accepted).
Both existing roots must validate, be distinct, match independent pins.
Fixed 90-day clientAuth-only leaf; ignores requested extensions and replaces
subject with administrator-selected CN. No automatic root creation/replacement.
Signed certificate and registration JSON atomically published under
operators-v1/ID (owner-only). CLI returns status, serial, certificate fingerprint;
transfer certificate.pem to operator using authenticated channel. No operator
key generated, transmitted or stored at Central. Existing ID or unsafe/partial
locator fails closed. No renewal/revocation/RBAC/HTTP/daemon integration yet.
Trust local admin, same UID, executable and clock. Registry loss/rollback,
key sharing, copied CSR identity and post-rename fsync ambiguity remain
limitations. Protected backup required. A certificate is not application
authorization. Fresh CI, code review, independent security gate required.
