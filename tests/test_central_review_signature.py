"""Real disposable Ed25519 fixtures, not reviewer identity or release proof."""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest

from czjLLM.cli_tools import central_review_signature as gate


@pytest.fixture
def signed(tmp_path):
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux OpenSSL signature verifier")
    executable = shutil.which("openssl", path=os.defpath)
    assert executable, "required OpenSSL missing"
    def run(*args):
        subprocess.run([executable, *args], cwd=tmp_path, check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10)
    raw = b'{"synthetic":"disposable test only"}'
    (tmp_path / "message").write_bytes(gate.DOMAIN + raw)
    for name in ("one", "two"):
        run("genpkey", "-algorithm", "ED25519", "-out", name+".pem")
        run("pkey", "-in", name+".pem", "-pubout", "-outform", "DER", "-out", name+".der")
    run("pkeyutl", "-sign", "-inkey", "one.pem", "-rawin", "-in", "message", "-out", "sig")
    return raw, (tmp_path/"one.der").read_bytes(), (tmp_path/"sig").read_bytes(), (tmp_path/"two.der").read_bytes()


def _check(raw, key, sig, **overrides):
    pins = dict(expected_key_digest=hashlib.sha256(key).hexdigest(),
                expected_report_digest=hashlib.sha256(raw).hexdigest())
    pins.update(overrides)
    return gate.check(raw, key, sig, **pins)


def test_real_signature_verified_but_no_authority(signed):
    out = _check(*signed[:3])
    assert out["signature_verified_against_pinned_key"]
    assert out["delivery_status"] == "hold"
    assert all(out[key] is False for key in ("reviewer_identity_verified",
        "independence_verified", "key_ownership_verified", "source_authenticity_verified",
        "review_accepted", "owner_approval_verified", "merge_authorized",
        "release_approved", "production_deployed"))


def test_report_or_signature_tampering_even_with_new_digest(signed):
    raw, key, sig, _ = signed
    assert not _check(raw+b" ", key, sig)["signature_verified_against_pinned_key"]
    bad = bytes([sig[0]^1])+sig[1:]
    assert not _check(raw, key, bad)["signature_verified_against_pinned_key"]


def test_key_substitution_even_with_new_pin(signed):
    raw, _, sig, other = signed
    assert not _check(raw, other, sig)["signature_verified_against_pinned_key"]


@pytest.mark.parametrize("pin", ["expected_key_digest", "expected_report_digest"])
def test_wrong_independent_pin(signed, pin):
    out = _check(*signed[:3], **{pin: "0"*64})
    assert out["status"] == "pin_mismatch"


def test_key_and_signature_encoding_constraints(signed):
    raw, key, sig, _ = signed
    for badkey, badsig in ((key+b"x", sig), (b"x"*44, sig), (key, sig[:-1])):
        with pytest.raises(ValueError):
            _check(raw, badkey, badsig)


def test_strict_envelope_and_original_bytes(signed):
    raw, key, sig, _ = signed
    data = dict(zip(("report_b64", "public_key_b64", "signature_b64"),
                    (base64.b64encode(v).decode() for v in (raw,key,sig))))
    assert gate.decode(json.dumps(data).encode()) == (raw,key,sig)
    data["signature_b64"] += "="
    with pytest.raises(ValueError):
        gate.decode(json.dumps(data).encode())
    with pytest.raises(ValueError):
        gate.decode(b'{"report_b64":"","report_b64":"","public_key_b64":"","signature_b64":""}')


def test_unavailable_openssl_is_hold(signed, monkeypatch):
    monkeypatch.setattr(gate.shutil, "which", lambda *a, **k: None)
    out = _check(*signed[:3])
    assert out["status"] == "unavailable"
    assert not out["signature_verified_against_pinned_key"]
