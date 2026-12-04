# CENTRAL-05 V1 owner/reviewer operational ceremony (candidate)

**Policy update (2026-12-04):** the owner restored the ordinary CENTRAL-05 Codex Review delivery gate. This document describes the optional additional independent-security evidence workflow, not a mandatory merge dependency. See [restored delivery policy](web_monitor_central_codex_review_delivery_policy.md). All evidence checks and limitations below remain unchanged for optional V1 use.

This runbook is an operational preparation, not a reviewer appointment,
authorization record, independent review, acceptance or merge instruction.
The Owner has approved policy V1, not any individual reviewer, key or channel.
Do not transfer source to an external AI service before the Owner verifies
and approves the service, access scope and data handling. Keep all real review
materials in owner/reviewer-controlled private storage outside the repository,
sync/backup destinations and project memory. Do not reuse production PKI keys.

## 1. Owner designates the reviewer and channel

The Owner independently records the reviewer's identity, accountable person
or service, independence from implementer, disclosure of conflicts, repository
access/data handling approval, and an approved authenticated delivery channel.
Use a trusted identity channel that the implementing agent cannot impersonate.
Do not accept an AI's claim of independence or a newly opened chat as proof.

The Owner designates the exact repository, PR, full head and base, scope,
authorization reference, permitted period and the applicable CI profile.
Obtain actual historical finding IDs and current thread state via GitHub.
Any changed head/base requires a new scope and review; do not reuse approval
of the old version. The reviewer checks the full diff and relevant dependencies,
not just the author's summary. Review read-only with disposable tests.

## 2. Reviewer supplies public key and demonstrates control

On a reviewer-controlled Linux/OpenSSL 3 machine in a new private directory,
the reviewer may create a dedicated Ed25519 key if an independently approved
key does not already exist. Example (reviewer only, not implementer):

    umask 077
    openssl genpkey -algorithm ED25519 -out review-private.pem
    openssl pkey -in review-private.pem -pubout -outform DER -out review-public.der
    sha256sum review-public.der

Never overwrite an existing key or share the private key. The Owner obtains
the 44-byte public DER and fingerprint through the approved independent
channel and confirms key control (e.g. independently generated one-time
challenge signed by reviewer and verified with that public key). Challenge
bytes must be distinct from review report domain and include a fresh random
nonce, candidate scope and expiry; never reuse a challenge. The Owner
records the independently verified identity/key/channel association and
authorization before review starts. The CLI does not perform this identity
ceremony; a matching signature by itself is insufficient.

## 3. Reviewer produces original report and detached signature

Use the exact JSON contract in
web_monitor_central_independent_review_checker.md. Explicitly state limitations,
all six coverage rows, actual commands/results, prior finding retests, open
findings and overall conclusion. Do not hide a finding or use placeholder
evidence. The independent reviewer retains the original raw report bytes.
On the reviewer's trusted machine, from the private directory:

    python -c 'from pathlib import Path; Path("review-message.bin").write_bytes(b"GLM-CENTRAL-INDEPENDENT-REVIEW-V1\x00"+Path("report.json").read_bytes())'
    openssl pkeyutl -sign -inkey review-private.pem -rawin -in review-message.bin -out report.sig
    sha256sum report.json

Deliver original report, raw signature (64 bytes), public DER and report
SHA-256 via the approved channel. Owner independently obtains the report
digest from the verified channel, not from the evidence envelope alone.
Review findings/incomplete reports remain HOLD; no report is automatically
approved. The reviewer must independently retest a changed candidate.

## 4. Owner prepares the scoped current state

Only the Owner or its separately authorized independent status authority
may issue this record. The implementing agent must not issue it for itself.
Obtain current revocation/suspension and authorization status immediately
before collecting it. Use the exact state schema from
web_monitor_central_v1_signed_delivery.md. The following is a TEMPLATE,
not a usable record (placeholders intentionally fail validation):

    {
      "policy": "central-independent-security-v1",
      "repository": "hun186/GenerativeLanguageModel",
      "pr": 423,
      "head": "2d240a02c421272d83af52db4fb7e1cf6c520a55",
      "base": "94132cc356f5d95c4826729f6b9e6f54cb720d41",
      "reviewer_id": "REPLACE_WITH_APPROVED_REVIEWER_ID",
      "key_digest": "REPLACE_WITH_INDEPENDENT_KEY_SHA256",
      "status": "UNVERIFIED",
      "authorization_ref": "REPLACE_WITH_VERIFIED_AUTHORIZATION_REFERENCE",
      "authorized_from": "REPLACE_WITH_UTC",
      "authorized_until": "REPLACE_WITH_UTC",
      "observed_at": "REPLACE_WITH_UTC",
      "valid_until": "REPLACE_WITH_UTC"
    }

