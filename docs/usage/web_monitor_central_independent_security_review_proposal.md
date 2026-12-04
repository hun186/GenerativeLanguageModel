# CENTRAL-05 — provider-neutral independent security review (V1)

**Policy update (2026-12-04):** the owner restored the ordinary CENTRAL-05 Codex Review delivery gate. This document describes the optional additional independent-security evidence workflow, not a mandatory merge dependency. See [restored delivery policy](web_monitor_central_codex_review_delivery_policy.md). All evidence checks and limitations below remain unchanged for optional V1 use.

Status: **OWNER-APPROVED POLICY V1 / IMPLEMENTATION AND REVIEWER VERIFICATION PENDING**.
On 2026-12-04 the owner authorized adopting this provider-neutral policy,
retaining all existing security standards, implementing evidence reconciliation,
and explicitly withholding unverified merge and deployment authorization.
Individual reviewers and evidence sources still require verification. This
policy does not override branch protection or assert a review took place.

## Independence and authority

- Owner designates an independent security reviewer or review service before
  work starts, and independently verifies the reviewer's identity, authorization
  and control of the report channel. A fresh conversation, different model name,
  or separate API key by itself is not proof of independence.
- The reviewer must not be the implementing agent, author of the change,
  or the same agent approving its own fixes. An independent human specialist
  or independently controlled AI security service may be proposed; AI-assisted
  reports require an accountable owner-designated reviewer. Disclose tooling,
  potential conflicts, evidence-access limitations and any shared context.
- Use a read-only exact-revision checkout, isolated disposable fixtures,
  no production credentials, no private operator records, no live services,
  and no source changes by the reviewer. External service data transfer requires
  the owner's applicable authorization; do not send repository contents to an
  unapproved provider. Reviewer may propose findings, not resolve or approve
  their own findings on behalf of the owner.
- The implementing agent may fix a finding, but cannot certify the fix.
  The independent reviewer must verify the new exact head and affected scope.
- Do not equate CI, changed-line secret scan, dependency scanning, an ordinary
  code review, or a developer's own security checklist with independent review.

## Review scope and evidence

Review the full exact PR diff against its selected base SHA, relevant callers,
configuration, trust boundaries and security-sensitive unchanged dependencies.
For a stacked delivery, review each accepted parent and the integrated release
candidate; a clean terminal PR does not prove upstream approval. An abbreviated
review must declare incomplete coverage and HOLD. Review at minimum:

1. Authentication and authorization; mTLS root/role separation, exact peer
   certificate checks, bearer handling, revocation and renewal.
2. Private key integrity, certificate parsing, single-root verification and
   pinning, malformed input and expiry.
3. Filesystem ownership, permissions, symlinks/hardlinks, race conditions,
   singleton lease, atomic no-clobber publication and durability.
4. IPC same-UID boundaries, configuration binding, downgrade/fallback,
   stale or lost state, concurrent admission and cancellation.
5. Backup and restore: archive parser bounds, path traversal, tamper/stale
   receipts, recovery isolation, post-publication ambiguity and rollback
   limitations.
6. Resource exhaustion, subprocess/environment trust, error-path secrecy,
   dependencies, logging and production activation defaults.

For each applicable boundary, cite code at the exact revision, identify the
threat and assumptions, state what was examined, and provide actual test or
analysis evidence. Explicitly record not-applicable with rationale; any
unexamined applicable boundary is incomplete. Prefer reproducible isolated
negative tests for findings and prior fixes. Do not invent execution results.

## Report contract (human-readable, not an authorization token)

The owner receives the original report through an independently controlled
channel, verifies provenance and records its immutable digest plus retrieval
reference. Never commit raw secrets or customer/production data. Report must
include:

- policy version (central-independent-security-v1); repository full name;
  PR number; full 40-character head SHA and base SHA; review scope and diff
  reference; report ID; start and completion times in UTC.
- reviewer identity/accountable reviewer, provider/tool and model/version
  where applicable, independence/conflict declaration, authorization and
  provenance reference; environment and access limits.
