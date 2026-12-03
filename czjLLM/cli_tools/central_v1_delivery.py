"""Reconcile V1 supplied report and original CI records; never authorize delivery."""
import argparse
import base64
import binascii
import json
import sys

from czjLLM.cli_tools import central_delivery_evidence as machine
from czjLLM.cli_tools import central_independent_review as report

MAX_INPUT = 512 * 1024
PROFILES = ("pre_fixture", "fixture_required")


def decode(raw):
    if type(raw) is not bytes or not raw or len(raw) > MAX_INPUT:
        raise ValueError("invalid envelope size")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=machine._pairs,
                       parse_constant=machine._reject_constant)
    if type(value) is not dict or set(value) != {"machine", "report_b64"}:
        raise ValueError("invalid envelope")
    encoded = value["report_b64"]
    if type(encoded) is not str or len(encoded) > 4 * ((report.MAX_REPORT + 2) // 3):
        raise ValueError("invalid report encoding")
    original = base64.b64decode(encoded, validate=True)
    if base64.b64encode(original).decode("ascii") != encoded:
        raise ValueError("noncanonical report encoding")
    return value["machine"], original


def reconcile(machine_data, raw_report, *, profile, repository, pr, head, base,
              reviewer, digest, required_findings):
    if profile not in PROFILES:
        raise ValueError("invalid independently selected CI profile")
    # Existing checker remains unchanged, including its native security state.
    original = machine.check(head, machine_data)
    checked = report.check(raw_report, repository=repository, pr=pr, head=head,
                           base=base, reviewer=reviewer, digest=digest,
                           required_findings=required_findings)
    gates = dict(original["gates"])
    # An alternate review cannot erase a negative, pending, stale, or malformed
    # native security result. Only a genuinely absent record or clean native
    # record is compatible with this offline alternate path.
    reviews = machine_data.get("reviews")
    native = reviews.get("security_review") if type(reviews) is dict else None
    absent = (reviews is None or type(reviews) is dict) and (
        native is None or (type(native) is dict and set(native) == {
            "commit_sha", "status", "has_any_findings", "has_unresolved_findings"}
            and all(v is None for v in native.values())))
    native_compatible = ((gates["security_review"] == "missing" and absent)
                         or gates["security_review"] == "matched")
    required_jobs = (*machine.CI_JOBS, machine.SCAN)
    if profile == "pre_fixture":
        required_jobs = tuple(n for n in required_jobs if n != "central-security-fixture")
        # This profile applies only to independently verified historical
        # workflow definitions. Unexpected fixture records cannot be ignored.
        fixture_ok = (gates["central-security-fixture"] == "missing"
                      and gates["fixture_receipt"] == "missing")
    else:
        fixture_ok = gates["fixture_receipt"] == "matched"
    ordinary_complete = (all(gates[n] == "matched" for n in required_jobs)
                         and gates["code_review"] == "matched" and fixture_ok)
    return {"schema": 1, "policy": report.POLICY,
            "scope": "supplied_v1_delivery_consistency", "revision": head,
            "ci_profile": profile, "machine_gates": gates,
            "ordinary_records_complete": ordinary_complete,
            "native_security_compatible": native_compatible,
            "alternate_report_checks": checked["checks"],
            "alternate_report_records_complete": checked["report_records_complete"],
            "supplied_records_complete": (ordinary_complete and native_compatible
                                          and checked["report_records_complete"]),
            "profile_verified": False, "reviewer_identity_verified": False,
            "independence_verified": False, "source_authenticity_verified": False,
            "github_state_verified": False, "parent_gates_verified": False,
            "owner_approval_verified": False, "review_accepted": False,
            "physical_uat_verified": False, "merge_authorized": False,
            "release_approved": False, "production_deployed": False,
            "delivery_status": "hold"}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ci-profile", choices=PROFILES, required=True)
    for name in ("repository", "head", "base", "reviewer", "digest"):
        p.add_argument("--expected-" + name, required=True)
    p.add_argument("--expected-pr", type=int, required=True)
    history = p.add_mutually_exclusive_group(required=True)
    history.add_argument("--required-finding", action="append")
    history.add_argument("--confirm-no-prior-findings", action="store_true")
    args = p.parse_args(argv)
    try:
        m, raw = decode(sys.stdin.buffer.read(MAX_INPUT + 1))
        out = reconcile(m, raw, profile=args.ci_profile,
                        repository=args.expected_repository, pr=args.expected_pr,
                        head=args.expected_head, base=args.expected_base,
                        reviewer=args.expected_reviewer, digest=args.expected_digest,
                        required_findings=args.required_finding or [])
    except (ValueError, TypeError, UnicodeError, RecursionError, OSError, OverflowError,
            binascii.Error):
        print(json.dumps({"schema": 1, "status": "invalid_evidence",
                          "delivery_status": "hold", "merge_authorized": False,
                          "release_approved": False}))
        return 2
    print(json.dumps(out, allow_nan=False))
    return 0 if out["supplied_records_complete"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
