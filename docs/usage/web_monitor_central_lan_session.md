# CENTRAL LAN browser login continuity (#524)

2026-12-14: owner requests refresh without repeating the full access code. Current LAN_JS clears fragment then keeps bearer only in page memory; refresh loses it. Physical LAN registration succeeded after source sync. Windows certificate trust remains pending.

## Stage A: generation-local session state (candidate)

Implement BrowserSessions with random 256-bit opaque token, SHA-256 digest-only map, monotonic absolute 8-hour maximum lifetime, 64-session maximum, no eviction of valid sessions, explicit revoke and clear, expiry on lookup/admission, thread-safe bounded state. Trusted authenticated caller only. No new network routes, cookies, browser changes, persistence or existing authorization behavior changes in Stage A. Tests exercise real randomness/state, expiry boundary/no sliding refresh, separate store, logout, invalid input, capacity/concurrency; full hosted gate pending.

## Stage B: narrow HTTPS authentication adapter (not implemented)

LAN HTTPS only. Keep current Authorization bearer API clients; do not weaken mTLS, local mode or registry. Exact Host and Origin, same-origin browser request, bodyless bounded POST with existing bearer for login; no form cross-origin, no CORS, no token in URL/query, no localStorage/sessionStorage or raw bearer cookie. Reject duplicate/ambiguous credentials; opaque host-only Secure HttpOnly SameSite=Strict session cookie, fixed path, no Domain; consider browser cookies not port-scoped and dedicated trusted LAN host. Explicit same-origin logout revokes session and clears cookie. Session state stays in server generation, restart invalidates. Login capacity exhaustion explicit and no eviction. No operation-control routes. No secret in logs. HTTP no-store; existing CSP; do not add history or compute dependency.

## Stage C: browser integration and acceptance (not implemented)

Use same-origin credentials only in LAN mode and authenticated API reads, retain existing fragment/access-code flow to bootstrap; after successful login clear raw bearer from page. Refresh/hard reload/new tab resume, expired/restarted session prompts, logout invalidates across tabs. On 401 clear stale state; no unsafe automatic retries. Existing read-only deny rules preserved except narrow auth endpoints. Tests: real trusted TLS browser, refresh/reload/new tab, logout/restart/expiry, cookie attributes and absent token storage, unauthorized/invalid/duplicate/cross-origin/host checks, other methods denied, loopback/mTLS unchanged, history on/off and existing 10 fixtures. Require exact-head full gates and security review before authorization changes merge; physical trusted Windows and deployment separate. No live service changes.
