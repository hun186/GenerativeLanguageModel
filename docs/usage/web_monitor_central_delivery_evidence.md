# CENTRAL-05 supplied machine evidence consistency (candidate)

**Policy update (2026-12-04):** the owner restored the ordinary CENTRAL-05 Codex Review delivery gate. This document describes the optional additional independent-security evidence workflow, not a mandatory merge dependency. See [restored delivery policy](web_monitor_central_codex_review_delivery_policy.md). All evidence checks and limitations below remain unchanged for optional V1 use.

This offline checker identifies missing or conflicting machine records for one
independently selected candidate commit. It never authenticates supplied JSON,
queries GitHub, approves merge, or verifies parent, owner or physical gates.

    python -m czjLLM.cli_tools.central_delivery_evidence --expected-head EXPECTED_COMMIT < PRIVATE_EVIDENCE_JSON

Input: bounded UTF-8 JSON object containing only hosted, reviews, fixture (each
may be absent). Obtain records independently from the actual GitHub run/jobs
and Codex bot summary, and the dedicated fixture runner's JSON output. Never
invent a record or substitute ordinary review for security review.

- hosted: list of rows with name, revision (PR head to which the workflow run
  is bound), run_id (positive integer), status and conclusion. Required job
  names: offline-e2e, windows-native-ntfs-hosted (3.10),
  windows-native-ntfs-hosted (3.11), central-security-fixture, and
  Changed-line secret scan (separate workflow run). Four CI jobs must be from
  the same CI run. The ordinary PR CI can test its synthetic merge; the new
  fixture job explicitly checks out the PR head.
- reviews: code_review and security_review objects copied from the structured
  Codex review state, each containing commit_sha, status, has_any_findings,
  has_unresolved_findings. Null or missing security is not a PASS.
- fixture: exact JSON receipt from central_security_fixture_acceptance at
  the expected commit, with all ten cases and explicit false release claims.

Output contains only fixed gate names/statuses and expected revision. Exit 0
means supplied machine records are internally complete, 3 incomplete, 2 invalid.
Even exit 0 always reports delivery_status=hold. No source authentication,
freshness, run-attempt authenticity, branch protection, resolved-thread,
parent acceptance, owner approval, or physical LAN/browser/storage evidence
is proven. These require separate authoritative checks before any merge or
deployment. Do not use this checker as a substitute for those controls.

## Authoritative GitHub reconciliation (operator/agent procedure)

For the current stacked release, collect PR metadata and exact-head Actions
runs via the authenticated GitHub Connector (or equivalent read-only GitHub
API). Do not pass credentials into this CLI. Treat missing API permissions,
truncated pages, ambiguous runs or unexpected sources as HOLD.

1. Walk the parent PR chain from candidate to accepted main. Verify each
   repository, base branch, base SHA, parent head SHA, open/merged state,
   and actual accepted merge commit. Never infer parent acceptance from a
   descendant's tests. After a merge/rebase, re-read affected heads and bases
   and require the applicable new-head evidence.
2. Query CI and changed-line secret scan for each exact current PR head;
   inspect actual mandatory job/step conclusions, not workflow title alone.
   For #456 onward, inspect the dedicated fixture job log for exactly one
   successful JSON receipt from the actual execution step, matching the
   candidate revision and ten cases. Missing/ambiguous receipt is HOLD.
3. Obtain the structured review state from the authentic Codex bot on the
   same PR and full commit SHA, separately for code_review and security_review.
   Ordinary "no major issues" text or a security-review request is not a
   security result. Inspect all review threads; unresolved or unknown is HOLD.
4. Re-read head and base immediately before any authorized merge; if either
   changed, invalidate the earlier checks. Never bypass draft, branch
   protection, parent/security/owner or physical gates. The offline checker
   only checks record consistency; it does not perform these API checks.

### 2026-12-03 observed candidate snapshot (not a release receipt)

Authenticated Connector observations at the time of this handoff:
- #422 merged; #423 through #458 were 36 open Draft PRs with consecutive
  parent head/base SHA bindings (at the then-observed heads). #423 targets
  main at 94132cc356f5d95c4826729f6b9e6f54cb720d41. #458 later updated its
  archive regression, so re-check its head. No merge was performed.
- [#423](https://github.com/hun186/GenerativeLanguageModel/pull/423):
  exact-head code review clean, four threads resolved, structured security
  review absent. Earliest observed security blocker. #451–#453 and #456–#457
  also lacked structured security receipts at this check.
- [#456 fixture job](https://github.com/hun186/GenerativeLanguageModel/actions/runs/47135427937/job/144356097399):
  actual log emitted fixture_pass, fixture_count=10, revision
  5375e9b799cec688b94f1f73edab97a5e245d6c2.
- [#457 fixture job](https://github.com/hun186/GenerativeLanguageModel/actions/runs/47135805970/job/144357448614):
  actual log emitted fixture_pass, fixture_count=10, revision
  b15d635fd25760d8bb5399e09de776eb98f50e22.
- Both receipts explicitly false for release approval, independent security,
  physical UAT and production deployment. Full CI was still running at the
  sampled time. Do not reuse this snapshot as fresh authorization.
