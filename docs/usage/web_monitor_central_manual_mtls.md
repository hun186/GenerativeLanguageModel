# CENTRAL-05A standalone manual mTLS candidate

Reuse the TLS component from staged WEB-07A1 #395 (exact source blob). Existing per-run Web mode is unchanged. Managed Central Dashboard remains loopback HTTP; if GLM_WEB_REMOTE is not off, runtime requests no new managed HTTP listener. An existing daemon is never reconfigured or stopped. Standalone HTTPS is explicit, reads the same-UID registry via IPC, owns no GLM work and uses a separate port. No automatic remote binding or provisioning.

In a controlled Linux environment, provision a server certificate with exact IP SAN, owner-only regular server key and dedicated client CA. Keep keys outside repo; install verified server CA and enrolled client cert in browser. Set GLM_WEB_REMOTE=mtls, GLM_WEB_HOST to one literal RFC1918 IPv4 address or 127.0.0.1, and absolute GLM_WEB_TLS_CERT, GLM_WEB_TLS_KEY, GLM_WEB_CLIENT_CA. Run interactively:

    python -m czjLLM.job_manager.central_dashboard /tmp/glm-central-$(id -u) --port 9443 --mtls

The private fragment URL prints only to a TTY; do not share/log it. Both mTLS and existing bearer required for API reads. TLS >=1.2, exact Host/Origin (canonical HTTPS 443 accepted), no HTTP fallback, public/wildcard/IPv6 bind or write routes. Bounded handshake on standalone HTTP worker; no producer admission dependency. Use firewall and dedicated client CA; all valid enrolled certificates can connect, bearer still required. No RBAC, revocation, hot reload, automatic CA or managed HTTPS integration yet. Certificate tree is trusted local configuration; hostile same-UID filesystem edits outside scope. No physical LAN/browser UAT or deployment. #395 remains separate; #396 old roadmap must be reconciled. 05B persistent automatic PKI and daemon configuration next.
