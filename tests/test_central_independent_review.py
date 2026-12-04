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

# Integration fixtures are synthetic; no external reviewer or real release.
from czjLLM.cli_tools import central_v1_delivery as delivery
from czjLLM.cli_tools import central_delivery_evidence as machine_gate
import base64


def _machine(profile="fixture_required"):
    names = list(machine_gate.CI_JOBS)
    if profile == "pre_fixture":
        names.remove("central-security-fixture")
    rows = [dict(name=name, revision=HEAD, run_id=1, status="completed",
                 conclusion="success") for name in names]
    rows.append(dict(name=machine_gate.SCAN, revision=HEAD, run_id=2,
                     status="completed", conclusion="success"))
    data = {"hosted": rows, "reviews": {"code_review": dict(
        commit_sha=HEAD, status="completed", has_any_findings=False,
        has_unresolved_findings=False)}}
    if profile == "fixture_required":
        data["fixture"] = dict(schema=1, scope="central05_disposable_security_fixtures",
                               status="fixture_pass", fixture_count=len(machine_gate.TESTS),
                               revision=HEAD, release_approved=False,
                               independent_security_review_verified=False,
                               physical_uat_verified=False, production_deployed=False)
    return data


def _integrate(data=None, report_data=None, profile="fixture_required", **kwargs):
    raw = json.dumps(_report() if report_data is None else report_data).encode()
    bindings = dict(repository="example/project", pr=1, head=HEAD, base=BASE,
                    reviewer="external-fixture", digest=hashlib.sha256(raw).hexdigest(),
                    required_findings=["prior-1"])
    bindings.update(kwargs)
    return delivery.reconcile(_machine(profile) if data is None else data,
                              raw, profile=profile, **bindings)


@pytest.mark.parametrize("profile", delivery.PROFILES)
def test_v1_integration_complete_but_all_authority_false(profile):
    out = _integrate(profile=profile)
    assert out["supplied_records_complete"]
    assert out["machine_gates"]["security_review"] == "missing"
    assert out["delivery_status"] == "hold"
    assert all(out[key] is False for key in (
        "profile_verified", "reviewer_identity_verified", "independence_verified",
        "source_authenticity_verified", "github_state_verified", "parent_gates_verified",
        "owner_approval_verified", "review_accepted", "physical_uat_verified",
        "merge_authorized", "release_approved", "production_deployed"))


@pytest.mark.parametrize("name", (*machine_gate.CI_JOBS, machine_gate.SCAN))
def test_v1_integration_every_required_job_remains_required(name):
    m = _machine()
    m["hosted"] = [x for x in m["hosted"] if x["name"] != name]
    assert not _integrate(m)["supplied_records_complete"]


@pytest.mark.parametrize("field", ["code_review", "fixture"])
def test_v1_integration_does_not_replace_ordinary_gates(field):
    m = _machine()
    if field == "fixture":
        del m[field]
    else:
        del m["reviews"][field]
    assert not _integrate(m)["supplied_records_complete"]


@pytest.mark.parametrize("native", [
    dict(commit_sha=HEAD, status="completed", has_any_findings=True, has_unresolved_findings=True),
    dict(commit_sha=HEAD, status="running", has_any_findings=None, has_unresolved_findings=None),
    dict(commit_sha=BASE, status="completed", has_any_findings=False, has_unresolved_findings=False),
    dict(commit_sha=None, status=None, has_any_findings=True, has_unresolved_findings=None),
    {"status": None},
])
def test_v1_integration_cannot_erase_native_security_blocker(native):
    m = _machine()
    m["reviews"]["security_review"] = native
    out = _integrate(m)
    assert out["alternate_report_records_complete"]
    assert not out["native_security_compatible"]
    assert not out["supplied_records_complete"]


def test_v1_integration_preserves_clean_native_and_absent_null_record():
    m = _machine()
    m["reviews"]["security_review"] = dict.fromkeys(
        ("commit_sha", "status", "has_any_findings", "has_unresolved_findings"))
    assert _integrate(m)["supplied_records_complete"]
    m["reviews"]["security_review"] = dict(commit_sha=HEAD, status="completed",
        has_any_findings=False, has_unresolved_findings=False)
    assert _integrate(m)["supplied_records_complete"]


def test_v1_integration_profile_cannot_ignore_present_fixture_or_missing_new_fixture():
    assert not _integrate(_machine(), profile="pre_fixture")["supplied_records_complete"]
    assert not _integrate(_machine("pre_fixture"))["supplied_records_complete"]


def test_v1_integration_digest_revision_and_finding_mismatch():
    for kw in (dict(digest="0"*64), dict(base="c"*40), dict(required_findings=["missing"])):
        assert not _integrate(**kw)["supplied_records_complete"]


def test_v1_integration_original_report_bytes_and_strict_envelope():
    raw = json.dumps(_report(), indent=2).encode()
    envelope = {"machine": _machine(), "report_b64": base64.b64encode(raw).decode()}
    m, decoded = delivery.decode(json.dumps(envelope).encode())
    assert decoded == raw and m == envelope["machine"]
    envelope["report_b64"] += "="
    with pytest.raises(ValueError):
        delivery.decode(json.dumps(envelope).encode())
    with pytest.raises(ValueError):
        delivery.decode(b'{"machine":{},"machine":{},"report_b64":""}')
    with pytest.raises(ValueError):
        delivery.decode(b'{"machine":{},"report_b64":"","merge_authorized":true}')

