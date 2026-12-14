# Central Web LAN HTTPS: accepted opt-in engineering delivery

Owner requested simple Windows-browser access to a Linux workstation on a trusted LAN, with first-use server certificate provisioning, without per-user client certificate enrollment. Preserve existing local HTTP and managed/manual mTLS; LAN server-only TLS is an explicit, different trust model, never a fallback. No public/wildcard bind or automatic exposure.

Optional standalone dashboard: existing managed loopback Registry continues unchanged. Run a separate read-only standalone dashboard in the same Linux environment and UID, on an available port. Example for operator-approved activation only:

    GLM_WEB_REMOTE=lan GLM_WEB_HOST=192.168.1.100 python -m czjLLM.job_manager.central_dashboard /tmp/glm-central-$(id -u) --lan --port 9443

Use an exact private IPv4 address actually assigned to the listener environment. The optional --lan-pki-dir must select a trusted dedicated persistent absolute location outside checkout and runtime; default ~/.glm-central-lan-pki. Reuses the existing locked first-use self-signed server CA and IP-SAN leaf provisioner. Subsequent startup verifies and reuses the same keypair/root, not regenerated each run. Unsafe, expired, mismatched or corrupt identity refuses startup, no HTTP fallback. No client CA or client certificates. Only the public ca.pem may be exported; verify its SHA256 fingerprint independently before importing the trusted public root on authorized Windows clients. Never transfer CA/server private keys. The server prints its private fragment URL in an interactive terminal, not logs. Existing random per-dashboard bearer protects all data API requests; distribute it only to authorized users over an authenticated private channel. Browser assets contain no task data. Existing Host/Origin/read-only protections retained. Shared token is not per-user accountability or revocation; rotation currently means a coordinated standalone dashboard restart. Do not disable TLS verification. Restrict inbound firewall to the intended LAN subnet; no WAN forwarding. Private address bind alone is not subnet enforcement.

The standalone mode can observe an existing Registry without restarting computation. Docker bridge loopback/host ports and advertised IP/SAN must be reconciled separately; no automatic Docker or firewall changes. Tests use real TLS on loopback, CA verification, absent/wrong/correct bearer, wrong Host/Origin, write refusal, persistent key reuse and invalid bind/config rejection. No physical LAN acceptance yet. Managed integration, renewal, access-code entry and diagnostics are now accepted as described below; physical multi-browser resource tests and Linux/Docker/Windows UAT remain pending. No production activation or data access was performed. 


## Managed LAN autostart

Set GLM_UI_MODE=central, GLM_WEB_REMOTE=lan, GLM_WEB_HOST to an exact private IPv4 assigned in the service network namespace, and GLM_WEB_PORT=9010. Optional GLM_CENTRAL_LAN_PKI_DIR selects a dedicated absolute persistent private directory; default ~/.glm-central-lan-pki. No client enrollment. The monitoring worker requests the existing detached singleton, whose own startup provisions the server identity and binds HTTPS. A separate LAN config digest is bound to registration and detail updates by the existing atomic IPC protocol; mismatched legacy/mTLS/LAN daemon is not reused or killed. On explicit LAN failure no HTTP fallback; compute path remains independent. Existing active daemon requires coordinated normal idle shutdown or controlled maintenance; no automatic restart. Existing private URL discovery works after successful startup. First-use PKI may outlast a monitoring worker's bounded startup wait; later observations can reconnect. Renewal and LAN onboarding are accepted in subsequent slices. Windows physical UAT and deployment remain pending.


## Automatic server leaf maintenance

LAN starts a dedicated existing TLS maintenance worker, immediately checks the validated server identity, then hourly. When a still-valid leaf is within 30 days of expiry, renew it using the original CA and server key and replace the TLS context for subsequent connections without changing the bearer or stopping the Registry. The initial CA pin is held for the lifetime of the listener; matching leaf metadata and context are loaded under one PKI lease. Maintenance never provisions a disappeared store or replaces a corrupt/expired CA or leaf. Failure blocks new admissions and discovery; restoration of a valid original identity allows the next check to recover. No plaintext downgrade, root rotation, or automatic repair of already expired/invalid identity. When the whole store is missing at a later cold start, the existing first-use provisioning limitation remains; back up the persistent private directory. Tests issue a short-lived real leaf and exercise automatic renewal, trusted TLS, unchanged bearer, invalid leaf, restoration and missing-store refusal. Physical Windows trust and LAN acceptance remain separate.


