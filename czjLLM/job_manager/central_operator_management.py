"""Local verified operator status and durable revocation; not TLS enforcement."""
import argparse
from dataclasses import asdict, dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import ssl
import tempfile
import time

from czjLLM.job_manager.central_client_ca import CLIENT_CA, _check_distinct
from czjLLM.job_manager.central_operator_enrollment import OPERATOR_ID, PIN, REGISTRY, _write
from czjLLM.job_manager.central_pki import (
    IDENTITY, PKIUnavailable, _acquire, _openssl, _openssl_read_only_scope, _private_dir,
    _private_file, _settings, _sync_dir, _trusted_parent, _validate_ca,
)
from czjLLM.job_manager.central_singleton import SingletonUnavailable

REVOKED = "revocation.json"
SUCCESSOR = "successor-v1"
PREDECESSOR = "predecessor.json"
MAX_GENERATIONS = 16


@dataclass(frozen=True)
class OperatorStatus:
    operator_id: str
    serial: str
    certificate_sha256: str
    not_after: str
    status: str


def _json_bytes(value):
    return (json.dumps(value, sort_keys=True)+"\n").encode("ascii")


def _record(path):
    _private_file(path)
    raw = path.read_bytes()
    try:
        data = json.loads(raw.decode("ascii"))
        if type(data) is not dict or raw != _json_bytes(data):
            raise PKIUnavailable("invalid canonical record")
    except (ValueError, RecursionError):
        raise PKIUnavailable("invalid canonical record") from None
    return data


def _inspect(executable, directory, operator_id, server_pin, client_pin, client):
    _private_dir(directory)
    data = _record(directory/"registration.json")
    expected = {"schema", "operator_id", "serial", "certificate_sha256",
                "client_ca_sha256", "server_ca_sha256", "not_after"}
    if (set(data) != expected or type(data["schema"]) is not int or data["schema"] != 1
            or data["operator_id"] != operator_id
            or data["server_ca_sha256"] != server_pin or data["client_ca_sha256"] != client_pin
            or type(data["serial"]) is not str or not re.fullmatch(r"[0-9a-f]{32}", data["serial"])
            or type(data["certificate_sha256"]) is not str
            or not PIN.fullmatch(data["certificate_sha256"])
            or type(data["not_after"]) is not str):
        raise PKIUnavailable("invalid registration metadata")
    cert = directory/"certificate.pem"
    _private_file(cert)
    def inspect(*args):
        return _openssl(executable, directory, "x509", "-in", "certificate.pem",
                        *args, capture=True)
    if cert.read_bytes().replace(b"\r\n", b"\n").strip() != inspect("-outform", "PEM").strip():
        raise PKIUnavailable("expected single canonical certificate")
    fingerprint = hashlib.sha256(inspect("-outform", "DER")).hexdigest()
    if not hmac.compare_digest(fingerprint, data["certificate_sha256"]):
        raise PKIUnavailable("certificate fingerprint mismatch")
    # One x509 invocation for the four fixed metadata fields. OpenSSL
    # preserves option order for these print flags. Reject any unexpected
    # shape rather than interpreting ambiguous output.
    metadata = inspect("-serial", "-subject", "-nameopt", "RFC2253",
                       "-startdate", "-enddate", "-noout").decode("ascii").splitlines()
    if len(metadata) != 4:
        raise PKIUnavailable("invalid certificate metadata")
    serial, subject, start, end = metadata
    if serial.lower() != "serial="+data["serial"]:
        raise PKIUnavailable("certificate serial mismatch")
    if subject != "subject=CN="+operator_id:
        raise PKIUnavailable("certificate subject mismatch")
    ext = [line.strip() for line in inspect("-noout", "-ext",
            "basicConstraints,keyUsage,extendedKeyUsage").decode("ascii").splitlines()]
    if ext != ["X509v3 Basic Constraints: critical", "CA:FALSE",
               "X509v3 Key Usage: critical", "Digital Signature",
               "X509v3 Extended Key Usage:", "TLS Web Client Authentication"]:
        raise PKIUnavailable("certificate policy mismatch")
    verify = ("verify", "-x509_strict", "-auth_level", "2")
    trust = ("-purpose", "sslclient", "-trusted", str(client/"ca.pem"), "certificate.pem")
    _openssl(executable, directory, *verify, "-no_check_time", *trust)
    if not start.startswith("notBefore=") or end != "notAfter="+data["not_after"]:
        raise PKIUnavailable("certificate validity metadata mismatch")
    begins = ssl.cert_time_to_seconds(start[len("notBefore="):])
    expires = ssl.cert_time_to_seconds(data["not_after"])
    if begins >= expires:
        raise PKIUnavailable("invalid validity")
    now = time.time()
    status = "not_yet_valid" if now < begins else "expired" if now >= expires else "valid"
    if status == "valid":
        _openssl(executable, directory, *verify, *trust)
    marker = {"schema": 1, "operator_id": operator_id, "serial": data["serial"],
              "certificate_sha256": fingerprint, "client_ca_sha256": client_pin}
    try:
        (directory/REVOKED).lstat()
    except FileNotFoundError:
        pass
    else:
        if _json_bytes(_record(directory/REVOKED)) != _json_bytes(marker):
            raise PKIUnavailable("invalid revocation record")
        status = "revoked"
    return OperatorStatus(operator_id, data["serial"], fingerprint, data["not_after"], status), marker


