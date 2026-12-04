# CENTRAL-05 — restored Codex Review delivery policy

Decision date: 2026-12-04. Owner stated that the original Codex Review-only
approach should be sufficient and directed continuation after the proposed
restoration. This supersedes the additional mandatory independent Security
Review dependency introduced for the CENTRAL-05 stack (#423–#467).
This decision restores the existing engineering gate, not a security
certification, automatic approval of every PR, or production authorization.

## Required for each candidate

- Reconcile actual current repository, PR, full head/base and parent chain.
  Accepted upstream must be on main before delivering dependent changes.
  After a base/head change, re-query applicable fresh CI/review and thread
  evidence; do not blindly reuse historical approvals.
- Exact-head Hosted CI: all applicable jobs and dedicated security fixture
  receipt when the actual workflow requires it; preserve existing scoped PKI,
  mTLS, permissions, revocation, concurrency, backup/recovery tests.
- Changed-line secret scan success and authentic structured Codex code_review
  completed/clean on the full current head; all findings corrected/retested
  and all review threads resolved. Do not waive known unresolved security
  findings from any source, failing tests, or branch protection.
- Existing owner authorization and risk classification still apply. High-risk
  changes require explicit owner merge authorization covering the candidate(s);
  the policy decision alone is not blanket approval of those changes.
- Draft readiness, GitHub required checks, applicable project-specific gates
  and parent acceptance must be verified before merge. Do not force, bypass
  protections, or combine unverified changes into a bulk release.
- Physical LAN, actual Windows/Linux, TLS/operator credentials, GPU/SQL/ES
  readback and other existing UAT and activation requirements remain separate.
  Any specifically applicable pre-merge UAT/privacy requirement remains intact.
  No live activation, data replay, production deployment or external transfer.

## Optional independent security review

A separate Codex Security Review, Daybreak, Claude, Gemini or other independent
security assessment may be commissioned when the owner wants additional
assurance. An absent/null native security_review is NOT a PASS, but its absence
alone no longer blocks the restored ordinary CENTRAL-05 merge gate. Known
adverse or unresolved security findings remain blockers. An in-progress review
explicitly commissioned as a mandatory gate for a particular candidate remains
subject to that authorization. Never fabricate security evidence or call code
review an independent security review.

The provider-neutral V1 report/signature/state/ceremony tools, original policy
history and all tests are retained for optional use. Their HOLD and false
authority flags remain unchanged, including for consistent evidence. Their
independent-review completeness/exit status applies only to that optional
evidence workflow; it is not the ordinary Auto-Merge Gate. If separately
required for a specific future change, the original V1 provenance/identity/
scope requirements apply in full. No reviewer/key/channel is appointed here.

This decision is limited to the CENTRAL-05 extra independent-review dependency.
It does not waive other explicitly mandated privacy/security gates (e.g. raw
private JSON capture) or grant general high-risk authorization.

## Current verified handoff

#423–#467 had ordinary Hosted/scan/code review clean as last observed.
#466 and #467 corrected archive checkbox regression; fresh CI passed at
49700a39cdb44a60f0e9479cf25239632d9d40b4 and
c545beef2062c328ba1923163da861311701e47f respectively, each 43 archive tests.
#465 V1 65 cases passed. Daybreak read-only access was denied; no scan or
source transfer was performed. Preserve the native null result.
Revalidate current heads/bases before individual authorized merge. Start with
#423, then follow stack order; do not conflate release approval with merge.
