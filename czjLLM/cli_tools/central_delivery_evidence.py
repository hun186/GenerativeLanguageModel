"""Check supplied CENTRAL-05 evidence for completeness, not authenticity."""
import argparse
import json
import re
import sys

from czjLLM.cli_tools.central_security_fixture_acceptance import TESTS

MAX_INPUT = 65536
CI_JOBS = ("offline-e2e", "windows-native-ntfs-hosted (3.10)",
           "windows-native-ntfs-hosted (3.11)", "central-security-fixture")
SCAN = "Changed-line secret scan"
REVIEWS = ("code_review", "security_review")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("non-JSON constant")


def decode(raw):
    if not raw or len(raw) > MAX_INPUT:
        raise ValueError("invalid evidence size")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                      parse_constant=_reject_constant)
    if type(data) is not dict or set(data) - {"hosted", "reviews", "fixture"}:
        raise ValueError("invalid evidence envelope")
    return data


def _positive_id(value):
    return type(value) is int and 0 < value < 2**63


def _hosted(data, expected):
    states = {name: "missing" for name in (*CI_JOBS, SCAN)}
    if data is None:
        return states
    if type(data) is not list or len(data) > len(states):
        return dict.fromkeys(states, "invalid")
    ids = {}
    seen = set()
    for row in data:
        if (type(row) is not dict or
                set(row) != {"name", "revision", "run_id", "status", "conclusion"} or
                type(row["name"]) is not str or row["name"] not in states or
                row["name"] in seen or not _positive_id(row["run_id"])):
            return dict.fromkeys(states, "invalid")
        name = row["name"]
        seen.add(name)
        ids[name] = row["run_id"]
        if row["revision"] != expected:
            states[name] = "revision_mismatch"
        elif row["status"] == "completed" and row["conclusion"] == "success":
            states[name] = "matched"
        else:
            states[name] = "not_passed"
    ci_ids = {ids[name] for name in CI_JOBS if name in ids}
    if len(ci_ids) > 1 or (SCAN in ids and ids[SCAN] in ci_ids):
        return dict.fromkeys(states, "invalid_run_binding")
    return states


def _reviews(data, expected):
    states = dict.fromkeys(REVIEWS, "missing")
    if data is None:
        return states
    if type(data) is not dict or set(data) - set(REVIEWS):
        return dict.fromkeys(states, "invalid")
    for name in REVIEWS:
        row = data.get(name)
        if row is None:
            continue
        if type(row) is not dict or set(row) != {
                "commit_sha", "status", "has_any_findings", "has_unresolved_findings"}:
            states[name] = "invalid"
        elif row["commit_sha"] is None and row["status"] is None:
            states[name] = "missing"
        elif row["commit_sha"] != expected:
            states[name] = "revision_mismatch"
        elif (row["status"] == "completed" and row["has_any_findings"] is False
              and row["has_unresolved_findings"] is False):
            states[name] = "matched"
        else:
            states[name] = "not_passed"
    return states


def _fixture(row, expected):
    if row is None:
        return "missing"
    keys = {"schema", "scope", "status", "fixture_count", "revision",
            "release_approved", "independent_security_review_verified",
            "physical_uat_verified", "production_deployed"}
    if type(row) is not dict or set(row) != keys:
        return "invalid"
    if (type(row["schema"]) is not int or row["schema"] != 1 or
            row["scope"] != "central05_disposable_security_fixtures" or
            any(row[key] is not False for key in ("release_approved",
                "independent_security_review_verified", "physical_uat_verified",
                "production_deployed"))):
        return "invalid"
    if row["status"] != "fixture_pass":
        return "not_passed"
    if row["revision"] != expected:
        return "revision_mismatch"
    if type(row["fixture_count"]) is not int or row["fixture_count"] != len(TESTS):
        return "invalid"
    return "matched"


def check(expected, data):
    if type(expected) is not str or not re.fullmatch(r"[0-9a-f]{40}", expected):
        raise ValueError("invalid expected revision")
    if type(data) is not dict or set(data) - {"hosted", "reviews", "fixture"}:
        raise ValueError("invalid evidence envelope")
    states = _hosted(data.get("hosted"), expected)
    states.update(_reviews(data.get("reviews"), expected))
    states["fixture_receipt"] = _fixture(data.get("fixture"), expected)
    complete = all(value == "matched" for value in states.values())
    return {"schema": 1, "scope": "central05_supplied_evidence_consistency",
            "revision": expected, "gates": states,
            "machine_records_complete": complete,
            "source_authenticity_verified": False, "parent_gates_verified": False,
            "owner_approval_verified": False, "physical_uat_verified": False,
            "release_approved": False, "merge_authorized": False,
            "production_deployed": False, "delivery_status": "hold"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-head", required=True)
    args = parser.parse_args(argv)
    try:
        result = check(args.expected_head, decode(sys.stdin.buffer.read(MAX_INPUT + 1)))
    except (ValueError, UnicodeError, RecursionError, OSError):
        print(json.dumps({"schema": 1, "status": "invalid_evidence",
                          "delivery_status": "hold", "release_approved": False,
                          "merge_authorized": False}))
        return 2
    print(json.dumps(result, allow_nan=False))
    return 0 if result["machine_records_complete"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
