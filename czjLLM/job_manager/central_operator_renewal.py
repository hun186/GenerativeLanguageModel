"""Explicit local operator key rotation; append-only certificate generations."""
import argparse
from dataclasses import asdict, replace
import hmac
import json
import tempfile
from pathlib import Path

from czjLLM.job_manager.central_operator_enrollment import (
    CLIENT_DAYS, Enrollment, OPERATOR_ID, PIN, _absent, _issue_record, _read_csr, _write,
)
from czjLLM.job_manager.central_operator_management import (
    MAX_GENERATIONS, PREDECESSOR, SUCCESSOR, _chain, _inspect, _json_bytes, _management_roots,
)
from czjLLM.job_manager.central_pki import (
    MAX_FILE_BYTES, PKIUnavailable, _acquire, _openssl, _private_dir,
    _settings, _sync_dir, _trusted_parent,
)
from czjLLM.job_manager.central_singleton import SingletonUnavailable


def _validate_request(operator_id, pins):
    if (type(operator_id) is not str or not OPERATOR_ID.fullmatch(operator_id)
            or any(type(pin) is not str or not PIN.fullmatch(pin) for pin in pins)):
        raise PKIUnavailable("invalid renewal request")


def renew_operator(directory, operator_id, csr, expected_server_ca_sha256,
                   expected_client_ca_sha256, expected_leaf_sha256):
    """Append a new generation; never renew a revoked or future-dated identity."""
    _validate_request(operator_id, (expected_server_ca_sha256, expected_client_ca_sha256,
                                    expected_leaf_sha256))
    if type(csr) is not bytes or not 0 < len(csr) <= MAX_FILE_BYTES:
        raise PKIUnavailable("invalid renewal CSR")
    root, executable = _settings(directory, "127.0.0.1")
    try:
        _trusted_parent(root)
        _private_dir(root)
        with _acquire(root):
            server, client, server_pin, client_pin, registry = _management_roots(
                executable, root, expected_server_ca_sha256, expected_client_ca_sha256)
            chain = _chain(executable, registry/operator_id, operator_id, server_pin, client_pin, client)
            current, old, _ = chain[-1]
            if (old.status not in ("valid", "expired")
                    or not hmac.compare_digest(old.certificate_sha256, expected_leaf_sha256)
                    or len(chain) >= MAX_GENERATIONS):
                raise PKIUnavailable("renewal not authorized for current generation")
            _openssl(executable, client, "x509", "-in", "ca.pem", "-noout",
                     "-checkend", str(CLIENT_DAYS*86400+60))
            with tempfile.TemporaryDirectory(prefix=".operator-renew-", dir=root) as tmp:
                work = Path(tmp)
                payload, serial, fingerprint = _issue_record(
                    executable, work, server, client, server_pin, client_pin, operator_id, csr)
                public = _openssl(executable, payload, "x509", "-in", "certificate.pem",
                                  "-pubkey", "-noout", capture=True)
                for previous_dir, previous, _ in chain:
                    previous_public = _openssl(executable, previous_dir, "x509", "-in",
                                               "certificate.pem", "-pubkey", "-noout", capture=True)
                    if public == previous_public or serial == previous.serial or fingerprint == previous.certificate_sha256:
                        raise PKIUnavailable("renewal requires a new operator key and generation")
                verified, _ = _inspect(executable, payload, operator_id, server_pin, client_pin, client)
                if verified.status != "valid" or verified.certificate_sha256 != fingerprint:
                    raise PKIUnavailable("invalid renewed generation")
                _write(payload/PREDECESSOR, _json_bytes({
                    "schema": 1, "previous_serial": old.serial,
                    "previous_sha256": old.certificate_sha256,
                }))
                _sync_dir(payload)
                target = current/SUCCESSOR
                _absent(target)
                payload.rename(target)
                _sync_dir(current)
                return Enrollment(target, serial, fingerprint)
    except (OSError, ValueError, SingletonUnavailable):
        raise PKIUnavailable("operator renewal unavailable") from None


def operator_history(directory, operator_id, expected_server_ca_sha256, expected_client_ca_sha256):
    _validate_request(operator_id, (expected_server_ca_sha256, expected_client_ca_sha256))
    root, executable = _settings(directory, "127.0.0.1")
    try:
        _trusted_parent(root)
        _private_dir(root)
        with _acquire(root):
            _, client, server_pin, client_pin, registry = _management_roots(
                executable, root, expected_server_ca_sha256, expected_client_ca_sha256)
            chain = _chain(executable, registry/operator_id, operator_id, server_pin, client_pin, client)
            return tuple(replace(status, status="superseded") if i < len(chain)-1 else status
                         for i, (_, status, _) in enumerate(chain))
    except (OSError, ValueError, SingletonUnavailable):
        raise PKIUnavailable("operator history unavailable") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("--operator-id", required=True)
    parser.add_argument("--expected-server-ca-sha256", required=True)
    parser.add_argument("--expected-client-ca-sha256", required=True)
    parser.add_argument("--csr")
    parser.add_argument("--expected-leaf-sha256")
    parser.add_argument("--history", action="store_true")
    args = parser.parse_args(argv)
    if args.history:
        if args.csr is not None or args.expected_leaf_sha256 is not None:
            parser.error("history does not accept renewal arguments")
    elif args.csr is None or args.expected_leaf_sha256 is None:
        parser.error("renewal requires CSR and current leaf fingerprint")
    try:
        if args.history:
            history = operator_history(args.directory, args.operator_id,
                                       args.expected_server_ca_sha256, args.expected_client_ca_sha256)
            output = {"schema": 1, "status": "verified", "generations": [asdict(x) for x in history]}
        else:
            result = renew_operator(args.directory, args.operator_id, _read_csr(args.csr),
                                    args.expected_server_ca_sha256, args.expected_client_ca_sha256,
                                    args.expected_leaf_sha256)
            output = {"schema": 1, "status": "renewed", "serial": result.serial,
                      "certificate_sha256": result.certificate_sha256}
    except (OSError, PKIUnavailable):
        print(json.dumps({"schema": 1, "status": "unavailable"}))
        return 3
    output["tls_revocation_enforced"] = False
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
