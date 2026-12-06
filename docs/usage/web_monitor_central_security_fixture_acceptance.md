# CENTRAL-05 disposable security fixture evidence

This CLI runs a fixed set of ten real Linux/OpenSSL PKI, managed HTTPS, IPC,
backup/revocation and new-store recovery test nodes from a trusted local
checkout. It does not accept production paths, launch production services,
read deployment credentials, or approve a release. Fixtures use temporary
keys and test-only listeners. Install the project dependencies first.

    python -m czjLLM.cli_tools.central_security_fixture_acceptance --expected-head EXPECTED_COMMIT --confirm-disposable-fixtures

Use the independently selected full 40-character commit, clean checkout,
trusted dependencies and local filesystem. The CLI checks Git HEAD and
ordinary untracked/tracked status before/after, disables external pytest
plugin autoload and conftest, uses a restricted child environment and private
temporary directory, and checks exact JUnit case names with no skip/fail/error.
Ignored files, same-UID modifications, executable/dependency trust and Git
metadata are outside its integrity guarantee. This is not a sandbox.

Exit 0 means those ten fixtures passed at the requested revision, not
release approval. Exit 3 means invalid, incomplete, failed or unavailable.
No raw test output or private keys are printed; manually rerun the same
test nodes in an isolated checkout for failure diagnosis. The test subprocess
has a 30-minute bound; actual runtime depends on the workstation.

The ordinary CENTRAL-05 merge gate requires exact-head applicable Hosted CI,
changed-line secret scan, formal Codex Code Review with all findings/threads
resolved, accepted parents, branch rules and applicable owner-risk gates.
Extra independent Security Review is optional unless specifically required by
the owner; absence is not PASS. Known adverse findings remain blockers.
Separate physical LAN/browser, encrypted backup, maintenance and resource UAT
and activation authorization are unchanged. See AGENTS.md. This tool does not
establish those gates or deploy/activate any Store.

Hosted CI includes a separate read-only Linux job checking out the exact PR head (not the synthetic merge commit), installs isolated dependencies, and executes this CLI as a required non-skipping step. The full existing offline E2E job is unchanged; the fixture job does not represent independent security or physical acceptance.