# Combined real-signature integration, using only disposable generated keys.
from datetime import datetime, timedelta, timezone
import os
import shutil
import subprocess
import sys

from czjLLM.cli_tools import central_v1_signed_delivery as signed_delivery
from czjLLM.cli_tools import central_review_signature as signature_gate


@pytest.fixture
def signed_delivery_data(tmp_path):
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux OpenSSL integration")
    executable = shutil.which("openssl", path=os.defpath)
    assert executable, "required OpenSSL missing"
    def run(*args):
        subprocess.run([executable, *args], cwd=tmp_path, check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    def stamp(delta):
        return (now + delta).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = _report()
    data.update(started_at=stamp(-timedelta(minutes=20)),
                completed_at=stamp(-timedelta(minutes=10)))
    raw = json.dumps(data).encode()
    (tmp_path/"message").write_bytes(signature_gate.DOMAIN + raw)
    run("genpkey", "-algorithm", "ED25519", "-out", "fixture.pem")
    run("pkey", "-in", "fixture.pem", "-pubout", "-outform", "DER", "-out", "fixture.der")
    run("pkeyutl", "-sign", "-inkey", "fixture.pem", "-rawin", "-in", "message", "-out", "sig")
    public = (tmp_path/"fixture.der").read_bytes()
    state = dict(policy=gate.POLICY, repository="example/project", pr=1,
                 head=HEAD, base=BASE, reviewer_id="external-fixture",
                 key_digest=hashlib.sha256(public).hexdigest(), status="active",
                 authorization_ref="fixture authorization",
                 authorized_from=stamp(-timedelta(hours=1)),
                 authorized_until=stamp(timedelta(days=2)),
                 observed_at=stamp(-timedelta(minutes=5)),
                 valid_until=stamp(timedelta(hours=1)))
    return raw, public, (tmp_path/"sig").read_bytes(), state


def _signed(data, *, state=None, raw=None, sig=None, machine_data=None, **overrides):
    original, public, signature, initial_state = data
    raw = original if raw is None else raw
    state_bytes = json.dumps(initial_state if state is None else state).encode()
    bindings = dict(expected_state_digest=hashlib.sha256(state_bytes).hexdigest(),
                    profile="fixture_required", repository="example/project", pr=1,
                    head=HEAD, base=BASE, reviewer="external-fixture",
                    digest=hashlib.sha256(raw).hexdigest(), required_findings=["prior-1"])
    bindings.update(overrides)
    return signed_delivery.reconcile(_machine() if machine_data is None else machine_data,
        raw, public, signature if sig is None else sig, state_bytes, **bindings)


def test_signed_delivery_complete_but_no_authority(signed_delivery_data):
    out = _signed(signed_delivery_data)
    assert out["supplied_records_complete"]
    assert out["signature_verified_against_pinned_key"]
    assert out["delivery_status"] == "hold"
    assert all(out[key] is False for key in (
        "reviewer_state_source_verified", "current_key_status_verified", "key_ownership_verified",
        "source_authenticity_verified", "independence_verified", "review_accepted",
        "reviewer_identity_verified", "owner_approval_verified", "merge_authorized",
        "release_approved", "production_deployed", "physical_uat_verified"))


@pytest.mark.parametrize("field,value", [
    ("status", "revoked"), ("status", "suspended"), ("head", BASE),
    ("base", HEAD), ("reviewer_id", "different"), ("pr", 2),
    ("authorization_ref", "other approval"), ("key_digest", "0"*64),
    ("observed_at", "2000-01-01T00:00:00Z"),
    ("valid_until", "2000-01-01T00:00:00Z"),
    ("authorized_from", "2099-01-01T00:00:00Z"),
    ("authorized_until", "2000-01-01T00:00:00Z"),
])
def test_signed_delivery_rejects_state_binding_and_validity(signed_delivery_data, field, value):
    state = dict(signed_delivery_data[3], **{field: value})
    assert not _signed(signed_delivery_data, state=state)["supplied_records_complete"]


def test_signed_delivery_cannot_mix_reports_or_state_pins(signed_delivery_data):
    data = signed_delivery_data
    assert not _signed(data, raw=data[0]+b" ")["supplied_records_complete"]
    assert not _signed(data, expected_state_digest="0"*64)["supplied_records_complete"]
    assert not _signed(data, sig=bytes([data[2][0]^1])+data[2][1:])["supplied_records_complete"]


def test_signed_delivery_keeps_original_machine_and_history_blockers(signed_delivery_data):
    m = _machine()
    m["reviews"]["security_review"] = dict(commit_sha=HEAD, status="running",
        has_any_findings=None, has_unresolved_findings=None)
    assert not _signed(signed_delivery_data, machine_data=m)["supplied_records_complete"]
    assert not _signed(signed_delivery_data, required_findings=["missing"])["supplied_records_complete"]


def test_signed_delivery_exact_envelope(signed_delivery_data):
    raw, key, sig, state = signed_delivery_data
    state_raw = json.dumps(state).encode()
    value = dict(machine=_machine(), **{name: base64.b64encode(v).decode()
        for name,v in zip(("report_b64", "public_key_b64", "signature_b64", "state_b64"),
                          (raw,key,sig,state_raw))})
    assert signed_delivery.decode(json.dumps(value).encode()) == (_machine(),raw,key,sig,state_raw)
    value["merge_authorized"] = True
    with pytest.raises(ValueError):
        signed_delivery.decode(json.dumps(value).encode())

