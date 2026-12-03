# V1 detached report signature verification (candidate)

Optional technical provenance mechanism for owner-selected reviewers. The
reviewer keeps the Ed25519 private key under independent control; never send
it to GLM, commit it, or reuse a production PKI key. The owner independently
verifies reviewer identity, independence and key ownership and obtains the
SHA-256 of the canonical 44-byte Ed25519 SPKI DER public key through an
approved channel. No reviewer/key is registered or approved by this change.

The signature is raw 64-byte Ed25519 over the domain prefix
GLM-CENTRAL-INDEPENDENT-REVIEW-V1 followed by one NUL byte and the exact
original report JSON bytes. Sign only after the reviewer finalizes the
report. The owner obtains the expected report digest through the approved
channel. Input JSON has exactly report_b64, public_key_b64, signature_b64
(canonical standard Base64). No private key is accepted.

    python -m czjLLM.cli_tools.central_review_signature --expected-key-digest KEY_SHA256 --expected-report-digest REPORT_SHA256 < PRIVATE_SIGNATURE_ENVELOPE.json

Exit 0 verifies a signature under the supplied independently pinned public
key; exit 3 mismatch/unavailable; exit 2 invalid. All outputs remain HOLD.
This is a cryptographic proof of possession for these bytes, not proof of
reviewer identity, independence, current key authorization/revocation, report
truth, or merge authority. Verify key status independently for each review.
Do not use a self-supplied pin or accept a detached signature alone.

Linux/OpenSSL 3; trusted local executable/system and same-UID environment,
private disposable /tmp directory, bounded input, no network, no production
credentials, no subprocess output. Run on an owner-controlled machine; do not
place private review content in synced storage. Cleanup is not secure erasure.
Existing V1 report checker and all machine/owner/parent/physical gates remain
separate. Actual reviewer/key confirmation and final integration pending.