## Windows onboarding and optional access-code entry

A LAN-only entry form accepts the same full random 43-character bearer already generated by Central, not a new short PIN, account database, cookie or URL query. Existing private fragment links still work. The browser removes the fragment, never sends the code as a URL parameter, and retains it only in page memory; invalid bearer clears displayed data and returns to the form. Browser refresh requires the link or code again. Existing loopback and mTLS assets remain unchanged. Physical browser validation remains required; static asset and real HTTPS authorization regressions do not substitute for it.

1. Linux administrator selects a stable private IPv4 actually assigned to the listener namespace, restricts the firewall to the intended subnet and starts GLM after coordinated service upgrade. Do not expose the port to WAN. Docker bridge needs explicit routing/bind/SAN design; host networking is one possible operator-approved topology, not an automatic change.
2. Administrator obtains the private link with central_dashboard RUNTIME_DIR --link. Use the base HTTPS address for general onboarding; distribute the full link or the fragment code privately to authorized viewers. Never post it in public logs/chat.
3. Export only the public CA file from the configured LAN PKI root, identity-v1/ca.pem. On Linux inspect its SHA256 fingerprint with openssl x509 -in PATH_TO_CA -noout -fingerprint -sha256. Transfer only the public certificate over an authenticated channel and independently compare its fingerprint on Windows (e.g. after DER conversion, SHA256 certificate fingerprint, not PEM text hash). Never export ca.key or server.key.
4. After identity verification and local IT approval, import the verified public CA into the current user's Trusted Root Certification Authorities store using Windows Certificate Manager (certmgr.msc), or managed enterprise policy; restart the browser if required. Do not bypass a certificate warning. No individual client certificate enrollment.
5. Open the verified https://PRIVATE_IP:PORT/ address in Chrome/Edge; paste the full code in the password field or use the full private fragment link. The API continues to require bearer authorization. Use simultaneous authorized browser sessions to compare live run counts/sequence with read-only Registry IPC. Test missing/wrong code, restart invalidation, CA trust and exact IP SAN. This shared code has no per-user accountability; use mTLS where needed.


## Read-only LAN diagnostics

From the actual Linux host or container and UID used to start GLM, with the same effective ENV (shell exports take precedence over .env files):

    python -m czjLLM.cli_tools.central_lan_diagnostics

No process is started or stopped, no firewall/Docker settings are modified, no certificate is generated, and no bearer is retrieved or printed. The diagnostic validates the requested LAN configuration, checks a temporary local namespace bind, compares the existing same-UID Registry config digest, and verifies HTTPS with the stored public CA and an unauthenticated GET that must return 401. Exit 0 means only this local proof; it does not establish Windows reachability, firewall rules, container topology, browser trust, actual authenticated monitoring or sink confirmation. Container markers are advisory only; nonlocal-bind kernel policy may affect the bind check. A mismatch may mean a previous daemon is still running; do not kill an active job. If local bind fails in a bridge container, check the actual network namespace and host binding/SAN; do not automatically open wildcard/public ports. After local verification, on an authorized Windows device run Test-NetConnection PRIVATE_IP -Port 9010, then use the verified CA and the normal browser login. No production deployment performed.


## Engineering closeout — 2026-12-07

Accepted main `73fe4360ba6d0c9c3140054bc8b7d678cbae86ce`: #485 standalone, #486 managed autostart, #487 renewal, #488 access entry/onboarding, #489 diagnostics all merged after exact-head applicable Hosted CI (4 jobs), ten disposable security fixtures, changed-line secret scan and formal Codex Code Review clean. Final #489 CI 47794342031, exact-head fixture job 146544209429, acceptance comment 7478829664. Prior #486 credential regression also passed. See PR #489 comment 7476874893 for physical UAT checklist. No physical Windows/Docker reachability or browser verification, production activation, firewall modification, active job restart or actual sink readback is claimed. Windows trust requires independent public CA fingerprint verification and local IT approval. Use current environment and coordinated maintenance; do not override a dirty checkout. Existing mTLS and loopback modes remain supported. Deferred #484 history work remains separate.

