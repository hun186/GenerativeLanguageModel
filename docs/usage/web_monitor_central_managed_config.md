# CENTRAL-05D2: opt-in ENV managed Registry HTTPS (candidate)

Set GLM_UI_MODE=central, GLM_WEB_REMOTE=mtls, GLM_WEB_HOST to the exact private
IPv4, GLM_WEB_PORT (1–65535, default 9010), and all three:
GLM_CENTRAL_OPERATOR_PKI_DIR, GLM_CENTRAL_SERVER_CA_SHA256,
GLM_CENTRAL_CLIENT_CA_SHA256. Provision the persistent PKI first. Do not set
manual GLM_WEB_TLS_CERT/KEY/CLIENT_CA. Partial/conflicting explicit config
disables creation of the Central runtime reporter; it never starts a weaker
listener. Without the new settings, legacy local/manual behavior is unchanged.

The monitoring worker passes explicit flags to the owned detached singleton.
Read-only same-UID IPC registry-config-v1 returns the SHA-256 of the canonical
configured directory, host, requested port and both pins, only after successful
Registry dashboard startup. Explicit Registry callers require a matching digest,
not plain ping. Existing legacy or mismatched service is not killed, reconfigured
or used by that caller; missing/old protocol fails closed. No token or key in the
digest or reply. Port 0 is permitted only in programmatic tests/CLI, not ENV.
A matching digest describes startup configuration, not continuous TLS health or
physical reachability; per-GET registry checks still apply. Local producer
publication and discovery are separate IPC exchanges; a service restart between
them is not atomic and producer ACK is never remote HTTPS readiness evidence.
No automatic root creation, renewal, migration, rollout or remote health claim.
