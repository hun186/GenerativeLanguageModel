# CENTRAL-05E1: explicit server certificate maintenance tick (candidate)

    python -m czjLLM.job_manager.central_pki PKI_DIR --host PRIVATE_IPV4 --maintain-days 30 --expected-ca-sha256 SERVER_PIN

This one-shot command is suitable for a future operator-controlled timer; it
does not install or start a scheduler. Policy threshold 1–90 days, recommended
30. Validate the existing host-bound server identity and independently recorded
CA pin; reject absent, malformed, bundled, expired or unsafe leaves rather
than silently recover. A valid leaf with remaining lifetime greater than the
threshold is unchanged. Otherwise reuse the existing pinned leaf-only issuance,
preserve server key and CA/key, require CA lifetime for a new 397-day leaf,
and atomically publish the new leaf. Shared lease spans decision and publication,
so concurrent ticks do not repeatedly renew. No client CA or operator change.
Exit 0 JSON status unchanged/renewed, fingerprints, not_after, and
listener_reloaded=false; exit 3 unavailable. Explicit --renew remains the
separate administrator recovery path. No root regeneration or automatic CA
rotation. Existing TLS contexts keep their loaded leaf; 05E2 must implement
safe reload and lifecycle before a timer is enabled. Privileged rollback and
post-rename fsync ambiguity remain limitations. No deployment.