Owner sets active only after actual checks. Authorization must precede the
review; observation follows review completion; expiry is no more than 24h
after observation and within authorization period. Shorter validity is
preferred. Expiry does not prove no intervening revocation. Verify fresh
status again at decision time. Record raw-state SHA-256 in the independent
owner-controlled channel before transferring its bytes to the checker.
Never use a previously valid digest to override newer revoked state.

## 5. Reconcile actual GitHub records and signed report

Independently query the exact candidate Workflow and jobs, real Codex bot
structured record, full thread history and parent chain. Keep native security
negative/pending/stale/malformed states as blockers. No native receipt can
be synthesized. For initial #423, the pre_fixture profile applies to the
observed historical workflow; check the actual definition at current head.
Prepare original machine input per web_monitor_central_delivery_evidence.md.
In the private owner-controlled directory, after validating all sources,
the following command merely packages actual inputs without changing bytes:

    python -c 'import json,base64; from pathlib import Path; m=json.loads(Path("machine.json").read_text(encoding="utf-8")); print(json.dumps(dict(machine=m,**{k:base64.b64encode(Path(v).read_bytes()).decode("ascii") for k,v in [("report_b64","report.json"),("public_key_b64","review-public.der"),("signature_b64","report.sig"),("state_b64","state.json")]})))' > envelope.json

Use a new private destination (do not overwrite an existing evidence file).
Keep report digest/state digest independently pinned outside this envelope.
Use verified original input; do not use placeholders or derive expected pins
from an untrusted submission. The checker never contacts GitHub or approves
the source. The actual first PR #423 historical finding IDs retrieved from
GitHub are:

- PRRT_kwDOPt56tc6-xMma — private RSA key consistency
- PRRT_kwDOPt56tc6-xMml — CA policy
- PRRT_kwDOPt56tc6-xT3l — genuinely self-signed non-CA regression
- PRRT_kwDOPt56tc6-7Gb- — canonical single trust root and fingerprint

Re-query all threads before use; newer findings must not be omitted.
Example command using a trusted checkout of the checker (candidate #465;
review/accept that tool independently before production reliance):

    python -m czjLLM.cli_tools.central_v1_signed_delivery \
      --ci-profile pre_fixture \
      --expected-repository hun186/GenerativeLanguageModel --expected-pr 423 \
      --expected-head 2d240a02c421272d83af52db4fb7e1cf6c520a55 \
      --expected-base 94132cc356f5d95c4826729f6b9e6f54cb720d41 \
      --expected-reviewer "$APPROVED_REVIEWER_ID" \
      --expected-digest "$INDEPENDENT_REPORT_SHA256" \
      --expected-state-digest "$INDEPENDENT_STATE_SHA256" \
      --required-finding PRRT_kwDOPt56tc6-xMma \
      --required-finding PRRT_kwDOPt56tc6-xMml \
      --required-finding PRRT_kwDOPt56tc6-xT3l \
      --required-finding PRRT_kwDOPt56tc6-7Gb- < envelope.json

No real variables or reviewer records have been provisioned. An exit 0 only
confirms supplied consistency/signature; all authority flags remain false.

## 6. Final decision remains separately controlled

Owner independently authenticates the reviewer/channel, key ownership and
fresh status, report digest, actual evidence and scope, finding retest,
current exact head/base, all applicable CI/security/branch protection and
parent acceptance. Integrated release and physical UAT remain separate.
Recheck immediately before any authorized action; changed state => HOLD.
No tool in this runbook can merge, deploy or approve an unverified report.
No credentials, private keys or real report content belong in GitHub comments
or the active memory. The actual review is still pending.