def _chain(executable, initial, operator_id, server_pin, client_pin, client):
    """Validate every generation and its exact predecessor link; no fallback."""
    entries = []
    seen = set()
    target = initial
    while True:
        if len(entries) >= MAX_GENERATIONS:
            raise PKIUnavailable("operator generation limit exceeded")
        result, marker = _inspect(executable, target, operator_id, server_pin, client_pin, client)
        if result.certificate_sha256 in seen or any(
                old.serial == result.serial for _, old, _ in entries):
            raise PKIUnavailable("duplicate operator generation")
        seen.add(result.certificate_sha256)
        if entries:
            previous = entries[-1][1]
            link = {"schema": 1, "previous_serial": previous.serial,
                    "previous_sha256": previous.certificate_sha256}
            if _json_bytes(_record(target/PREDECESSOR)) != _json_bytes(link):
                raise PKIUnavailable("invalid predecessor link")
            if previous.status == "revoked":
                raise PKIUnavailable("revoked predecessor cannot have successor")
        else:
            try:
                (target/PREDECESSOR).lstat()
            except FileNotFoundError:
                pass
            else:
                raise PKIUnavailable("unexpected initial predecessor")
        entries.append((target, result, marker))
        target = target/SUCCESSOR
        try:
            target.lstat()
        except FileNotFoundError:
            return entries


def _management_roots(executable, root, expected_server_ca_sha256, expected_client_ca_sha256):
    server, client = root/IDENTITY, root/CLIENT_CA
    server_pin = _validate_ca(executable, server)
    if not hmac.compare_digest(server_pin, expected_server_ca_sha256):
        raise PKIUnavailable("server CA fingerprint mismatch")
    client_pin = _check_distinct(executable, server, client, server_pin)
    if not hmac.compare_digest(client_pin, expected_client_ca_sha256):
        raise PKIUnavailable("client CA fingerprint mismatch")
    registry = root/REGISTRY
    _private_dir(registry)
    return server, client, server_pin, client_pin, registry


def manage_operator(directory, operator_id, expected_server_ca_sha256,
                    expected_client_ca_sha256, *, revoke_sha256=None, cancel_event=None):
    """Inspect or mark an exact leaf revoked; never replace the registration."""
    if (type(operator_id) is not str or not OPERATOR_ID.fullmatch(operator_id)
            or any(type(pin) is not str or not PIN.fullmatch(pin)
                   for pin in (expected_server_ca_sha256, expected_client_ca_sha256))
            or (revoke_sha256 is not None and
                (type(revoke_sha256) is not str or not PIN.fullmatch(revoke_sha256)))):
        raise PKIUnavailable("invalid management request")
    if cancel_event is not None and revoke_sha256 is not None:
        raise PKIUnavailable("cancellation only supported for read-only status")
    root, executable = _settings(directory, "127.0.0.1")
    try:
        _trusted_parent(root)
        _private_dir(root)
        with _acquire(root, **({"cancel_event": cancel_event} if cancel_event is not None else {})):
            with _openssl_read_only_scope(cancel_event):
                server, client, server_pin, client_pin, registry = _management_roots(
                    executable, root, expected_server_ca_sha256, expected_client_ca_sha256)
                target, result, marker = _chain(
                    executable, registry/operator_id, operator_id, server_pin, client_pin, client)[-1]
                if cancel_event is not None and cancel_event.is_set():
                    raise PKIUnavailable("operator status cancelled")
            if revoke_sha256 is None:
                return result
            if not hmac.compare_digest(revoke_sha256, result.certificate_sha256):
                raise PKIUnavailable("revocation target mismatch")
            if result.status == "revoked":
                # A previous publication may have succeeded before directory
                # fsync failed. Retry the durability barrier before ACK.
                _sync_dir(target)
                return result
            with tempfile.TemporaryDirectory(prefix=".revoke-stage-", dir=root) as tmp:
                work = Path(tmp)
                _write(work/REVOKED, _json_bytes(marker))
                _sync_dir(work)
                # Shared lease prevents cooperating writers from clobbering.
                try:
                    (target/REVOKED).lstat()
                except FileNotFoundError:
                    pass
                else:
                    raise PKIUnavailable("unexpected revocation record")
                os.rename(work/REVOKED, target/REVOKED)
                _sync_dir(target)
            return OperatorStatus(result.operator_id, result.serial,
                                  result.certificate_sha256, result.not_after, "revoked")
    except (OSError, ValueError, SingletonUnavailable):
        raise PKIUnavailable("operator record unavailable") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("--operator-id", required=True)
    parser.add_argument("--expected-server-ca-sha256", required=True)
    parser.add_argument("--expected-client-ca-sha256", required=True)
    parser.add_argument("--revoke-sha256")
    args = parser.parse_args(argv)
    try:
        result = manage_operator(args.directory, args.operator_id,
                                 args.expected_server_ca_sha256, args.expected_client_ca_sha256,
                                 revoke_sha256=args.revoke_sha256)
    except PKIUnavailable:
        print(json.dumps({"schema": 1, "status": "unavailable"}))
        return 3
    print(json.dumps({"schema": 1, **asdict(result), "tls_revocation_enforced": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
