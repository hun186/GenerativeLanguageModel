# CENTRAL-05 supplied machine evidence consistency (candidate)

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