## Docker Bridge independent listener (candidate; not accepted)

Operator evidence: private host address cannot bind inside a bridge container, despite PKI creation. Explicit LAN HTTPS candidate supports independent GLM_WEB_BIND; absent it, exact-interface bind and legacy digest remain unchanged. For approved container topology:

    export GLM_UI_MODE=central
    export GLM_WEB_REMOTE=lan
    export GLM_WEB_BIND=0.0.0.0
    export GLM_WEB_HOST=192.168.1.100
    export GLM_WEB_PORT=9010

Keep GLM_WEB_HOST as the verified private IPv4 used by browsers. Publish only on intended LAN interface and restrict firewall. No wildcard advertised identity, public IP, arbitrary Host/Origin or HTTP fallback. Existing PKI remains bound to advertised IP. Local TLS probe is not NAT proof. External port must match in this slice. No Docker socket, routing or firewall changes. Trusted deployment configuration can supply the external identity outside the application launch script; zero-IP auto setup remains follow-up since a container cannot reliably infer the published host IP. Hosted gates, actual Docker NAT and physical Windows UAT pending.


## Portable deployment identity (candidate)

One-time deployment metadata can eliminate host IPs from every application script. Place a plain ASCII private IPv4 (one line, no shell syntax) in the GLM user's ~/.glm-central-lan-host, or set GLM_CENTRAL_LAN_HOST_FILE to an absolute trusted deployment file. The file must be root/owner-owned, regular, not symlinked or group/world writable, with trusted ancestors. An explicit IP overrides only the conventional file; explicit IP plus custom file is refused. The selected address is the TLS/Host identity; the default listener for a deployment file is wildcard, only in explicit LAN mode. Existing explicit host/default loopback behavior remains unchanged when no file is present. On a native Linux host, GLM_WEB_HOST=auto can select a unique observed private non-loopback IPv4; ambiguity refuses startup. Known Docker containers require deployment metadata instead of assuming their bridge address is a host address; marker detection is advisory. No root/leaf replacement on host identity mismatch. Persist and distribute metadata via administrator-controlled mount or startup environment; do not expose Docker socket or guess from requests. No production activation. This is one-time configuration per deployment, not automatic Docker-host discovery. Docker E2E and startup receipts remain pending.


## Required disposable Docker published HTTPS fixture (candidate)

Hosted Linux runs a new required actual bridge container using a disposable Python image, explicit non-root UID, read-only checkout, isolated fixture directory, no Docker socket and loopback-only published host port. Trusted deployment metadata selects an independent advertised private IPv4; real detached managed daemon provisions CA/leaf, accepts a synthetic run observation, and serves verified HTTPS through the host port. Verify bearer, strict Host/Origin, read-only methods and untrusted CA denial; only fixed booleans are printed. Container/image availability is a required CI dependency; no silent skip. This is not physical LAN, Windows browser or production rollout. No changes to existing H100 containers.

## Startup observation (candidate)

Explicit managed LAN monitoring reports a fixed reason when selection rejects configuration, or the monitoring worker observes an unavailable namespace bind, missing Registry, configuration mismatch, unconfirmed registration, or failed locally verified HTTPS. It reports the base HTTPS URL only after the current run is acknowledged and the actual verified TLS read-only probe receives the required unauthenticated denial. No bearer or private paths printed; retrieve the private link separately using --link in an interactive terminal. One message per distinct status, at most one observation per 30 seconds until local verification succeeds, then no additional startup probes for that reporter. All diagnostics stay in the monitor thread; no forced restart, no compute dependency, no credential or exception dumping. Local success does not certify physical LAN/Windows reachability, nor continuous health. Existing standalone and mTLS behavior unchanged. Read-only diagnostic now compares the full managed config digest when history is requested.


Native auto uses a bounded-time iproute2 JSON IPv4 address dump, including secondary addresses on the same interface. Missing iproute2, malformed output or ambiguity refuses auto selection; the trusted deployment file does not require iproute2.

