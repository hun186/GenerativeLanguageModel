# V1 signed delivery evidence (candidate)

Recompute ordinary machine checks, report checks, detached signature and a
separately pinned reviewer-state record against one exact report. No caller-
supplied success flags. The record is supplied by the owner from an
independently authenticated reviewer authorization/status channel. This tool
does NOT create, enroll, authorize, or revoke reviewers or keys.

Input JSON exact keys: machine, report_b64, public_key_b64, signature_b64,
state_b64. Base64 uses the original bytes (not reserialized JSON).
State is bounded UTF-8 JSON with exact keys: policy, repository, pr, head,
base, reviewer_id, key_digest (SHA-256 of SPKI DER), status (active required),
authorization_ref (must match report), authorized_from, authorized_until,
observed_at, valid_until (UTC seconds). Owner independently selects exact
candidate and report digest, reviewer, state digest and prior finding IDs.
State authorization must precede review start; review completion must precede
status observation; state must still be valid now and expire within 24 hours
of observation and before or at authorization expiry. Revoked, suspended,
unknown, mismatched or stale state cannot satisfy consistency. A current
owner-controlled clock is required; no rollback or live revocation guarantee.

    python -m czjLLM.cli_tools.central_v1_signed_delivery --ci-profile fixture_required --expected-repository OWNER/REPO --expected-pr NUMBER --expected-head HEAD --expected-base BASE --expected-reviewer ID --expected-digest REPORT_SHA256 --expected-state-digest STATE_SHA256 --required-finding ID < PRIVATE_ENVELOPE.json

Exit 0 = supplied records internally complete and signature verifies under
the key pinned by the supplied state, 3 incomplete/mismatch, 2 invalid.
All outputs HOLD. The owner must verify the provenance and current status
of the independent state and report digest immediately before any decision;
a stale previously valid state cannot guarantee no later revocation.
Neither a digest nor a signature proves real reviewer identity, independence
or authority. No self-issued state is acceptable, no external provider is
contacted, no production credentials, and no merge/deployment action.
Existing native and unsigned CLIs remain unchanged and are not release gates.
