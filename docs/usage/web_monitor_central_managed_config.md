# CENTRAL-05D2: opt-in ENV managed Registry HTTPS (candidate)

Set GLM_UI_MODE=central, GLM_WEB_REMOTE=mtls, GLM_WEB_HOST to the exact private
IPv4, GLM_WEB_PORT (1–65535, default 9010), and all three:
GLM_CENTRAL_OPERATOR_PKI_DIR, GLM_CENTRAL_SERVER_CA_SHA256,
GLM_CENTRAL_CLIENT_CA_SHA256. Provision the persistent PKI first. Do not set
manual GLM_WEB_TLS_CERT/KEY/CLIENT_CA. Partial/conflicting explicit config
disables creation of the Central runtime reporter; it never starts a weaker
listener. Without the new settings, legacy local/manual behavior is unchanged.

The monitoring worker passes explicit flags to the owned detached singleton.
Read-only same-UID IPC registry-config-v2 returns the SHA-256 of the canonical
configured directory, host, requested port, both pins and exact maintenance policy, only after successful
Registry dashboard startup. Explicit Registry callers require a matching digest,
not plain ping. Existing legacy or mismatched service is not killed, reconfigured
or used by that caller; missing/old protocol fails closed. No token or key in the
digest or reply. Port 0 is permitted only in programmatic tests/CLI, not ENV.
A matching digest describes startup configuration, not continuous TLS health or
physical reachability; per-GET registry checks still apply. Producer ACK is never remote HTTPS readiness evidence.
No automatic root creation, migration, rollout or remote health claim. Renewal is off by default.

## Explicit maintenance policy

Optional GLM_CENTRAL_MAINTENANCE_DAYS=30 (1–90) and
GLM_CENTRAL_MAINTENANCE_INTERVAL=3600 (seconds, 1–86400). Interval requires
explicit days; both require complete Registry HTTPS. Invalid/partial values
fail closed. The runtime passes both values to the detached service. The v2
configuration digest includes the exact policy (disabled = null/3600).
Older v1 managed daemons cannot establish v2 readiness, even with no timer;
coordinate a deliberate service restart after active jobs. No automatic
termination, takeover, downgrade or v1 fallback. Legacy local-only IPC
callers remain unchanged. Policy identity is not proof of live maintenance
worker health.

## Atomic config-bound registration
Explicit managed producers send registry-publish-v1:<64 lowercase hex digest>:<existing schema1 registration JSON>.
The receiving daemon checks its own startup digest before applying register/update in the same IPC operation. A mismatch returns configuration_mismatch with no mutation; malformed packets return invalid_request. No fallback to unbound registration. Legacy local producers retain the original packet. Older v2 daemons without support reject the packet; coordinate upgrade. Not live TLS health or authorization proof.

## Bound detail updates
Managed document and quality reporters also bind each diagnostic, comparison,
worker-activity and quality update using registry-detail-v1:<64 lowercase hex digest>:<original detail packet>.
Only the four write prefixes are allowed; no nested envelope, read request or
implicit unbound retry. The original decoder and per-protocol size limits
remain (2 KiB diagnostic/quality, 16 KiB activity, 32 KiB comparison), with
only fixed envelope overhead added to the receiver. Legacy unbound producers
remain supported. Explicit invalid_request may still downgrade diagnostic
payload shape for compatibility, but never remove the configuration binding.
An old daemon without bound-detail support requires coordinated upgrade.
