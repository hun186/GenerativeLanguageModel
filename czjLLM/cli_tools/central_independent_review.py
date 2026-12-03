"""Provider-neutral V1 report consistency check; never authenticates or approves."""
import argparse
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
import sys

from czjLLM.cli_tools.central_delivery_evidence import _pairs, _reject_constant

POLICY = "central-independent-security-v1"
MAX_REPORT = 256 * 1024
BOUNDARIES = ("authentication", "pki", "filesystem", "ipc",
              "backup_recovery", "resources_privacy")
SEVERITIES = ("critical", "high", "medium", "low", "informational")
ID = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"
SHA = r"[0-9a-f]{40}"
DIGEST = r"[0-9a-f]{64}"


def _match(value, pattern):
    return type(value) is str and re.fullmatch(pattern, value) is not None


def _text(value):
    return type(value) is str and 0 < len(value) <= 4096 and bool(value.strip())


def _refs(value):
    return (type(value) is list and 0 < len(value) <= 64
            and all(_text(v) for v in value))


def _keys(value, keys):
    return type(value) is dict and set(value) == set(keys.split())


def _utc(value):
    if not _match(value, r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"):
        raise ValueError("invalid timestamp")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def decode(raw):
    if type(raw) is not bytes or not raw or len(raw) > MAX_REPORT:
        raise ValueError("invalid report size")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                      parse_constant=_reject_constant)


def check(raw, *, repository, pr, head, base, reviewer, digest, required_findings):
    if (not _match(repository, r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
            or type(pr) is not int or not 0 < pr < 2**63
            or not _match(head, SHA) or not _match(base, SHA)
            or not _match(reviewer, ID) or not _match(digest, DIGEST)
            or type(required_findings) not in (list, tuple)
            or len(required_findings) > 128
            or not all(_match(v, ID) for v in required_findings)
            or len(set(required_findings)) != len(required_findings)):
        raise ValueError("invalid independently selected bindings")
    data = decode(raw)
    states = dict.fromkeys(("digest", "revision", "reviewer", "metadata", "coverage",
                            "findings", "overall"), "invalid")
    states["digest"] = "matched" if hmac.compare_digest(
        hashlib.sha256(raw).hexdigest(), digest) else "mismatch"
    if not _keys(data, "policy repository pr head base report_id started_at completed_at reviewer scope diff_ref environment limitations coverage findings result"):
        raise ValueError("invalid report envelope")
    if (data["policy"] == POLICY and data["repository"] == repository
            and type(data["pr"]) is int and data["pr"] == pr
            and data["head"] == head and data["base"] == base):
        states["revision"] = "matched"
    identity = data["reviewer"]
    if (_keys(identity, "id accountable_reviewer tool model independence conflicts authorization_ref provenance_ref")
            and identity["id"] == reviewer
            and all(_text(identity[key]) for key in (
                "accountable_reviewer", "tool", "model", "conflicts",
                "authorization_ref", "provenance_ref"))
            and identity["independence"] == "declared_independent"):
        states["reviewer"] = "matched"
    if (_match(data["report_id"], ID)
            and all(_text(data[key]) for key in ("scope", "diff_ref", "environment", "limitations"))
            and _utc(data["started_at"]) <= _utc(data["completed_at"])
            <= datetime.now(timezone.utc)):
        states["metadata"] = "matched"
    coverage = data["coverage"]
    if type(coverage) is dict and set(coverage) == set(BOUNDARIES):
        complete = True
        reviewed = 0
        for row in coverage.values():
            if (not _keys(row, "status code_refs rationale evidence_refs test_status test_refs")
                    or row["status"] not in ("reviewed", "not_applicable")
                    or not _refs(row["code_refs"]) or not _text(row["rationale"])
                    or not _refs(row["evidence_refs"])
                    or row["test_status"] not in ("passed", "not_required")
                    or not _refs(row["test_refs"])):
                complete = False
                break
            if row["status"] == "reviewed":
                reviewed += 1
            elif row["test_status"] != "not_required":
                complete = False
        if complete and reviewed:
            states["coverage"] = "matched"
    findings = data["findings"]
    if type(findings) is list and len(findings) <= 128:
        ids = set()
        complete = True
        for row in findings:
            if (not _keys(row, "id severity revision code_ref risk evidence_refs mitigation status retest_head retest_reviewer retest_refs")
                    or not _match(row["id"], ID) or row["id"] in ids
                    or row["severity"] not in SEVERITIES
                    or not _match(row["revision"], SHA)
                    or not all(_text(row[key]) for key in ("code_ref", "risk", "mitigation"))
                    or not _refs(row["evidence_refs"])
                    or row["status"] != "independently_closed"
                    or row["retest_head"] != head or row["retest_reviewer"] != reviewer
                    or not _refs(row["retest_refs"])):
                complete = False
                break
            ids.add(row["id"])
        if complete and set(required_findings) <= ids:
            states["findings"] = "matched"
    if data["result"] == "complete_clean":
        states["overall"] = "matched"
    return {"schema": 1, "policy": POLICY, "scope": "supplied_report_consistency",
            "revision": head, "checks": states,
            "report_records_complete": all(v == "matched" for v in states.values()),
            "reviewer_identity_verified": False, "independence_verified": False,
            "source_authenticity_verified": False, "review_accepted": False,
            "github_state_verified": False, "owner_approval_verified": False,
            "merge_authorized": False, "release_approved": False,
            "physical_uat_verified": False, "production_deployed": False,
            "delivery_status": "hold"}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("repository", "head", "base", "reviewer", "digest"):
        p.add_argument("--expected-" + name, required=True)
    p.add_argument("--expected-pr", required=True, type=int)
    historical = p.add_mutually_exclusive_group(required=True)
    historical.add_argument("--required-finding", action="append")
    historical.add_argument("--confirm-no-prior-findings", action="store_true")
    args = p.parse_args(argv)
    try:
        result = check(sys.stdin.buffer.read(MAX_REPORT + 1),
                       repository=args.expected_repository, pr=args.expected_pr,
                       head=args.expected_head, base=args.expected_base,
                       reviewer=args.expected_reviewer, digest=args.expected_digest,
                       required_findings=args.required_finding or [])
    except (ValueError, TypeError, UnicodeError, RecursionError, OSError, OverflowError):
        print(json.dumps({"schema": 1, "status": "invalid_report",
                          "delivery_status": "hold", "merge_authorized": False,
                          "release_approved": False}))
        return 2
    print(json.dumps(result, allow_nan=False))
    return 0 if result["report_records_complete"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
