# CENTRAL LAN browser login continuity (#524)

2026-12-14: owner requests refresh without repeating the full access code. Current LAN_JS clears fragment then keeps bearer only in page memory; refresh loses it. Physical LAN registration succeeded after source sync. Windows certificate trust remains pending.

## Stage A: generation-local session state (candidate)

Implement BrowserSessions with random 256-bit opaque token, SHA-256 digest-only map, monotonic absolute 8-hour maximum lifetime, 64-session maximum, no eviction of valid sessions, explicit revoke and clear, expiry on lookup/admission, thread-safe bounded state. Trusted authenticated caller only. No new network routes, cookies, browser changes, persistence or existing authorization behavior changes in Stage A. Tests exercise real randomness/state, expiry boundary/no sliding refresh, separate store, logout, invalid input, capacity/concurrency; full hosted gate pending.

## Stage B: narrow HTTPS authentication adapter (not implemented)

LAN HTTPS only. Keep current Authorization bearer API clients; do not weaken mTLS, local mode or registry. Exact Host and Origin, same-origin browser request, bodyless bounded POST with existing bearer for login; no form cross-origin, no CORS, no token in URL/query, no localStorage/sessionStorage or raw bearer cookie. Reject duplicate/ambiguous credentials; opaque host-only Secure HttpOnly SameSite=Strict session cookie, fixed path, no Domain; consider browser cookies not port-scoped and dedicated trusted LAN host. Explicit same-origin logout revokes session and clears cookie. Session state stays in server generation, restart invalidates. Login capacity exhaustion explicit and no eviction. No operation-control routes. No secret in logs. HTTP no-store; existing CSP; do not add history or compute dependency.

## Stage C: browser integration and acceptance (not implemented)

Use same-origin credentials only in LAN mode and authenticated API reads, retain existing fragment/access-code flow to bootstrap; after successful login clear raw bearer from page. Refresh/hard reload/new tab resume, expired/restarted session prompts, logout invalidates across tabs. On 401 clear stale state; no unsafe automatic retries. Existing read-only deny rules preserved except narrow auth endpoints. Tests: real trusted TLS browser, refresh/reload/new tab, logout/restart/expiry, cookie attributes and absent token storage, unauthorized/invalid/duplicate/cross-origin/host checks, other methods denied, loopback/mTLS unchanged, history on/off and existing 10 fixtures. Require exact-head full gates and security review before authorization changes merge; physical trusted Windows and deployment separate. No live service changes.

## Stage B candidate implementation

Stage A merged e34c44037cf0eaa513b468f4db1230db33663f0d (4/4 CI, exact 10 fixtures, scan, Review). Stage B adds only two bodyless LAN HTTPS auth POSTs, exact Origin and same-origin fetch metadata required, explicit bearer bootstrap, generation-local session-only __Host cookie with port-disambiguated name (not port isolation), Path=/ Secure HttpOnly SameSite=Strict, no Domain, no raw bearer persistence. Existing API GET bearer remains supported when no session cookie; ambiguous credentials denied. Session GET requires same-origin fetch metadata. Rotation only after successful issue, full store preserves old session. Logout clears cookie and revokes state; service close clears store. No change to task control, local/mTLS auth or browser assets yet. Dedicated trusted HTTPS host required because cookies are not port-isolated; do not deploy with untrusted same-host services. Real disposable TLS/HTTP tests and full gates plus independent Security Review required. No live changes.
