"""Explicit PKI backup preflight and private export; no live restore."""
import argparse
from dataclasses import asdict, dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
import zipfile

from czjLLM.job_manager.central_operator_enrollment import OPERATOR_ID, PIN, REGISTRY
from czjLLM.job_manager.central_operator_management import (
    _chain, _management_roots, REVOKED, SUCCESSOR, PREDECESSOR,
)
from czjLLM.job_manager.central_client_ca import CLIENT_CA
from czjLLM.job_manager.central_pki import (
    IDENTITY, FILES, PKIUnavailable, _settings, _trusted_parent, _private_dir,
    _private_file, _acquire, _validate, _leaf_state, _sync_dir,
)
from czjLLM.job_manager.central_singleton import LOCK_NAME, SingletonUnavailable

MAX_OPERATORS = 128
MAX_BACKUP_BYTES = 64 * 1024 * 1024
MAX_ARCHIVE_BYTES = MAX_BACKUP_BYTES + 16 * 1024 * 1024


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


@dataclass(frozen=True)
class OperatorState:
    sha256: str
    operators: int
    generations: int
    revoked: int


def _state_from_records(inventory, records, host, server_pin, client_pin):
    """Canonical receipt shared by capture and exact archived-byte hashing."""
    evidence = [1, "glm-operator-state", host, server_pin, client_pin,
                inventory.operators, inventory.generations, inventory.revoked,
                sorted(records)]
    encoded = json.dumps(evidence, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return OperatorState(hashlib.sha256(encoded).hexdigest(), inventory.operators,
                         inventory.generations, inventory.revoked)


@dataclass(frozen=True)
class BackupExport:
    inventory: BackupEligibility
    archive_sha256: str
    operator_state_sha256: str


def _backup_destination(root, destination):
    target = Path(destination)
    if not target.is_absolute() or ".." in target.parts or target == target.parent:
        raise PKIUnavailable("absolute backup file required")
    _trusted_parent(target)
    _private_dir(target.parent)
    if root == target or root in target.parents or target in root.parents:
        raise PKIUnavailable("backup must be outside source store")
    try:
        target.lstat()
    except FileNotFoundError:
        return target
    raise PKIUnavailable("backup destination already exists")


def _digest_stream(stream):
    digest = hashlib.sha256()
    total = 0
    while True:
        data = stream.read(1024*1024)
        if not data:
            break
        total += len(data)
        if total > MAX_ARCHIVE_BYTES:
            raise PKIUnavailable("backup archive capacity exceeded")
        digest.update(data)
    return digest.hexdigest()


def export_backup(directory, host, expected_server_ca_sha256, expected_client_ca_sha256,
                  destination, *, confirm_private_backup=False):
    """Explicit owner-only unencrypted ZIP; atomic no-clobber file publication."""
    if confirm_private_backup is not True or any(
            type(pin) is not str or not PIN.fullmatch(pin)
            for pin in (expected_server_ca_sha256, expected_client_ca_sha256)):
        raise PKIUnavailable("explicit private backup acknowledgment and pins required")
    root, executable = _settings(directory, host)
    try:
        _trusted_parent(root)
        _private_dir(root)
        target = _backup_destination(root, destination)
        with _acquire(root):
            inventory, paths = _inventory_locked(executable, root, host,
                                                 expected_server_ca_sha256, expected_client_ca_sha256)
            with tempfile.TemporaryDirectory(prefix=".glm-backup-stage-", dir=target.parent) as tmp:
                stage = Path(tmp)/"backup.zip"
                fd = os.open(stage, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_CLOEXEC, 0o600)
                with os.fdopen(fd, "wb") as fp:
                    with zipfile.ZipFile(fp, "w", compression=zipfile.ZIP_STORED,
                                         allowZip64=False) as archive:
                        written = 0
                        records = []
                        for path in paths:
                            _private_file(path)
                            data = path.read_bytes()
                            if not data or len(data) != path.lstat().st_size:
                                raise PKIUnavailable("backup source changed")
                            written += len(data)
                            if written > MAX_BACKUP_BYTES:
                                raise PKIUnavailable("backup capacity exceeded")
                            relative = path.relative_to(root)
                            if relative.parts[0] == REGISTRY:
                                records.append((relative.as_posix(), hashlib.sha256(data).hexdigest()))
                            info = zipfile.ZipInfo(relative.as_posix())
                            info.create_system = 3
                            info.external_attr = 0o100600 << 16
                            archive.writestr(info, data)
                        if written != inventory.total_bytes:
                            raise PKIUnavailable("backup source changed")
                    fp.flush()
                    os.fsync(fp.fileno())
                with stage.open("rb") as fp:
                    digest = _digest_stream(fp)
                state = _state_from_records(inventory, records, host,
                                            expected_server_ca_sha256, expected_client_ca_sha256)
                os.link(stage, target, follow_symlinks=False)
                stage.unlink()
                _sync_dir(target.parent)
                return BackupExport(inventory, digest, state.sha256)
    except (OSError, ValueError, SingletonUnavailable, zipfile.BadZipFile, zipfile.LargeZipFile):
        raise PKIUnavailable("backup export unavailable") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("--host", required=True)
    parser.add_argument("--expected-server-ca-sha256", required=True)
    parser.add_argument("--expected-client-ca-sha256", required=True)
    parser.add_argument("--export-file")
    parser.add_argument("--confirm-private-backup", action="store_true")
    args = parser.parse_args(argv)
    if (args.export_file is not None) != args.confirm_private_backup:
        parser.error("export requires explicit private backup acknowledgment")
    try:
        if args.export_file is not None:
            exported = export_backup(args.directory, args.host, args.expected_server_ca_sha256,
                        args.expected_client_ca_sha256, args.export_file, confirm_private_backup=True)
            print(json.dumps({"schema": 1, "status": "exported", **asdict(exported.inventory),
                              "archive_sha256": exported.archive_sha256,
                              "operator_state_sha256": exported.operator_state_sha256,
                              "freshness_proven": False,
                              "backup_created": True, "restore_verified": False}))
            return 0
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
