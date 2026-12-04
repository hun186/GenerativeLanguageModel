"""Recompute signed V1 evidence against a separately pinned reviewer-state record."""
import argparse
import binascii
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import sys

from czjLLM.cli_tools import central_delivery_evidence as machine
from czjLLM.cli_tools import central_independent_review as report
from czjLLM.cli_tools import central_review_signature as signature
from czjLLM.cli_tools import central_v1_delivery as delivery

MAX_INPUT = 512 * 1024
MAX_STATE = 16384
MAX_STATUS_AGE = timedelta(hours=24)
STATE_KEYS = ("policy repository pr head base reviewer_id key_digest status "
              "authorization_ref authorized_from authorized_until observed_at valid_until")


def decode(raw):
    if type(raw) is not bytes or not raw or len(raw) > MAX_INPUT:
        raise ValueError("invalid evidence size")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=machine._pairs,
                       parse_constant=machine._reject_constant)
    if not report._keys(value, "machine report_b64 public_key_b64 signature_b64 state_b64"):
        raise ValueError("invalid evidence envelope")
    return (value["machine"], signature._b64(value["report_b64"], report.MAX_REPORT),
            signature._b64(value["public_key_b64"], 44),
            signature._b64(value["signature_b64"], 64),
            signature._b64(value["state_b64"], MAX_STATE))


def _state(raw, expected_digest, *, repository, pr, head, base, reviewer,
           report_data):
    if (type(raw) is not bytes or not 0 < len(raw) <= MAX_STATE
            or not report._match(expected_digest, report.DIGEST)):
        raise ValueError("invalid independent state pin")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=machine._pairs,
                       parse_constant=machine._reject_constant)
    if not report._keys(value, STATE_KEYS):
        raise ValueError("invalid reviewer state")
    if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), expected_digest):
        return "pin_mismatch", None
    if (value["policy"] != report.POLICY or value["repository"] != repository
            or type(value["pr"]) is not int or value["pr"] != pr
            or value["head"] != head or value["base"] != base
            or value["reviewer_id"] != reviewer
            or not report._match(value["key_digest"], report.DIGEST)
            or not report._text(value["authorization_ref"])):
        return "binding_mismatch", None
    if value["status"] != "active":
        return "not_active", None
    identity = report_data.get("reviewer")
    if type(identity) is not dict or identity.get("authorization_ref") != value["authorization_ref"]:
        return "authorization_mismatch", None
    start, end, observed, expiry = (report._utc(value[k]) for k in
        ("authorized_from", "authorized_until", "observed_at", "valid_until"))
    started, completed = (report._utc(report_data[k]) for k in ("started_at", "completed_at"))
    now = datetime.now(timezone.utc)
    if not (start <= started <= completed <= observed <= now < expiry <= end
            and expiry - observed <= MAX_STATUS_AGE):
        return "outside_validity", None
    return "matched", value["key_digest"]


def reconcile(machine_data, raw_report, public_key, detached_signature, raw_state,
              *, expected_state_digest, profile, repository, pr, head, base,
              reviewer, digest, required_findings):
    original = delivery.reconcile(
        machine_data, raw_report, profile=profile, repository=repository, pr=pr,
        head=head, base=base, reviewer=reviewer, digest=digest,
        required_findings=required_findings)
    status, key_digest = _state(
        raw_state, expected_state_digest, repository=repository, pr=pr, head=head,
        base=base, reviewer=reviewer, report_data=report.decode(raw_report))
    verified = False
    sig_status = "not_checked"
    if status == "matched":
        signed = signature.check(raw_report, public_key, detached_signature,
                                 expected_key_digest=key_digest,
                                 expected_report_digest=digest)
        verified = signed["signature_verified_against_pinned_key"]
        sig_status = signed["status"]
    return {**original, "scope": "supplied_v1_signed_delivery_consistency",
            "reviewer_state_status": status, "signature_status": sig_status,
            "signature_verified_against_pinned_key": verified,
            "unsigned_records_complete": original["supplied_records_complete"],
            "supplied_records_complete": (original["supplied_records_complete"]
                                          and status == "matched" and verified),
            "reviewer_state_source_verified": False,
            "current_key_status_verified": False, "key_ownership_verified": False,
            "delivery_status": "hold"}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ci-profile", choices=delivery.PROFILES, required=True)
    for name in ("repository", "head", "base", "reviewer", "digest", "state-digest"):
        p.add_argument("--expected-" + name, required=True)
    p.add_argument("--expected-pr", type=int, required=True)
    history = p.add_mutually_exclusive_group(required=True)
    history.add_argument("--required-finding", action="append")
    history.add_argument("--confirm-no-prior-findings", action="store_true")
    args = p.parse_args(argv)
    try:
        out = reconcile(*decode(sys.stdin.buffer.read(MAX_INPUT + 1)),
                        expected_state_digest=args.expected_state_digest,
                        profile=args.ci_profile, repository=args.expected_repository,
                        pr=args.expected_pr, head=args.expected_head, base=args.expected_base,
                        reviewer=args.expected_reviewer, digest=args.expected_digest,
                        required_findings=args.required_finding or [])
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, OSError,
            OverflowError, binascii.Error):
        print(json.dumps({"schema": 1, "status": "invalid_evidence",
                          "delivery_status": "hold", "merge_authorized": False,
                          "release_approved": False}))
        return 2
    print(json.dumps(out, allow_nan=False))
    return 0 if out["supplied_records_complete"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