Review correction: both rejected-selection notices and actual TLS startup probes run on independent daemon notice threads, never the compute caller or sole registration writer. Shutdown wakes the notice worker but does not join a blocked probe/stderr; a completed run can publish its frozen terminal observation without waiting for diagnostics. Regression exercises a blocked probe while terminal registration completes.

Second startup review correction: best-effort notice performs a single raw OS write without Python buffered stderr locks; pipe/terminal descriptors are independently reopened nonblocking, without changing shared flags. Full/unsupported sinks may drop a notice; manual diagnostic remains available. Regular-file sink writes retain original offset policy on a disposable thread. Real subprocess regression holds stderr pipe full through exit and checks no hang/abort or shared flag change.


## One-time host-to-container identity handoff (candidate)

Run detection in the actual Linux host namespace (not the Docker container) using a checked-out matching GLM version. Read-only command: `python3 -m czjLLM.cli_tools.central_lan_host_identity detect`. It prints one private IPv4 from the unique default-route interface. If multiple routes/interfaces/addresses exist, choose the approved LAN interface explicitly with `detect --interface INTERFACE`; verify the printed address is the intended browser-facing LAN identity before installation. Default-route selection is not a guarantee of physical LAN reachability or intended network (e.g. VPNs). The container-side command `python -m czjLLM.cli_tools.central_lan_host_identity install` reads one IPv4 line from stdin, run as the same non-root user and in the same checkout as GLM. It creates only ~/.glm-central-lan-host with mode 0600; identical trusted existing file is unchanged, different/unsafe existing file is refused. No overwrite, CA change, daemon start/stop, Docker socket or firewall action. A failed partial metadata write is not repaired automatically. Use an administrator-controlled handoff; never pipe unverified network input. Once configured, omit GLM_WEB_HOST and GLM_WEB_BIND from the application launcher, while explicitly enabling LAN mode. Physical host and Windows UAT remain pending.

## P0 engineering closeout — 2026-12-13

#512 5a084dff, #513 cfd6714c, #514 d2ca267e, #515 62e19dbb, #516 e0a7ff9e merged. Final exact HEAD 1c4acad7e9e4bb9c1f0a6c7a64423685f6ce597e, CI 48484459760 all four applicable jobs, offline 54/54, Docker receipt job 148939785437, ten security fixtures job 148939785684, scan 48484459709, formal Codex clean, no unresolved threads. Earlier candidate labels above are historical. The operator uses one-way incremental file synchronization, not Git Pull; deployed Git HEAD is not version evidence. Verify actual source bytes against the accepted revision, retain existing PKI, use the trusted deployment handoff or explicit independent bind. No physical H100/Windows UAT, deployment or service restart. Host port publishing and firewall scope still require operator verification. History remains OFF unless separately authorized.


## Physical UAT follow-up (#523, candidate)

2026-12-14 Windows browser reached explicitly launched H100 Docker LAN service and received empty snapshot; subsequent real ES work scheduled 18/18088 and completed 9/18088 while registry remained empty (idle 613.9s). Actual registration root cause not determined. Console UI replaces stderr with _StdToTqdm (TextIOBase); inherited fileno raises UnsupportedOperation, so bounded startup notice silently drops. Candidate delegates fileno to the original stream without wrapper lock, flush or flag mutation, preserves raw nonblocking notice policy and existing full-pipe test; actual wrapper regression verifies fixed reason visible. No changes to registry admission, processing, authentication or running service. Verify actual source bytes, process environment and local configuration on operator host; no restart of active work. Separate refresh login UX #524 and migration #522. History OFF. Full exact-head CI/Review required.

## Session continuity candidate (#524; not yet released)

The earlier page-memory bearer instructions above describe the accepted pre-session implementation. The proposed session-enabled version changes refresh behavior only after the full combined candidate is independently accepted and deployed: use the base verified HTTPS URL and paste the access code, then the server issues a bounded session cookie. See [Session operator guidance and limitations](web_monitor_central_lan_session.md#operator-guidance-for-the-candidate-session-version). A browser close or refresh is not confirmed logout. No change to physical UAT, trust, dedicated host or owner activation requirements.
