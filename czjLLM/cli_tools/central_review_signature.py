"""Verify a detached V1 report signature against independently supplied pins."""
import argparse
import base64
import binascii
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from czjLLM.cli_tools import central_independent_review as report
from czjLLM.cli_tools.central_delivery_evidence import _pairs, _reject_constant

DOMAIN = b"GLM-CENTRAL-INDEPENDENT-REVIEW-V1\x00"
ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")
MAX_INPUT = 384 * 1024


def _b64(value, maximum):
    if type(value) is not str or len(value) > 4 * ((maximum + 2) // 3):
        raise ValueError("invalid encoding")
    decoded = base64.b64decode(value, validate=True)
    if len(decoded) > maximum or base64.b64encode(decoded).decode("ascii") != value:
        raise ValueError("invalid encoding")
    return decoded


def decode(raw):
    if type(raw) is not bytes or not raw or len(raw) > MAX_INPUT:
        raise ValueError("invalid envelope size")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                      parse_constant=_reject_constant)
    if type(data) is not dict or set(data) != {"report_b64", "public_key_b64", "signature_b64"}:
        raise ValueError("invalid envelope")
    return (_b64(data["report_b64"], report.MAX_REPORT),
            _b64(data["public_key_b64"], 44), _b64(data["signature_b64"], 64))


def _verify(raw, public_key, signature):
    if not sys.platform.startswith("linux"):
        return "unavailable"
    executable = shutil.which("openssl", path=os.defpath)
    if not executable or not os.path.isabs(executable):
        return "unavailable"
    try:
        with tempfile.TemporaryDirectory(prefix="glm-review-signature-", dir="/tmp") as root:
            directory = Path(root)
            for name, data in (("message", DOMAIN + raw), ("public.der", public_key),
                               ("signature", signature)):
                with (directory / name).open("xb") as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write(data)
            result = subprocess.run(
                [executable, "pkeyutl", "-verify", "-pubin", "-keyform", "DER",
                 "-inkey", "public.der", "-rawin", "-in", "message", "-sigfile", "signature"],
                cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, close_fds=True, umask=0o077, timeout=10,
                env={"PATH": os.defpath, "LANG": "C", "LC_ALL": "C",
                     "OPENSSL_CONF": "/dev/null"})
            return "verified" if result.returncode == 0 else "not_verified"
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def check(raw, public_key, signature, *, expected_key_digest, expected_report_digest):
    if (not all(type(x) is str and re.fullmatch(r"[0-9a-f]{64}", x)
                for x in (expected_key_digest, expected_report_digest))
            or type(raw) is not bytes or not 0 < len(raw) <= report.MAX_REPORT
            or type(public_key) is not bytes or len(public_key) != 44
            or not public_key.startswith(ED25519_SPKI_PREFIX)
            or type(signature) is not bytes or len(signature) != 64):
        raise ValueError("invalid signature input")
    key_match = hmac.compare_digest(hashlib.sha256(public_key).hexdigest(), expected_key_digest)
    report_match = hmac.compare_digest(hashlib.sha256(raw).hexdigest(), expected_report_digest)
    status = _verify(raw, public_key, signature) if key_match and report_match else "pin_mismatch"
    return {"schema": 1, "policy": report.POLICY, "scope": "detached_report_signature",
            "status": status, "key_pin_matched": key_match, "report_pin_matched": report_match,
            "signature_verified_against_pinned_key": status == "verified",
            "reviewer_identity_verified": False, "independence_verified": False,
            "key_ownership_verified": False, "source_authenticity_verified": False,
            "review_accepted": False, "owner_approval_verified": False,
            "merge_authorized": False, "release_approved": False,
            "production_deployed": False, "delivery_status": "hold"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-key-digest", required=True)
    parser.add_argument("--expected-report-digest", required=True)
    args = parser.parse_args(argv)
    try:
        result = check(*decode(sys.stdin.buffer.read(MAX_INPUT + 1)),
                       expected_key_digest=args.expected_key_digest,
                       expected_report_digest=args.expected_report_digest)
    except (ValueError, TypeError, UnicodeError, RecursionError, OSError, binascii.Error):
        print(json.dumps({"schema": 1, "status": "invalid_evidence",
                          "delivery_status": "hold", "merge_authorized": False}))
        return 2
    print(json.dumps(result, allow_nan=False))
    return 0 if result["signature_verified_against_pinned_key"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
