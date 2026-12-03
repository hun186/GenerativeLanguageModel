"""Synthetic contract tests; never assert a real independent review."""
import copy
import hashlib
import json

import pytest

from czjLLM.cli_tools import central_independent_review as gate

HEAD, BASE = "a"*40, "b"*40


def _report():
    return {"policy": gate.POLICY, "repository": "example/project", "pr": 1,
            "head": HEAD, "base": BASE, "report_id": "fixture-1",
            "started_at": "2025-01-01T00:00:00Z", "completed_at": "2025-01-01T00:01:00Z",
            "reviewer": {"id": "external-fixture", "accountable_reviewer": "fixture reviewer",
                         "tool": "fixture", "model": "not applicable",
                         "independence": "declared_independent", "conflicts": "none declared",
                         "authorization_ref": "fixture authorization", "provenance_ref": "fixture channel"},
            "scope": "synthetic", "diff_ref": "fixture diff", "environment": "isolated fixture",
            "limitations": "synthetic only",
            "coverage": {name: {"status": "reviewed", "code_refs": ["fixture code"],
                                "rationale": "fixture rationale", "evidence_refs": ["fixture evidence"],
                                "test_status": "passed", "test_refs": ["fixture test"]}
                         for name in gate.BOUNDARIES},
            "findings": [{"id": "prior-1", "severity": "medium", "revision": BASE,
                          "code_ref": "fixture path", "risk": "fixture risk", "evidence_refs": ["fixture evidence"],
                          "mitigation": "fixture fix", "status": "independently_closed",
                          "retest_head": HEAD, "retest_reviewer": "external-fixture",
                          "retest_refs": ["fixture retest"]}], "result": "complete_clean"}


def _check(data, **overrides):
    raw = json.dumps(data).encode()
    args = dict(repository="example/project", pr=1, head=HEAD, base=BASE,
                reviewer="external-fixture", digest=hashlib.sha256(raw).hexdigest(),
                required_findings=["prior-1"])
    args.update(overrides)
    return gate.check(raw, **args)


def test_complete_report_is_only_consistent_never_accepted():
    out = _check(_report())
    assert out["report_records_complete"]
    assert out["delivery_status"] == "hold"
    for name in ("reviewer_identity_verified", "independence_verified",
                 "source_authenticity_verified", "review_accepted", "github_state_verified",
                 "owner_approval_verified", "merge_authorized", "release_approved",
                 "physical_uat_verified", "production_deployed"):
        assert out[name] is False


@pytest.mark.parametrize("kwargs", [{"digest": "0"*64}, {"head": "c"*40},
    {"base": "c"*40}, {"pr": 2}, {"repository": "other/project"},
    {"reviewer": "other-reviewer"}, {"required_findings": ["prior-1", "missing"]}])
def test_independent_bindings_must_match(kwargs):
    assert not _check(_report(), **kwargs)["report_records_complete"]


@pytest.mark.parametrize("field,value", [("status", "incomplete"), ("test_status", "not_run"),
                                          ("evidence_refs", []), ("test_refs", [])])
def test_coverage_cannot_be_incomplete(field, value):
    data = _report()
    data["coverage"]["pki"][field] = value
    assert not _check(data)["report_records_complete"]


def test_missing_scope_and_all_not_applicable_fail():
    data = _report()
    del data["coverage"]["pki"]
    assert not _check(data)["report_records_complete"]
    data = _report()
    for row in data["coverage"].values():
        row.update(status="not_applicable", test_status="not_required")
    assert not _check(data)["report_records_complete"]


@pytest.mark.parametrize("field,value", [("status", "open"), ("retest_head", BASE),
                         ("retest_reviewer", "implementer"), ("retest_refs", [])])
def test_findings_require_exact_independent_retest(field, value):
    data = _report()
    data["findings"][0][field] = value
    assert not _check(data)["report_records_complete"]


def test_duplicates_missing_and_incomplete_are_not_clean():
    data = _report()
    data["findings"].append(copy.deepcopy(data["findings"][0]))
    assert not _check(data)["report_records_complete"]
    data = _report()
    data["findings"] = []
    assert not _check(data)["report_records_complete"]
    data = _report()
    data["result"] = "incomplete"
    assert not _check(data)["report_records_complete"]


@pytest.mark.parametrize("raw", [b'{"x":1,"x":2}', b'{"x":NaN}', b"", b"x"*(gate.MAX_REPORT+1)])
def test_invalid_json(raw):
    with pytest.raises(ValueError):
        gate.decode(raw)


def test_no_self_asserted_merge_authorization():
    data = _report()
    data["merge_authorized"] = True
    with pytest.raises(ValueError):
        _check(data)
