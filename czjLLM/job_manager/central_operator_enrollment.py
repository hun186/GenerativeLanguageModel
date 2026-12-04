"""Local administrator CSR signing and atomic registration; no remote API."""
import argparse
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

from czjLLM.job_manager.central_client_ca import CLIENT_CA, _check_distinct
from czjLLM.job_manager.central_pki import (
    IDENTITY, MAX_FILE_BYTES, PKIUnavailable, _acquire, _openssl,
    _private_dir, _private_file, _settings, _sync_dir, _trusted_parent, _validate_ca,
)
from czjLLM.job_manager.central_singleton import SingletonUnavailable

REGISTRY = "operators-v1"
CLIENT_DAYS = 90
OPERATOR_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
PIN = re.compile(r"[0-9a-f]{64}")
EXTENSIONS = (
    "basicConstraints=critical,CA:FALSE\n"
    "keyUsage=critical,digitalSignature\n"
    "extendedKeyUsage=clientAuth\n"
    "subjectKeyIdentifier=hash\n"
    "authorityKeyIdentifier=keyid:always\n"
)


@dataclass(frozen=True)
class Enrollment:
    directory: Path
    serial: str
    certificate_sha256: str

    @property
    def certificate(self):
        return self.directory/"certificate.pem"


def _read_csr(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as fp:
        info = os.fstat(fp.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_FILE_BYTES:
            raise PKIUnavailable("invalid CSR input")
        data = fp.read(MAX_FILE_BYTES + 1)
        if not 0 < len(data) <= MAX_FILE_BYTES:
            raise PKIUnavailable("invalid CSR input")
        return data


def _write(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "wb") as fp:
        fp.write(data)
        fp.flush()
        os.fsync(fp.fileno())


def _absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return
    raise PKIUnavailable("operator already registered or unsafe locator")


def _csr_public(executable, work, csr):
    _write(work/"request.csr", csr)
    canonical = _openssl(executable, work, "req", "-in", "request.csr",
                         "-outform", "PEM", capture=True)
    if csr.replace(b"\r\n", b"\n").strip(b" \t\r\n") != canonical.strip():
        raise PKIUnavailable("expected one canonical PEM CSR")
    _openssl(executable, work, "req", "-in", "request.csr", "-verify", "-noout")
    public = _openssl(executable, work, "req", "-in", "request.csr",
                      "-pubkey", "-noout", capture=True)
    _write(work/"public.pem", public)
    description = _openssl(executable, work, "rsa", "-pubin", "-in",
                           "public.pem", "-text", "-noout", capture=True)
    if not re.match(rb"Public-Key: \((2048|3072|4096) bit\)\r?\n", description):
        raise PKIUnavailable("unsupported operator public key")
    _openssl(executable, work, "pkey", "-pubin", "-in", "public.pem",
             "-pubcheck", "-noout")
    return public


def enroll_operator(directory, operator_id, csr, expected_server_ca_sha256,
                    expected_client_ca_sha256):
    """Trusted local admin binds ID. Never generate or retain operator keys."""
    if (type(operator_id) is not str or not OPERATOR_ID.fullmatch(operator_id)
            or type(csr) is not bytes or not 0 < len(csr) <= MAX_FILE_BYTES
            or any(type(pin) is not str or not PIN.fullmatch(pin)
                   for pin in (expected_server_ca_sha256, expected_client_ca_sha256))):
        raise PKIUnavailable("invalid enrollment request")
    root, executable = _settings(directory, "127.0.0.1")
    try:
        _trusted_parent(root)
        _private_dir(root)
        with _acquire(root):
            server, client = root/IDENTITY, root/CLIENT_CA
            server_pin = _validate_ca(executable, server)
            if not hmac.compare_digest(server_pin, expected_server_ca_sha256):
                raise PKIUnavailable("server CA fingerprint mismatch")
            client_pin = _check_distinct(executable, server, client, server_pin)
            if not hmac.compare_digest(client_pin, expected_client_ca_sha256):
                raise PKIUnavailable("client CA fingerprint mismatch")
            _openssl(executable, client, "x509", "-in", "ca.pem", "-noout",
                     "-checkend", str(CLIENT_DAYS*86400+60))
            registry = root/REGISTRY
            try:
                registry.lstat()
            except FileNotFoundError:
                pass
            else:
                _private_dir(registry)
                _absent(registry/operator_id)
            with tempfile.TemporaryDirectory(prefix=".operator-stage-", dir=root) as tmp:
                work = Path(tmp)
                public = _csr_public(executable, work, csr)
                for authority in (server, client):
                    ca_public = _openssl(executable, authority, "x509", "-in",
                                         "ca.pem", "-pubkey", "-noout", capture=True)
                    if public == ca_public:
                        raise PKIUnavailable("operator key cannot be a CA key")
                payload = work/"record"
                payload.mkdir(mode=0o700)
                _write(work/"extensions.cnf", EXTENSIONS.encode("ascii"))
                serial = format(secrets.randbits(127) | (1 << 127), "032x")
                cert = payload/"certificate.pem"
                # x509 -req independently verifies the CSR before signing.
                _openssl(executable, work, "x509", "-req", "-sha256",
                         "-in", "request.csr", "-CA", str(client/"ca.pem"),
                         "-CAkey", str(client/"ca.key"), "-set_serial", "0x"+serial,
                         "-days", str(CLIENT_DAYS), "-subj", "/CN="+operator_id,
                         "-copy_extensions", "none", "-extfile", "extensions.cnf",
                         "-out", str(cert))
                _private_file(cert)
                _openssl(executable, payload, "verify", "-x509_strict", "-auth_level", "2",
                         "-purpose", "sslclient", "-trusted", str(client/"ca.pem"),
                         "certificate.pem")
                def inspect(*args):
                    return _openssl(executable, payload, "x509", "-in",
                                    "certificate.pem", *args, capture=True)
                if inspect("-pubkey", "-noout") != public:
                    raise PKIUnavailable("issued public key mismatch")
                if inspect("-subject", "-nameopt", "RFC2253", "-noout").strip() != (
                        "subject=CN="+operator_id).encode("ascii"):
                    raise PKIUnavailable("issued subject mismatch")
                ext = [line.strip() for line in inspect("-noout", "-ext",
                        "basicConstraints,keyUsage,extendedKeyUsage").decode("ascii").splitlines()]
                if ext != ["X509v3 Basic Constraints: critical", "CA:FALSE",
                           "X509v3 Key Usage: critical", "Digital Signature",
                           "X509v3 Extended Key Usage:", "TLS Web Client Authentication"]:
                    raise PKIUnavailable("issued extension mismatch")
                fingerprint = hashlib.sha256(inspect("-outform", "DER")).hexdigest()
                end = inspect("-enddate", "-noout").decode("ascii").strip()
                if not end.startswith("notAfter="):
                    raise PKIUnavailable("invalid issued expiry")
                record = {"schema": 1, "operator_id": operator_id, "serial": serial,
                          "certificate_sha256": fingerprint, "client_ca_sha256": client_pin,
                          "server_ca_sha256": server_pin, "not_after": end[len("notAfter="):]}
                _write(payload/"registration.json",
                       (json.dumps(record, sort_keys=True)+"\n").encode("ascii"))
                with cert.open("rb") as fp:
                    os.fsync(fp.fileno())
                _sync_dir(payload)
                try:
                    registry.mkdir(mode=0o700)
                except FileExistsError:
                    _private_dir(registry)
                else:
                    _sync_dir(root)
                target = registry/operator_id
                _absent(target)
                payload.rename(target)
                _sync_dir(registry)
                return Enrollment(target, serial, fingerprint)
    except (OSError, ValueError, SingletonUnavailable):
        raise PKIUnavailable("operator enrollment unavailable") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("--operator-id", required=True)
    parser.add_argument("--csr", required=True)
    parser.add_argument("--expected-server-ca-sha256", required=True)
    parser.add_argument("--expected-client-ca-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        result = enroll_operator(args.directory, args.operator_id, _read_csr(args.csr),
                                 args.expected_server_ca_sha256, args.expected_client_ca_sha256)
    except (OSError, PKIUnavailable):
        print(json.dumps({"schema": 1, "status": "unavailable"}))
        return 3
    print(json.dumps({"schema": 1, "status": "registered", "serial": result.serial,
                      "certificate_sha256": result.certificate_sha256}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
