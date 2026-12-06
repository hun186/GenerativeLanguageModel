# CENTRAL-05D1: explicit singleton Registry HTTPS (candidate)

Provision the host-bound server identity, independent client CA and operator
registry beforehand. Runtime and persistent PKI roots must be owner-private
and disjoint. Keep independently recorded root pins.

    python -m czjLLM.job_manager.central_service RUNTIME_DIR --dashboard-port 9010 --operator-pki-dir PKI_DIR --operator-host PRIVATE_IPV4 --expected-server-ca-sha256 SERVER_PIN --expected-client-ca-sha256 CLIENT_PIN

All registry arguments and port must be supplied together. The singleton owns
one HTTPS dashboard with the real live registry providers and same-UID Unix
IPC. Explicit Registry startup failure exits 3, cleans the socket and never
falls back to HTTP or IPC-only readiness. Legacy local invocation is unchanged.
Discover the private URL using the existing interactive
central_dashboard RUNTIME_DIR --link command. Never log/share its token.
Discovery validates bounded loopback HTTP (legacy) or private IPv4 HTTPS only.
TLS + Registry exact latest leaf + API bearer + Host/Origin remain enforced.
Revocation applies to later HTTP requests, independently of local producer IPC.

05D1 is explicit startup only. ENV/autostart and existing-daemon configuration
matching are 05D2; never assume an existing daemon changed mode. No automatic
provisioning or renewal. Per-request OpenSSL/lease cost, shutdown during long
authorization, physical browser/remote UAT, backups and independent security
review are pending. No deployment.