- six boundary coverage entries, each reviewed / not-applicable / incomplete,
  exact code references, reasoning and evidence references; actual commands
  and results if executed, or clearly mark not run.
- findings list with stable IDs, severity (critical/high/medium/low or
  informational), affected revision/path/line, risk, reproduction or
  analysis, proposed mitigation and resolution status. Record historical
  findings and independent retest references separately.
- overall result: complete_clean, findings_present, or incomplete.
  complete_clean means all applicable scope reviewed, no new open findings,
  all earlier findings independently rechecked and closed, no unresolved
  threads, and no unverified mandatory evidence. It is not merge authority.
  Any ambiguity, unsupported provenance, stale/mismatched SHA, incomplete
  review, unverified mandatory test or unresolved finding means HOLD.
- owner verification: approved policy version, approved reviewer/channel,
  independently verified report digest and source, exact head/base recheck,
  parent acceptance and branch protection status. This is a separate owner
  decision, not a field the author or the report can self-assert.

A supplied JSON/Markdown claim or digest alone does not authenticate a report.
Do not map a third-party report into Codex bot's security_review fields.
The existing central_delivery_evidence CLI remains unchanged and returns
HOLD even when supplied machine records are complete.

## Owner approval boundary

The policy version and continued implementation are approved by the owner.
Individual reviewer identity, authority, independence and report provenance
remain to be verified before commissioning or accepting an alternative review.
Implement and independently test the reconciliation mechanism; do not
retroactively accept reports against an unapproved policy or unverified source. Preserve mandatory exact-head CI, scan, formal Code Review,
resolved-thread, parent, owner, branch protection and physical delivery gates.
No production activation or data/credential transfer is authorized here.

## Initial independent reviewer work order: PR #423

Repository: hun186/GenerativeLanguageModel
PR: https://github.com/hun186/GenerativeLanguageModel/pull/423
Observed base: 94132cc356f5d95c4826729f6b9e6f54cb720d41
Observed head: 2d240a02c421272d83af52db4fb7e1cf6c520a55

Re-read these revisions before starting. Review the actual diff and related
source, particularly czjLLM/job_manager/central_pki.py,
tests/job_manager/test_central_pki.py and the CI workflow. Review relevant
filesystem lease and caller contracts. Do not accept later stack fixes as
evidence of this head. The previous four resolved Code Review threads concern:
(1) private RSA component consistency, (2) genuine CA policy, (3) genuinely
self-signed non-CA negative fixture, and (4) single-root canonical PEM parsing
and matching verification/fingerprint. Independently recheck each. Check
initialization, reuse, failure, atomic publication, ownership and pinning.
Mark other boundaries not applicable only with code-backed rationale for
this stage. No production keys or live service are needed.

Existing machine evidence (context only):
- CI: https://github.com/hun186/GenerativeLanguageModel/actions/runs/47012409668
- Scan: https://github.com/hun186/GenerativeLanguageModel/actions/runs/47012409624
- Prior code review summary: https://github.com/hun186/GenerativeLanguageModel/pull/423#issuecomment-7354889201
- Current independent Codex review request: https://github.com/hun186/GenerativeLanguageModel/pull/423#issuecomment-7383075634

At the latest observed check the structured security_review was null; existing
ordinary review and CI are clean but independent security remains HOLD.
No alternate reviewer has been commissioned or individually approved by this policy.

## Machine reconciliation implementation boundary

The separately implemented checker accepts a report and independently selected
expected repository, PR, full head/base, reviewer ID, report SHA-256 and required
historical finding IDs. A digest only binds bytes; the caller must acquire the
expected digest and identity from the verified reviewer channel, not copy them
from the submitted report. The checker cannot independently establish identity,
independence, completeness of source analysis, GitHub current state or owner
acceptance. Even a structurally complete matched report remains HOLD until
those separate checks and every existing gate are satisfied. The Codex bot
record must remain separate and unmodified.
