# CENTRAL-05 V1 independent report checker (candidate implementation)

Offline, standard-library consistency check; no network, GitHub token, reviewer
registration or merge action. Supply expectations from independently verified
owner-controlled sources, not from the report. Feed original UTF-8 JSON bytes
on stdin; do not reserialize after independently obtaining the SHA-256.

    python -m czjLLM.cli_tools.central_independent_review --expected-repository OWNER/REPO --expected-pr NUMBER --expected-head HEAD --expected-base BASE --expected-reviewer ID --expected-digest SHA256 --required-finding FINDING_ID < PRIVATE_REPORT.json

Repeat --required-finding for every prior finding ID obtained from the
authoritative review history, including closed ones. Only use
--confirm-no-prior-findings after independently checking that history.
For #423 use the four stable GitHub thread IDs (establish the exact IDs
from GitHub before use; do not invent them).

Report exact top-level keys: policy, repository, pr, head, base, report_id,
started_at, completed_at (UTC YYYY-MM-DDTHH:MM:SSZ), reviewer, scope, diff_ref,
environment, limitations, coverage, findings, result.
Reviewer keys: id, accountable_reviewer, tool, model, independence
(declared_independent), conflicts, authorization_ref, provenance_ref.
Coverage object keys: authentication, pki, filesystem, ipc, backup_recovery,
resources_privacy. Each row: status (reviewed/not_applicable/incomplete),
code_refs, rationale, evidence_refs, test_status (passed/not_required/not_run),
test_refs. Lists of references must be nonempty; for not_required include a
rationale reference. At least one boundary must be reviewed.
Findings rows: id, severity, revision, code_ref, risk, evidence_refs,
mitigation, status (independently_closed for complete result), retest_head,
retest_reviewer, retest_refs. Result: complete_clean/findings_present/incomplete.

Exit 0 = report claims internally complete and matched to supplied expectations,
3 = incomplete/mismatch, 2 = invalid input. Always HOLD. No identity,
independence, digest provenance, analysis truth, actual test execution, GitHub
current state, owner approval or merge verified. Strings and references are
claims requiring independent examination. The original Codex security fields,
mandatory CI, historical threads, parent gates and branch protection remain
unchanged. No source or report is sent to an external provider by this tool.
