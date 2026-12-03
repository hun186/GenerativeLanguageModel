# CENTRAL-05 V1 integrated supplied evidence (candidate)

This offline wrapper recomputes both the original machine-record checks and the
V1 report checks. It does not accept precomputed PASS booleans. It never
changes the native Codex security record and never authorizes delivery.

Input JSON exact keys: machine (the original central_delivery_evidence input
object), report_b64 (canonical standard Base64 of the original report bytes).
The independently obtained SHA-256 must cover the decoded bytes, not a
reserialized JSON object. Use private local files/stdin; no outbound network.

    python -m czjLLM.cli_tools.central_v1_delivery --ci-profile fixture_required --expected-repository OWNER/REPO --expected-pr NUMBER --expected-head HEAD --expected-base BASE --expected-reviewer ID --expected-digest SHA256 --required-finding ID < PRIVATE_ENVELOPE.json

Select the CI profile independently by reading the actual candidate workflow
and authorized gates: pre_fixture for historical candidates before the
dedicated fixture job (#423–455 as originally observed); fixture_required for
#456 onward. Recheck after every head/base change. No profile is selected from
the submitted evidence. The old profile requires all three original jobs plus
separate scan and code review, and rejects unexpected fixture records. The
new profile additionally requires the dedicated job and exact-head ten-case
receipt. This is not an exemption from separate integrated release testing.
The tool cannot verify that the selected profile is appropriate.

Native security missing (including the all-null canonical state) may coexist
with a consistent alternate report. Native negative, running, stale or
malformed evidence remains a blocker; a clean native state is not rewritten.
An alternate report must always independently satisfy its own checks. All
ordinary gates still apply. Review history IDs must come from the actual
authoritative history; do not infer independence from the report fields.

Exit 0 = supplied records internally complete, 3 = incomplete, 2 = invalid.
All authority and verification flags remain false, delivery_status=hold.
Owner-approved policy does not imply approved reviewer or source. Actual
source authentication, current GitHub state, parent acceptance, branch
protection, owner and physical gates are required separately. Existing
native-only CLI and existing gates are unchanged.
