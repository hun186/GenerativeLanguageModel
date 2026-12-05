"""Explicit read-only PKI backup eligibility preflight; no export or restore."""
import argparse
from dataclasses import asdict, dataclass
import hmac
import json
import os

from czjLLM.job_manager.central_operator_enrollment import OPERATOR_ID, PIN, REGISTRY
from czjLLM.job_manager.central_operator_management import (
    _chain, _management_roots, REVOKED, SUCCESSOR, PREDECESSOR,
)
from czjLLM.job_manager.central_client_ca import CLIENT_CA
from czjLLM.job_manager.central_pki import (
    IDENTITY, FILES, PKIUnavailable, _settings, _trusted_parent, _private_dir,
    _private_file, _acquire, _validate, _leaf_state,
)
from czjLLM.job_manager.central_singleton import LOCK_NAME, SingletonUnavailable

MAX_OPERATORS = 128
MAX_BACKUP_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class BackupEligibility:
    operators: int
    generations: int
    revoked: int
    files: int
    total_bytes: int


def _names(directory, limit):
    _private_dir(directory)
    names = set()
    with os.scandir(directory) as entries:
        for item in entries:
            if len(names) >= limit:
                raise PKIUnavailable("backup inventory capacity exceeded")
            names.add(item.name)
    return names


def _inventory_locked(executable, root, host, server_pin, client_pin):
    """Caller holds the shared PKI lease; return exact allowlisted file paths.

    No following symlinks, arbitrary subtree traversal or copying stage files.
    Cooperating writers use the same lease; hostile same-UID edits are not covered.
    """
    if _names(root, 4) != {IDENTITY, CLIENT_CA, REGISTRY, LOCK_NAME}:
        raise PKIUnavailable("unexpected PKI root inventory")
    server, client, actual_server, actual_client, registry = _management_roots(
        executable, root, server_pin, client_pin)
    identity = _validate(executable, server, host)
    if not hmac.compare_digest(identity.ca_sha256, actual_server):
        raise PKIUnavailable("server identity mismatch")
    _leaf_state(executable, server)
    if _names(server, len(FILES)) != set(FILES) or _names(client, 2) != {"ca.pem", "ca.key"}:
        raise PKIUnavailable("unexpected CA or identity files")
    paths = [server/name for name in sorted(FILES)]
    paths.extend(client/name for name in ("ca.pem", "ca.key"))
    operators = _names(registry, MAX_OPERATORS)
    generations = revoked = 0
    for operator in sorted(operators):
        if not OPERATOR_ID.fullmatch(operator):
            raise PKIUnavailable("invalid operator inventory")
        chain = _chain(executable, registry/operator, operator, actual_server, actual_client, client)
        for index, (directory, status, _) in enumerate(chain):
            expected = {"certificate.pem", "registration.json"}
            if index:
                expected.add(PREDECESSOR)
            if status.status == "revoked":
                expected.add(REVOKED)
                revoked += 1
            files = set(expected)
            if index+1 < len(chain):
                expected.add(SUCCESSOR)
            if _names(directory, len(expected)) != expected:
                raise PKIUnavailable("unexpected operator files")
            paths.extend(directory/name for name in sorted(files))
            generations += 1
    total = 0
    for path in paths:
        _private_file(path)
        total += path.lstat().st_size
        if total > MAX_BACKUP_BYTES:
            raise PKIUnavailable("backup byte capacity exceeded")
    return BackupEligibility(len(operators), generations, revoked, len(paths), total), tuple(paths)


def inspect_backup_source(directory, host, expected_server_ca_sha256, expected_client_ca_sha256):
    """Validate a complete existing store, reporting only aggregate counts."""
    if any(type(pin) is not str or not PIN.fullmatch(pin)
           for pin in (expected_server_ca_sha256, expected_client_ca_sha256)):
        raise PKIUnavailable("both CA fingerprints required")
    root, executable = _settings(directory, host)
    try:
        _trusted_parent(root)
        _private_dir(root)
        with _acquire(root):
            result, _ = _inventory_locked(executable, root, host,
                                         expected_server_ca_sha256, expected_client_ca_sha256)
            return result
    except (OSError, ValueError, SingletonUnavailable):
        raise PKIUnavailable("backup source unavailable") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("--host", required=True)
    parser.add_argument("--expected-server-ca-sha256", required=True)
    parser.add_argument("--expected-client-ca-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        result = inspect_backup_source(args.directory, args.host,
                    args.expected_server_ca_sha256, args.expected_client_ca_sha256)
    except PKIUnavailable:
        print(json.dumps({"schema": 1, "status": "unavailable"}))
        return 3
    print(json.dumps({"schema": 1, "status": "eligible", **asdict(result),
                      "backup_created": False, "restore_verified": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
